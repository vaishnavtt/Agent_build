"""Isolated candidate execution for Member 6 recovery verification.

This module is deliberately free of Member 1 persistence imports so it can
run on the approved common checkpoint: it executes a registered candidate
graph through the M4 engine under a distinct run identity, gated by subject
authorization, exact registered graph digest, and the side-effect node
policy. It grants no production authority and persists nothing durable —
durable candidate registration/receipts remain blocked on Member 1 (see
Member 4 integration report). Member 6's ``IsolatedCandidateConsumer``
(``app.services.repair.candidate_execution``) consumes this callable via its
``IsolatedRunner`` protocol.
"""

from __future__ import annotations

import copy
import hashlib
import json
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Mapping, Optional

from app.services.member4_execution_adapter import _input_digest


def canonical_graph_digest(snapshot: Any) -> str:
    """SHA-256 fingerprint of a graph/snapshot dict.

    Mirrors Member 6's ``fingerprint``/``canonical``
    (``app.services.repair.graph_policy``): sorted keys, compact separators,
    ``allow_nan=False``, ``ensure_ascii`` default (True). Computed over the
    value as supplied.
    """
    canonical = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _jsonable(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        return _jsonable(model_dump(mode="json"))
    if isinstance(value, Mapping):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def _status_str(value: Any) -> str:
    if isinstance(value, Enum):
        return str(value.value)
    return str(value)


# Node types whose handlers perform only local, side-effect-free computation.
CANDIDATE_SAFE_NODE_TYPES = frozenset({"Input", "Output", "Condition"})


@dataclass(frozen=True)
class IsolatedCandidateResult:
    run_id: str
    workflow_id: str
    candidate_revision_id: str
    status: str
    output_result: Any
    error_message: Optional[str]
    error_code: Optional[str]
    failed_node_id: Optional[str]
    node_logs: Any
    metrics: Any
    input_digest: str


class CandidateExecutionRegistry:
    """In-process candidate idempotency registry (non-durable)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_key: dict = {}

    def get(self, key):
        with self._lock:
            return self._by_key.get(key)

    def put(self, key, result) -> None:
        with self._lock:
            self._by_key.setdefault(key, result)


_default_candidate_registry = CandidateExecutionRegistry()


def assert_candidate_side_effect_safe(graph: Any) -> None:
    """Reject candidate graphs containing non-local/side-effectful nodes."""
    if not isinstance(graph, Mapping):
        raise ValueError("Candidate graph must be a JSON object.")
    nodes = graph.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        raise ValueError("Candidate graph has no nodes.")
    unsafe = []
    for node in nodes:
        if not isinstance(node, Mapping):
            raise ValueError("Candidate graph contains an invalid node.")
        node_type = node.get("type")
        if node_type not in CANDIDATE_SAFE_NODE_TYPES:
            unsafe.append(str(node_type))
    if unsafe:
        raise PermissionError(
            "Candidate execution blocked by side-effect policy for node types: "
            + ", ".join(sorted(set(unsafe)))
        )


@dataclass(frozen=True)
class CandidateExecutionPolicy:
    """Bounded controls for isolated candidate generation/execution.

    Deterministic and independent of any LLM proposer: a proposer may only
    submit a structured proposal graph; validation and execution below are
    pure Member 4 checks. No production mutation/promotion is permitted.
    """

    max_generation_attempts: int = 3
    max_execution_attempts: int = 3
    timeout_seconds: float = 30.0
    max_input_bytes: int = 65_536
    max_output_bytes: int = 65_536
    max_graph_bytes: int = 262_144
    max_nodes: int = 50


@dataclass(frozen=True)
class CandidateProposal:
    """Structured candidate proposal (e.g. produced by an LLM proposer)."""

    graph: Mapping[str, Any]
    explanation: str
    proposer_id: str = ""


class CandidateAttemptBudget:
    """Thread-safe generation/execution attempt counters for one recovery."""

    def __init__(self, policy: CandidateExecutionPolicy) -> None:
        self._policy = policy
        self._lock = threading.Lock()
        self._generations = 0
        self._executions = 0

    def consume_generation(self) -> None:
        with self._lock:
            if self._generations >= self._policy.max_generation_attempts:
                raise PermissionError("Candidate generation attempt budget exhausted.")
            self._generations += 1

    def consume_execution(self) -> None:
        with self._lock:
            if self._executions >= self._policy.max_execution_attempts:
                raise PermissionError("Candidate execution attempt budget exhausted.")
            self._executions += 1


def _serialized_size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8"))


def enforce_candidate_graph_policy(
    graph: Any, inputs: Mapping[str, Any], policy: CandidateExecutionPolicy
) -> None:
    """Deterministic pre-dispatch policy: safe nodes, counts, and size bounds."""
    assert_candidate_side_effect_safe(graph)
    nodes = graph.get("nodes") if isinstance(graph, Mapping) else None
    if isinstance(nodes, list) and len(nodes) > policy.max_nodes:
        raise ValueError("Candidate graph exceeds the maximum node count.")
    if _serialized_size(inputs) > policy.max_input_bytes:
        raise ValueError("Candidate execution input exceeds the maximum size.")
    if _serialized_size(graph) > policy.max_graph_bytes:
        raise ValueError("Candidate graph exceeds the maximum size.")


_PROPOSAL_GRAPH_KEYS = frozenset(
    {"id", "name", "schemaVersion", "metadata", "configuration", "nodes", "edges", "requirements_baseline"}
)


def validate_candidate_proposal(
    proposal: CandidateProposal, policy: CandidateExecutionPolicy
) -> dict:
    """Validate an LLM-produced proposal deterministically (no execution).

    A proposal may only carry a workflow graph plus explanation. Directive
    keys (e.g. promotion/activation flags) are rejected outright — the
    proposer has no authority to promote, publish, or activate anything.
    """
    if not isinstance(proposal.explanation, str) or not proposal.explanation.strip():
        raise ValueError("Candidate proposal requires an explanation.")
    if len(proposal.explanation) > 2000:
        raise ValueError("Candidate proposal explanation is too long.")
    if not isinstance(proposal.graph, Mapping):
        raise ValueError("Candidate proposal graph must be a JSON object.")
    unexpected = set(proposal.graph) - _PROPOSAL_GRAPH_KEYS
    if unexpected:
        raise ValueError(
            "Candidate proposal contains unsupported directive keys: "
            + ", ".join(sorted(unexpected))
        )
    enforce_candidate_graph_policy(proposal.graph, {}, policy)
    return copy.deepcopy(dict(proposal.graph))


async def _dispatch_engine(engine, workflow, inputs, execution_id, workflow_revision_id, timeout_seconds=None):
    if engine is None:
        from app.engine.runner import execution_engine

        engine = execution_engine
    started = time.perf_counter()
    try:
        _coro = engine.execute(
            workflow=workflow, inputs=inputs, execution_id=execution_id
        )
        if timeout_seconds is not None:
            import asyncio as _asyncio

            try:
                report = await _asyncio.wait_for(_coro, timeout=timeout_seconds)
            except _asyncio.TimeoutError:
                from app.schemas.execution import (
                    ExecutionMetrics,
                    ExecutionReportResponse,
                    ExecutionStatus,
                )

                workflow_id = workflow.get("id") or workflow.get("metadata", {}).get("id")
                elapsed_ms = (time.perf_counter() - started) * 1000.0
                now = datetime.now(timezone.utc).isoformat()
                return ExecutionReportResponse(
                    execution_id=execution_id,
                    workflow_id=workflow_id,
                    workflow_revision_id=workflow_revision_id,
                    status=ExecutionStatus.FAILED,
                    start_time=now,
                    end_time=now,
                    total_duration_ms=elapsed_ms,
                    result=None,
                    error_message="Candidate execution timed out.",
                    error_code="EXECUTION_TIMEOUT",
                    failed_node_id=None,
                    node_logs=[],
                    metrics=ExecutionMetrics(
                        execution_id=execution_id,
                        workflow_id=workflow_id,
                        total_duration_ms=elapsed_ms,
                    ),
                )
        else:
            report = await _coro
    except Exception as exc:
        from app.engine.types import ExecutionEngineError
        from app.schemas.execution import (
            ExecutionMetrics,
            ExecutionReportResponse,
            ExecutionStatus,
        )

        if not isinstance(exc, ExecutionEngineError):
            raise
        from app.engine.structural_evidence import (
            build_authoritative_structural_failure,
            structural_failure_edge_id,
        )

        workflow_id = workflow.get("id") or workflow.get("metadata", {}).get("id")
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        now = datetime.now(timezone.utc).isoformat()
        structural_failure = build_authoritative_structural_failure(
            workflow,
            exc,
            workflow_id=workflow_id,
            workflow_revision_id=workflow_revision_id,
            execution_id=execution_id,
        )
        failed_edge_id = structural_failure_edge_id(structural_failure)
        return ExecutionReportResponse(
            execution_id=execution_id,
            workflow_id=workflow_id,
            workflow_revision_id=workflow_revision_id,
            status=ExecutionStatus.FAILED,
            start_time=now,
            end_time=now,
            total_duration_ms=elapsed_ms,
            result=None,
            error_message=exc.message,
            error_code=exc.error_code.value
            if isinstance(getattr(exc, "error_code", None), Enum)
            else str(getattr(exc, "error_code", "UNKNOWN_ERROR")),
            failed_node_id=exc.node_id,
            failed_edge_id=failed_edge_id,
            node_logs=[],
            metrics=ExecutionMetrics(
                execution_id=execution_id,
                workflow_id=workflow_id,
                total_duration_ms=elapsed_ms,
                failed_node_id=exc.node_id,
                failed_edge_id=failed_edge_id,
                structural_failure=structural_failure,
            ),
        )
    from app.engine.structural_evidence import strip_untrusted_report_structural_failure

    strip_untrusted_report_structural_failure(report)
    report.workflow_revision_id = workflow_revision_id
    return report


async def execute_isolated_candidate(
    *,
    principal,
    workflow_id: str,
    candidate_revision_id: str,
    graph: Mapping[str, Any],
    inputs: Mapping[str, Any],
    expected_graph_digest: str,
    registered_subject_id: str,
    engine=None,
    registry: Optional[CandidateExecutionRegistry] = None,
    policy: Optional[CandidateExecutionPolicy] = None,
) -> IsolatedCandidateResult:
    """Execute a registered candidate graph in isolation.

    Gates (all before dispatch): authenticated registered subject, exact
    registered graph digest, and the side-effect node policy. The candidate
    runs under a distinct server-generated run id and never touches
    production execution identity or receipts.
    """
    subject_id = getattr(principal, "principal_id", None)
    if (
        getattr(principal, "is_authenticated", False) is not True
        or not isinstance(subject_id, str)
        or not subject_id
    ):
        raise PermissionError("A verified host principal is required.")
    if subject_id != registered_subject_id:
        raise PermissionError("Candidate access denied for this subject.")
    if (
        not isinstance(candidate_revision_id, str)
        or not candidate_revision_id
        or candidate_revision_id != candidate_revision_id.strip()
    ):
        raise ValueError("A registered candidate revision id is required.")
    if (
        not isinstance(expected_graph_digest, str)
        or len(expected_graph_digest) != 64
        or any(c not in "0123456789abcdef" for c in expected_graph_digest)
    ):
        raise ValueError("A registered candidate graph digest is required.")
    if canonical_graph_digest(graph) != expected_graph_digest:
        raise ValueError("Candidate graph digest mismatch.")
    effective_policy = policy or CandidateExecutionPolicy()
    enforce_candidate_graph_policy(graph, inputs, effective_policy)

    registry = registry or _default_candidate_registry
    input_digest = _input_digest(inputs)
    idempotency_key = (candidate_revision_id, input_digest)
    existing = registry.get(idempotency_key)
    if existing is not None:
        return existing

    run_id = str(uuid.uuid4())
    report = await _dispatch_engine(
        engine,
        copy.deepcopy(dict(graph)),
        copy.deepcopy(dict(inputs)),
        run_id,
        candidate_revision_id,
        timeout_seconds=effective_policy.timeout_seconds,
    )
    if _serialized_size(_jsonable(report.result)) > effective_policy.max_output_bytes:
        result = IsolatedCandidateResult(
            run_id=run_id,
            workflow_id=workflow_id,
            candidate_revision_id=candidate_revision_id,
            status="FAILED",
            output_result=None,
            error_message="Candidate execution output exceeds the maximum size.",
            error_code="OUTPUT_LIMIT_EXCEEDED",
            failed_node_id=None,
            node_logs=_jsonable(report.node_logs),
            metrics=_jsonable(report.metrics),
            input_digest=input_digest,
        )
        registry.put(idempotency_key, result)
        return result
    result = IsolatedCandidateResult(
        run_id=run_id,
        workflow_id=workflow_id,
        candidate_revision_id=candidate_revision_id,
        status=_status_str(report.status),
        output_result=_jsonable(report.result),
        error_message=report.error_message,
        error_code=_status_str(report.error_code) if report.error_code is not None else None,
        failed_node_id=report.failed_node_id,
        node_logs=_jsonable(report.node_logs),
        metrics=_jsonable(report.metrics),
        input_digest=input_digest,
    )
    registry.put(idempotency_key, result)
    return result

"""Member 4 binding layer over Member 1's authoritative execution services.

This module is the *only* integration glue between
``Member4AuthorizedExecutionAdapter`` and Member 1's persistence/auth layer.
It introduces no second identity system, workflow store, revision store, or
execution ledger: authentication, ownership authorization, immutable
revisions, atomic idempotency claims, and durable execution rows all remain
owned by Member 1 (``app.core.security`` / ``app.services.workflow_service`` /
``app.models.workflow``). Member 4 owns only the runner dispatch and the
translation between the adapter's protocol shapes and M1's service shapes.

Security boundary: ``persist_terminal`` is a trusted in-process writer. It
must never be exposed as an HTTP operation to ordinary workflow owners.
"""

from __future__ import annotations

import copy
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Mapping, Optional

from fastapi import HTTPException

from app.schemas.workflow import (
    ExecutionClaimOutcome,
    ExecutionClaimRequest,
    WorkflowExecutionUpdate,
)
from app.services.member4_execution_adapter import (
    ClaimState,
    ExecutionClaim,
    Member4AuthorizedExecutionAdapter,
    ReceiptIntegrityError,
    WorkflowRevisionUnavailable,
    _input_digest,
)
from app.services.workflow_service import WorkflowService

_TERMINAL_OK = frozenset({"SUCCESS", "FAILED", "REJECTED", "CANCELLED"})

_OUTCOME_TO_CLAIM_STATE = {
    ExecutionClaimOutcome.NEWLY_CLAIMED: ClaimState.CLAIMED,
    ExecutionClaimOutcome.IN_PROGRESS: ClaimState.IN_PROGRESS,
    ExecutionClaimOutcome.COMPLETED: ClaimState.COMPLETED,
    ExecutionClaimOutcome.CONFLICT: ClaimState.CONFLICT,
}


def jsonable(value: Any) -> Any:
    """Convert pydantic models/enums/collections to plain JSON-safe data."""
    if isinstance(value, Enum):
        return value.value
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        return jsonable(model_dump(mode="json"))
    if isinstance(value, Mapping):
        return {key: jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(item) for item in value]
    return value


def _status_str(value: Any) -> str:
    if isinstance(value, Enum):
        return str(value.value)
    return str(value)


def canonical_graph_digest(snapshot: Any) -> str:
    """SHA-256 fingerprint of a stored snapshot.

    Mirrors Member 6's ``fingerprint``/``canonical`` (graph_policy):
    sorted keys, compact separators, ``allow_nan=False``, ``ensure_ascii``
    default. Computed over the snapshot *as stored* (pre-normalization).
    """
    import hashlib
    import json

    canonical = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _registered_graph_digest(revision: Any) -> Optional[str]:
    """Expected digest from an independently registered source, if any.

    Sources, in order: an M1 revision ``graph_digest`` attribute (future
    M1 registry column — interface requested from Alan), then a
    ``graph_digest`` recorded in the stored snapshot metadata at
    registration time. A digest computed from the snapshot being checked
    is never used as its own expected value.
    """
    expected = getattr(revision, "graph_digest", None)
    if expected is None:
        snapshot = getattr(revision, "snapshot", None)
        if isinstance(snapshot, Mapping):
            metadata = snapshot.get("metadata")
            if isinstance(metadata, Mapping):
                expected = metadata.get("graph_digest")
    return expected


class M1AuthorizedRevisionReader:
    """Resolve the exact immutable revision after M1 ownership authorization.

    Normalization fills top-level ``id``/``name`` from the *stored* snapshot
    only. (M1's ``get_authorized_revision`` currently normalizes with the
    current workflow name, which would leak mutable state into an immutable
    revision — flagged for Alan; the binding deliberately avoids that path.)
    """

    def __init__(
        self,
        service: WorkflowService,
        *,
        require_registered_graph_digest: bool = False,
    ) -> None:
        self._service = service
        # Until Member 1 exposes a registered graph-digest column, missing
        # digest evidence cannot yet be rejected in production without
        # breaking all execution; strict mode rejects it (see report).
        self._require_registered_graph_digest = require_registered_graph_digest

    def _verify_registered_graph_digest(self, revision: Any) -> None:
        expected = _registered_graph_digest(revision)
        if expected is None:
            if self._require_registered_graph_digest:
                raise WorkflowRevisionUnavailable(
                    "The authorized immutable workflow revision is unavailable."
                )
            return
        if (
            not isinstance(expected, str)
            or len(expected) != 64
            or any(c not in "0123456789abcdef" for c in expected)
        ):
            raise WorkflowRevisionUnavailable(
                "The authorized immutable workflow revision is unavailable."
            )
        try:
            actual = canonical_graph_digest(revision.snapshot)
        except (TypeError, ValueError):
            raise WorkflowRevisionUnavailable(
                "The authorized immutable workflow revision is unavailable."
            ) from None
        if actual != expected:
            raise WorkflowRevisionUnavailable(
                "The authorized immutable workflow revision is unavailable."
            )

    def get_authorized_revision(self, principal, workflow_id: str, revision_id: str):
        from types import SimpleNamespace

        from app.models.workflow import normalize_workflow_snapshot

        try:
            workflow = self._service.authorize_workflow(
                workflow_id, principal, include_inactive=True
            )
        except HTTPException as exc:
            if exc.status_code == 404:
                return None
            if exc.status_code == 403:
                raise PermissionError("Workflow access denied.") from exc
            raise
        revision = self._service.get_revision(workflow.id, revision_id)
        if revision is None:
            return None
        # Verified against the independently registered digest (when one is
        # registered) BEFORE the adapter can claim or dispatch.
        self._verify_registered_graph_digest(revision)
        snapshot = normalize_workflow_snapshot(
            copy.deepcopy(revision.snapshot), workflow_id=revision.workflow_id
        )
        return SimpleNamespace(
            id=revision.id,
            workflow_id=revision.workflow_id,
            snapshot=snapshot,
        )


@dataclass(frozen=True)
class M1PersistedReceipt:
    """Receipt shape required by the M4 adapter, mapped from an M1 row."""

    execution_id: str
    owner_id: str
    workflow_id: str
    workflow_revision_id: str
    idempotency_key: str
    input_digest: str
    status: Any
    output_result: Any
    error_message: Optional[str]
    error_code: Optional[str]
    failed_node_id: Optional[str]
    node_logs: Any
    metrics: Any


class M1ExecutionReceiptStore:
    """Adapt M1's claim/update/receipt services to the M4 adapter protocol.

    ``claim`` needs the actual inputs, not just their digest, because M1's
    atomic claim persists ``input_payload`` and computes/stores its own
    digest. The store is therefore constructed per-request with the inputs
    already validated by the adapter; ``claim`` verifies they hash to the
    adapter-supplied digest before delegating.
    """

    def __init__(self, service: WorkflowService, *, inputs: Mapping[str, Any]) -> None:
        self._service = service
        self._inputs = copy.deepcopy(dict(inputs))

    def claim(
        self,
        *,
        owner_id: str,
        workflow_id: str,
        workflow_revision_id: str,
        idempotency_key: str,
        input_digest: str,
    ) -> ExecutionClaim:
        # Owner binding: the adapter's owner must be the workflow owner.
        # (The authorized-revision reader already enforced this for the
        # requesting principal; this guards direct store use.)
        workflow = self._service.get_workflow(workflow_id, include_inactive=True)
        if workflow is None:
            raise WorkflowRevisionUnavailable(
                "The authorized immutable workflow revision is unavailable."
            )
        if workflow.owner_id != owner_id:
            raise PermissionError("Workflow access denied.")

        if _input_digest(self._inputs) != input_digest:
            raise ReceiptIntegrityError(
                "Claim inputs do not match the adapter input digest."
            )

        try:
            response = self._service.claim_execution(
                workflow_id,
                ExecutionClaimRequest(
                    idempotency_key=idempotency_key,
                    revision_id=workflow_revision_id,
                    input_payload=copy.deepcopy(self._inputs),
                    initial_status="running",
                ),
            )
        except HTTPException as exc:
            if exc.status_code == 404:
                raise WorkflowRevisionUnavailable(
                    "The authorized immutable workflow revision is unavailable."
                ) from exc
            if exc.status_code == 403:
                raise PermissionError("Workflow access denied.") from exc
            raise

        # Fail-closed stored-digest verification BEFORE the adapter can
        # dispatch: the digest M1 actually stored for this claim must equal
        # the canonical digest of the actual request inputs. (On CONFLICT
        # M1 reports the request digest at top level and the differing
        # stored digest inside ``execution``; a conflict is expected there
        # and the adapter turns it into IdempotencyConflict without
        # dispatching. Every non-conflict outcome must match exactly.)
        if response.execution is not None and response.execution.input_digest:
            stored_digest = response.execution.input_digest
        else:
            stored_digest = response.input_digest
        if response.outcome is not ExecutionClaimOutcome.CONFLICT:
            if stored_digest != input_digest:
                raise ReceiptIntegrityError(
                    "Stored input digest does not match the canonical request digest."
                )

        state = _OUTCOME_TO_CLAIM_STATE[response.outcome]
        return ExecutionClaim(
            state=state,
            execution_id=response.execution_id or "",
            owner_id=owner_id,
            workflow_id=workflow_id,
            workflow_revision_id=workflow_revision_id,
            idempotency_key=idempotency_key,
            input_digest=stored_digest,
        )

    def persist_terminal(self, claim: ExecutionClaim, report) -> None:
        """Trusted in-process terminal write via M1's execution service.

        This is the sole terminal-evidence writer for authorized execution.
        It is server-side code only and is never routed to ordinary owners.
        """
        status = _status_str(report.status)
        if status not in _TERMINAL_OK:
            raise ReceiptIntegrityError("The runner did not return a terminal status.")

        metrics = jsonable(report.metrics)
        duration_seconds: Optional[float] = None
        if isinstance(metrics, Mapping):
            total_ms = metrics.get("total_duration_ms")
            if isinstance(total_ms, (int, float)):
                duration_seconds = float(total_ms) / 1000.0
        if duration_seconds is None:
            total_ms = getattr(report, "total_duration_ms", None)
            if isinstance(total_ms, (int, float)):
                duration_seconds = float(total_ms) / 1000.0

        result = jsonable(report.result)
        if result is not None and not isinstance(result, Mapping):
            raise ReceiptIntegrityError("The runner result is not a JSON object.")

        token_usage = None
        if isinstance(metrics, Mapping):
            candidate = metrics.get("total_token_usage")
            if isinstance(candidate, Mapping):
                token_usage = dict(candidate)

        update = WorkflowExecutionUpdate(
            status=status,
            output_result=dict(result) if isinstance(result, Mapping) else None,
            error_message=report.error_message,
            error_code=_status_str(report.error_code) if report.error_code is not None else None,
            failed_node_id=report.failed_node_id,
            execution_duration=duration_seconds,
            node_logs=jsonable(report.node_logs),
            metrics=dict(metrics) if isinstance(metrics, Mapping) else None,
            token_usage=token_usage,
        )
        updated = self._service.update_execution(claim.execution_id, update)
        if updated is None:
            raise ReceiptIntegrityError("The claimed execution row is unavailable.")

    def get_authorized_receipt(self, principal, execution_id: str) -> Optional[M1PersistedReceipt]:
        try:
            record = self._service.get_authorized_execution_receipt(execution_id, principal)
        except HTTPException as exc:
            if exc.status_code == 404:
                return None
            if exc.status_code == 403:
                raise PermissionError("Execution receipt access denied.") from exc
            raise

        workflow = record.workflow
        if workflow is None:
            return None
        # Fail-closed stored-digest verification: the persisted digest must
        # be present and must equal the canonical digest of the persisted
        # input payload. The recomputed value is used only to *check* —
        # never trusted in place of the stored digest.
        stored_digest = record.input_digest
        if not stored_digest:
            raise ReceiptIntegrityError("Persisted receipt has no input digest.")
        if _input_digest(record.input_data or {}) != stored_digest:
            raise ReceiptIntegrityError(
                "Persisted input digest does not match the persisted input payload."
            )
        return M1PersistedReceipt(
            execution_id=record.id,
            owner_id=workflow.owner_id,
            workflow_id=record.workflow_id,
            workflow_revision_id=record.revision_id or "",
            idempotency_key=record.idempotency_key or "",
            input_digest=stored_digest,
            status=record.status,
            output_result=record.output_data,
            error_message=record.error_message,
            error_code=record.error_code,
            failed_node_id=record.failed_node_id,
            node_logs=record.node_logs,
            metrics=record.metrics,
        )


class M4EngineRunner:
    """Dispatch the existing M4 engine, stamping the authorized revision id."""

    def __init__(self, engine=None) -> None:
        if engine is None:
            from app.engine.runner import execution_engine

            engine = execution_engine
        self._engine = engine
        self.dispatch_count = 0

    async def execute(
        self,
        workflow: dict[str, Any],
        inputs: dict[str, Any],
        execution_id: str,
        workflow_revision_id: str,
    ):
        self.dispatch_count += 1
        started = time.perf_counter()
        try:
            report = await self._engine.execute(
                workflow=workflow,
                inputs=inputs,
                execution_id=execution_id,
            )
        except Exception as exc:  # engine-level failures become FAILED evidence
            from app.engine.types import ExecutionEngineError
            from app.schemas.execution import (
                ExecutionMetrics,
                ExecutionReportResponse,
                ExecutionStatus,
            )

            if not isinstance(exc, ExecutionEngineError):
                raise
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
                error_message=exc.message,
                error_code=exc.error_code.value
                if isinstance(getattr(exc, "error_code", None), Enum)
                else str(getattr(exc, "error_code", "UNKNOWN_ERROR")),
                failed_node_id=exc.node_id,
                node_logs=[],
                metrics=ExecutionMetrics(
                    execution_id=execution_id,
                    workflow_id=workflow_id,
                    total_duration_ms=elapsed_ms,
                    failed_node_id=exc.node_id,
                ),
            )
        report.workflow_revision_id = workflow_revision_id
        return report


# ---------------------------------------------------------------------------
# Isolated candidate execution for Member 6 repair verification (Phase 6)
# ---------------------------------------------------------------------------

# Node types whose handlers perform only local, side-effect-free computation.
# LLM (provider calls), Tool (outbound registry calls), Document Reader
# (filesystem reads), and Human Approval (external/human side effects) are
# deliberately excluded from candidate execution.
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
    """In-process candidate idempotency registry.

    Durable candidate persistence is BLOCKED on Member 1 candidate-revision
    registration (see report): M1's execution claim validates revision ids
    against ``workflow_revisions`` and ``revision_id`` is a foreign key, so
    an unregistered candidate id cannot be claimed/persisted there without
    an M1 interface. This registry only deduplicates within the process.
    """

    def __init__(self) -> None:
        import threading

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
) -> IsolatedCandidateResult:
    """Execute a registered candidate graph in isolation.

    Gates (all before dispatch): authenticated registered subject, exact
    registered graph digest, and the side-effect node policy. The candidate
    runs under a distinct server-generated run id and never touches
    production execution identity or receipts. Persistence beyond the
    in-process registry awaits Member 1 candidate registration.
    """
    import uuid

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
    assert_candidate_side_effect_safe(graph)

    registry = registry or _default_candidate_registry
    input_digest = _input_digest(inputs)
    idempotency_key = (candidate_revision_id, input_digest)
    existing = registry.get(idempotency_key)
    if existing is not None:
        return existing

    run_id = str(uuid.uuid4())
    runner = M4EngineRunner(engine)
    report = await runner.execute(
        copy.deepcopy(dict(graph)),
        copy.deepcopy(dict(inputs)),
        run_id,
        candidate_revision_id,
    )
    result = IsolatedCandidateResult(
        run_id=run_id,
        workflow_id=workflow_id,
        candidate_revision_id=candidate_revision_id,
        status=_status_str(report.status),
        output_result=jsonable(report.result),
        error_message=report.error_message,
        error_code=_status_str(report.error_code) if report.error_code is not None else None,
        failed_node_id=report.failed_node_id,
        node_logs=jsonable(report.node_logs),
        metrics=jsonable(report.metrics),
        input_digest=input_digest,
    )
    registry.put(idempotency_key, result)
    return result


def build_authorized_execution_adapter(
    db,
    *,
    inputs: Mapping[str, Any],
    engine=None,
    require_registered_graph_digest: bool = False,
) -> Member4AuthorizedExecutionAdapter:
    """Compose the adapter over M1 services for one authorized request."""
    service = WorkflowService(db)
    return Member4AuthorizedExecutionAdapter(
        revisions=M1AuthorizedRevisionReader(
            service,
            require_registered_graph_digest=require_registered_graph_digest,
        ),
        receipts=M1ExecutionReceiptStore(service, inputs=inputs),
        runner=M4EngineRunner(engine),
    )

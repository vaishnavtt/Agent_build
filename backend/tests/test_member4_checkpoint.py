"""Checkpoint tests on the approved common base (no held M1 foundation).

Covers: canonical input-digest golden vectors, untrusted-receipt rejection
at the accepted adapter entry point, engine port smoke (duration units),
and isolated candidate execution incl. Member 6's IsolatedCandidateConsumer.
"""

import asyncio
import copy
import hashlib
import json
from types import SimpleNamespace

import pytest

from app.services.member4_execution_adapter import (
    InvalidExecutionInput,
    Member4AuthorizedExecutionAdapter,
    ReceiptIntegrityError,
    _input_digest,
)
from app.services.member4_candidate_execution import (
    CandidateExecutionRegistry,
    assert_candidate_side_effect_safe,
    canonical_graph_digest,
    execute_isolated_candidate,
)

NODES = [
    {"id": "in1", "type": "Input", "name": "Input", "position": {"x": 0, "y": 0}, "config": {"required": True}},
    {"id": "out1", "type": "Output", "name": "Output", "position": {"x": 1, "y": 0}, "config": {}},
]
EDGES = [{"id": "e1", "source": "in1", "target": "out1"}]
BASELINE_REF = {"baseline_id": "bl-0123456789abcdef", "baseline_digest": "a" * 64}


def _golden_digest(payload):
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _principal(subject="alice"):
    return SimpleNamespace(principal_id=subject, is_authenticated=True)


def _graph(workflow_id="wf-1", with_baseline=True):
    graph = {
        "id": workflow_id,
        "schemaVersion": "1.0.0",
        "metadata": {"id": workflow_id, "name": "Checkpoint WF"},
        "configuration": {},
        "nodes": copy.deepcopy(NODES),
        "edges": copy.deepcopy(EDGES),
    }
    if with_baseline:
        graph["metadata"]["requirements_baseline"] = copy.deepcopy(BASELINE_REF)
    return graph


# --- Phase 3: unicode digest goldens ---------------------------------------

@pytest.mark.parametrize(
    "payload",
    [
        {"in1": "plain-ascii"},
        {"in1": "héllo-₹-✓"},
        {"in1": "x", "nested": {"deep": [1, 2, {"k": "v✓"}], "n": 3.5, "flag": True, "none": None}},
        {},
    ],
)
def test_input_digest_golden_vectors(payload):
    assert _input_digest(payload) == _golden_digest(payload)


def test_input_digest_rejects_non_finite_and_non_object():
    with pytest.raises(InvalidExecutionInput):
        _input_digest({"x": float("nan")})
    with pytest.raises(InvalidExecutionInput):
        _input_digest({"x": float("inf")})
    with pytest.raises(InvalidExecutionInput):
        _input_digest(["not", "a", "mapping"])


def test_input_digest_tampered_value_differs():
    payload = {"in1": "genuine"}
    assert _input_digest({"in1": "tampered"}) != _input_digest(payload)


# --- Phase 2: untrusted receipt rejection at accepted adapter entry point ---

def _receipt(**overrides):
    fields = {
        "execution_id": "exec-1",
        "owner_id": "alice",
        "workflow_id": "wf-1",
        "workflow_revision_id": "rev-1",
        "idempotency_key": "key-1",
        "input_digest": _input_digest({"in1": "x"}),
        "status": "SUCCESS",
        "output_result": {"result": "x"},
        "error_message": None,
        "error_code": None,
        "failed_node_id": None,
        "node_logs": [],
        "metrics": {"total_duration_ms": 1.0},
    }
    fields.update(overrides)
    return SimpleNamespace(**fields)


def _reader(receipt):
    return SimpleNamespace(get_authorized_receipt=lambda principal, execution_id: receipt)


def _read(receipt, principal=None):
    return Member4AuthorizedExecutionAdapter.read_terminal_receipt(
        _reader(receipt), principal=principal or _principal(), execution_id="exec-1"
    )


def test_untrusted_receipt_rejected_despite_success_status():
    with pytest.raises(ReceiptIntegrityError):
        _read(_receipt(is_trusted=False))


def test_untrusted_failed_receipt_rejected():
    with pytest.raises(ReceiptIntegrityError):
        _read(_receipt(is_trusted=False, status="FAILED", error_code="X", failed_node_id="in1"))


def test_trusted_receipt_returned():
    receipt = _read(_receipt(is_trusted=True))
    assert receipt.execution_id == "exec-1"


def test_invalid_trust_metadata_rejected():
    with pytest.raises(ReceiptIntegrityError):
        _read(_receipt(is_trusted="yes"))


def test_missing_trust_metadata_legacy_accepted_at_adapter_layer():
    # Accepted common protocol predates trust metadata; strict missing-trust
    # rejection is enforced at the persistence binding once M1 migration
    # 006 is accepted (documented dependency, not silently assumed).
    receipt = _read(_receipt())
    assert receipt.execution_id == "exec-1"


def test_cross_user_receipt_denied():
    with pytest.raises((PermissionError, ReceiptIntegrityError)):
        _read(_receipt(is_trusted=True), principal=_principal("bob"))


# --- Engine port smoke + duration units (Phase 7) ---------------------------

def test_engine_input_output_and_duration_units_ms():
    from app.engine.runner import execution_engine

    graph = _graph(with_baseline=False)
    report = asyncio.run(
        execution_engine.execute(workflow=graph, inputs={"in1": "smoke"}, execution_id="smoke-1")
    )
    assert report.status.value == "SUCCESS"
    assert report.result["result"] == "smoke"
    # metrics total_duration_ms is milliseconds (float >= 0).
    assert isinstance(report.metrics.total_duration_ms, float)
    assert report.metrics.total_duration_ms >= 0
    assert report.total_duration_ms == report.metrics.total_duration_ms


# --- Phase 6: isolated candidate execution ----------------------------------

def _run_candidate(principal, graph, inputs, *, digest=None, subject=None, registry=None):
    return asyncio.run(
        execute_isolated_candidate(
            principal=principal,
            workflow_id="wf-1",
            candidate_revision_id="candidate-rev-1",
            graph=graph,
            inputs=inputs,
            expected_graph_digest=digest if digest is not None else canonical_graph_digest(graph),
            registered_subject_id=subject if subject is not None else principal.principal_id,
            registry=registry or CandidateExecutionRegistry(),
        )
    )


def test_candidate_executes_distinct_identity():
    result = _run_candidate(_principal(), _graph(), {"in1": "cand"})
    assert result.status == "SUCCESS"
    assert result.output_result["result"] == "cand"
    assert result.candidate_revision_id == "candidate-rev-1"
    assert result.run_id and result.run_id.strip() == result.run_id


def test_candidate_digest_mismatch_rejected():
    graph = _graph()
    tampered = copy.deepcopy(graph)
    tampered["nodes"] = tampered["nodes"][:1]
    with pytest.raises(ValueError):
        _run_candidate(_principal(), tampered, {"in1": "x"}, digest=canonical_graph_digest(graph))


def test_candidate_wrong_subject_and_unsafe_nodes_rejected():
    with pytest.raises(PermissionError):
        _run_candidate(_principal("bob"), _graph(), {"in1": "x"}, subject="alice")
    graph = _graph()
    graph["nodes"][1] = {"id": "evil", "type": "LLM", "name": "LLM", "position": {"x": 1, "y": 0}, "config": {}}
    with pytest.raises(PermissionError):
        _run_candidate(_principal(), graph, {"in1": "x"})
    with pytest.raises(PermissionError):
        assert_candidate_side_effect_safe(graph)


def test_candidate_duplicate_same_run_id():
    registry = CandidateExecutionRegistry()
    first = _run_candidate(_principal(), _graph(), {"in1": "dup"}, registry=registry)
    second = _run_candidate(_principal(), _graph(), {"in1": "dup"}, registry=registry)
    assert second.run_id == first.run_id
    third = _run_candidate(_principal(), _graph(), {"in1": "other"}, registry=registry)
    assert third.run_id != first.run_id


def test_m6_isolated_candidate_consumer_interop():
    from app.services.repair.candidate_execution import (
        CandidateRegistration,
        IsolatedCandidateConsumer,
    )
    from app.services.repair.graph_policy import canonical, fingerprint
    from app.services.repair.recovery_contracts import RecoveryScope
    from app.services.repair.service import WorkflowSnapshot
    from app.services.repair.structural import StructuralCandidateIdentity

    alice = _principal()
    original_graph = _graph()
    candidate_graph = _graph()
    candidate_graph["nodes"][1]["position"] = {"x": 9, "y": 0}
    original = WorkflowSnapshot("wf-1", "rev-original", canonical(original_graph))
    candidate = WorkflowSnapshot("wf-1", "candidate-rev-1", canonical(candidate_graph))
    scope = RecoveryScope(
        workflow_id="wf-1", workflow_revision_id="rev-original", execution_run_id="production-run"
    )
    registration = CandidateRegistration(
        scope=scope,
        subject_id="alice",
        original=original,
        original_graph_digest=fingerprint(original_graph),
        candidate=StructuralCandidateIdentity(
            "wf-1", "candidate-rev-1", fingerprint(candidate_graph)
        ),
        requirements_reference=(BASELINE_REF["baseline_id"], BASELINE_REF["baseline_digest"]),
    )

    async def runner(**kwargs):
        return await execute_isolated_candidate(registry=CandidateExecutionRegistry(), **kwargs)

    consumer = IsolatedCandidateConsumer(
        lambda principal, sc, cand_id: registration if cand_id == "candidate-rev-1" else None,
        assert_candidate_side_effect_safe,
        runner,
    )
    result = asyncio.run(consumer.execute(alice, scope, candidate, {"in1": "interop"}))
    assert result.status == "SUCCESS"
    assert result.candidate_revision_id == "candidate-rev-1"
    assert result.run_id != "production-run"
    assert result.input_digest == _input_digest({"in1": "interop"})

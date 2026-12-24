"""Contract tests for the M4-facing M1 registered-case execution adapter.

The strict service double below mirrors the exact Member 1 checkpoint
``35b7a1fa4c9585dc4b9aa65ebbf90ef467d57c52`` callable names, keyword-only
arguments and persisted row fields. The Phase 3 integration branch is based on
published M4 checkpoint ``a9c72042161a6b279c47c05cd0d5f72f43b1b756`` with M1
``35b7a1f`` merged. Actual database-backed M1 persistence tests live in
``test_member4_m1_registered_case_provider.py``.
"""

import asyncio
import copy
import inspect
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.schemas.workflow import (
    ExecutionClaimOutcome,
    ExecutionClaimResponse,
)
from app.services.member4_execution_adapter import (
    ClaimState,
    IdempotencyConflict,
    Member4AuthorizedExecutionAdapter,
    ReceiptIntegrityError,
    RegisteredCaseBinding,
    RegisteredCaseClaimProvider,
    RegisteredClaimProvenance,
    WorkflowRevisionUnavailable,
    _input_digest,
)
from app.services.member4_execution_bindings import (
    M1ExecutionReceiptStore,
    canonical_graph_digest,
)

WORKFLOW_ID = "workflow-1"
REVISION_ID = "revision-1"
CASE_ID = "case-1"
DEFINITION_REVISION_ID = "definition-case-1"
DEFINITION_DIGEST = "d" * 64
BASELINE_ID = "bl-0123456789abcdef"
BASELINE_DIGEST = "a" * 64
EXECUTION_ID = "exec-1"
OWNER_ID = "owner"
PAYLOAD = {"in1": "héllo-₹"}

NODES = [
    {
        "id": "in1",
        "type": "Input",
        "name": "Input",
        "position": {"x": 0, "y": 0},
        "config": {"required": True},
    },
    {
        "id": "out1",
        "type": "Output",
        "name": "Output",
        "position": {"x": 1, "y": 0},
        "config": {},
    },
]
EDGES = [{"id": "e1", "source": "in1", "target": "out1"}]

OWNER = SimpleNamespace(principal_id=OWNER_ID, is_authenticated=True)


def _snapshot():
    snapshot = {
        "id": WORKFLOW_ID,
        "name": "Registered case workflow",
        "revision_id": REVISION_ID,
        "metadata": {
            "id": WORKFLOW_ID,
            "name": "Registered case workflow",
            "requirements_baseline": {
                "baseline_id": BASELINE_ID,
                "baseline_digest": BASELINE_DIGEST,
            },
        },
        "nodes": copy.deepcopy(NODES),
        "edges": copy.deepcopy(EDGES),
    }
    return snapshot


def _revision(**overrides):
    snapshot = _snapshot()
    fields = {
        "id": REVISION_ID,
        "workflow_id": WORKFLOW_ID,
        "snapshot": snapshot,
        "graph_digest": canonical_graph_digest(snapshot),
        "requirements_baseline": {
            "baseline_id": BASELINE_ID,
            "baseline_digest": BASELINE_DIGEST,
        },
        "baseline_id": BASELINE_ID,
        "baseline_digest": BASELINE_DIGEST,
        "is_candidate": False,
    }
    fields.update(overrides)
    return SimpleNamespace(**fields)


class StubM1Service:
    """Strict M1 35b7a1f callable-shape contract double (not persistence)."""

    def __init__(
        self,
        *,
        owner_id=OWNER_ID,
        workflow_id=WORKFLOW_ID,
        revision=None,
        claim_mode="new",
        persisted_overrides=None,
        provenance_mode="default",
    ):
        self.owner_id = owner_id
        self.workflow_id = workflow_id
        self.revision = _revision() if revision is None else revision
        self.claim_mode = claim_mode
        self.persisted_overrides = dict(persisted_overrides or {})
        self.provenance_mode = provenance_mode
        self.claim_calls = []
        self.get_execution_calls = []
        self.provenance_calls = []
        self.receipt_calls = []
        self.update_calls = []
        self.rows = {}

    def get_workflow(self, workflow_id, include_inactive=False):
        if workflow_id != self.workflow_id:
            return None
        return SimpleNamespace(id=self.workflow_id, owner_id=self.owner_id)

    def get_revision(self, workflow_id, revision_id):
        if (workflow_id, revision_id) != (
            self.revision.workflow_id,
            self.revision.id,
        ):
            return None
        return self.revision

    def claim_execution(
        self,
        workflow_id,
        claim_in,
        *,
        case_id=None,
        definition_digest=None,
        claim_id=None,
        baseline_id=None,
        baseline_digest=None,
        definition_revision_id=None,
    ):
        self.claim_calls.append(
            {
                "workflow_id": workflow_id,
                "claim_in": claim_in,
                "case_id": case_id,
                "definition_digest": definition_digest,
                "claim_id": claim_id,
                "baseline_id": baseline_id,
                "baseline_digest": baseline_digest,
                "definition_revision_id": definition_revision_id,
            }
        )
        digest = _input_digest(claim_in.input_payload)
        if self.claim_mode == "conflict":
            return ExecutionClaimResponse(
                outcome=ExecutionClaimOutcome.CONFLICT,
                should_dispatch=False,
                execution_id="existing-execution",
                execution=None,
                idempotency_key=claim_in.idempotency_key,
                input_digest=digest,
                revision_id=claim_in.revision_id,
            )
        row = SimpleNamespace(
            id=EXECUTION_ID,
            workflow_id=workflow_id,
            revision_id=claim_in.revision_id,
            idempotency_key=claim_in.idempotency_key,
            input_digest=digest,
            input_data=copy.deepcopy(claim_in.input_payload),
            status=claim_in.initial_status or "running",
            is_trusted=False,
            case_id=case_id,
            definition_revision_id=definition_revision_id,
            definition_digest=definition_digest,
            baseline_id=baseline_id,
            baseline_digest=baseline_digest,
            claim_id=claim_id,
            output_data=None,
            error_message=None,
            error_code=None,
            failed_node_id=None,
            node_logs=None,
            metrics=None,
            workflow=SimpleNamespace(owner_id=self.owner_id),
        )
        for name, value in self.persisted_overrides.items():
            setattr(row, name, value)
        self.rows[EXECUTION_ID] = row
        return ExecutionClaimResponse(
            outcome=ExecutionClaimOutcome.NEWLY_CLAIMED,
            should_dispatch=True,
            execution_id=EXECUTION_ID,
            execution=None,
            idempotency_key=claim_in.idempotency_key,
            input_digest=digest,
            revision_id=claim_in.revision_id,
        )

    def get_execution(self, execution_id):
        self.get_execution_calls.append({"execution_id": execution_id})
        return self.rows.get(execution_id)

    def get_registered_case_provenance(self, execution_id, principal):
        self.provenance_calls.append(
            {"execution_id": execution_id, "principal": principal}
        )
        if self.provenance_mode == "403":
            raise HTTPException(status_code=403, detail="denied")
        if self.provenance_mode == "404":
            raise HTTPException(status_code=404, detail="missing")
        if self.provenance_mode == "none":
            return None
        if self.provenance_mode == "wrong-type":
            return SimpleNamespace(execution_id=execution_id)
        row = self.rows.get(execution_id)
        if row is None:
            raise HTTPException(status_code=404, detail="missing")
        provenance_execution_id = (
            "other-execution"
            if self.provenance_mode == "different-execution"
            else row.id
        )
        return RegisteredClaimProvenance(
            claim_id=row.claim_id,
            execution_id=provenance_execution_id,
            owner_id=self.owner_id,
            workflow_id=row.workflow_id,
            workflow_revision_id=row.revision_id,
            baseline_id=row.baseline_id,
            baseline_digest=row.baseline_digest,
            case_id=row.case_id,
            definition_revision_id=row.definition_revision_id,
            definition_digest=row.definition_digest,
            input_digest=row.input_digest,
            idempotency_key=row.idempotency_key,
        )

    def get_authorized_execution_receipt(self, execution_id, principal):
        self.receipt_calls.append(
            {"execution_id": execution_id, "principal": principal}
        )
        if principal.principal_id != self.owner_id:
            raise HTTPException(status_code=403, detail="denied")
        row = self.rows.get(execution_id)
        if row is None:
            raise HTTPException(status_code=404, detail="missing")
        return row

    def update_execution(
        self,
        execution_id,
        execution_in,
        *,
        principal=None,
        trusted_runner=None,
    ):
        self.update_calls.append(
            {
                "execution_id": execution_id,
                "execution_in": execution_in,
                "principal": principal,
                "trusted_runner": trusted_runner,
            }
        )
        if trusted_runner is not True and principal is None:
            raise HTTPException(status_code=403, detail="untrusted")
        if trusted_runner is False:
            raise HTTPException(status_code=403, detail="untrusted")
        row = self.rows.get(execution_id)
        if row is None:
            return None
        update_data = execution_in.model_dump(exclude_unset=True)
        for field, value in update_data.items():
            if field == "status":
                row.status = value
            elif field == "output_result":
                row.output_data = value
            else:
                setattr(row, field, value)
        row.is_trusted = True
        return row


class CountingRunner:
    def __init__(self):
        self.dispatch_count = 0

    async def execute(self, workflow, inputs, execution_id, workflow_revision_id):
        self.dispatch_count += 1
        return SimpleNamespace(
            execution_id=execution_id,
            workflow_id=workflow.get("id"),
            workflow_revision_id=workflow_revision_id,
            status="SUCCESS",
            result={"result": inputs["in1"]},
            error_message=None,
            error_code=None,
            failed_node_id=None,
            node_logs=[{"node_id": "in1", "status": "SUCCESS"}],
            metrics={"total_duration_ms": 5.0},
        )


class ContractRevisionReader:
    def __init__(self, service):
        self.service = service

    def get_authorized_revision(self, principal, workflow_id, revision_id):
        if principal.principal_id != self.service.owner_id:
            raise PermissionError("Workflow access denied.")
        return self.service.get_revision(
            workflow_id=workflow_id,
            revision_id=revision_id,
        )


def _store(service):
    return M1ExecutionReceiptStore(service, inputs=PAYLOAD)


def _binding():
    return RegisteredCaseBinding(
        case_id=CASE_ID,
        definition_revision_id=DEFINITION_REVISION_ID,
        definition_digest=DEFINITION_DIGEST,
    )


def _claim(store):
    return store.claim_registered_case(
        owner_id=OWNER_ID,
        workflow_id=WORKFLOW_ID,
        workflow_revision_id=REVISION_ID,
        idempotency_key="claim-key-1",
        input_digest=_input_digest(PAYLOAD),
        case_id=CASE_ID,
        definition_revision_id=DEFINITION_REVISION_ID,
        definition_digest=DEFINITION_DIGEST,
    )


def _run_adapter(service, runner):
    adapter = Member4AuthorizedExecutionAdapter(
        revisions=ContractRevisionReader(service),
        receipts=_store(service),
        runner=runner,
    )
    return asyncio.run(
        adapter.execute(
            principal=OWNER,
            workflow_id=WORKFLOW_ID,
            workflow_revision_id=REVISION_ID,
            idempotency_key="claim-key-1",
            inputs=copy.deepcopy(PAYLOAD),
            registered_case=_binding(),
        )
    )


def test_claim_registered_case_maps_all_fields_and_verifies_persisted_row():
    service = StubM1Service()
    store = _store(service)
    claim = _claim(store)

    assert claim.state is ClaimState.CLAIMED
    assert claim.execution_id == EXECUTION_ID
    assert claim.owner_id == OWNER_ID
    assert claim.workflow_id == WORKFLOW_ID
    assert claim.workflow_revision_id == REVISION_ID
    assert claim.idempotency_key == "claim-key-1"
    assert claim.input_digest == _input_digest(PAYLOAD)
    assert claim.case_id == CASE_ID
    assert claim.definition_revision_id == DEFINITION_REVISION_ID
    assert claim.definition_digest == DEFINITION_DIGEST

    assert len(service.claim_calls) == 1
    call = service.claim_calls[0]
    assert call["workflow_id"] == WORKFLOW_ID
    assert call["claim_in"].idempotency_key == "claim-key-1"
    assert call["claim_in"].revision_id == REVISION_ID
    assert call["claim_in"].input_payload == PAYLOAD
    assert call["claim_in"].initial_status == "running"
    assert call["case_id"] == CASE_ID
    assert call["definition_digest"] == DEFINITION_DIGEST
    assert call["claim_id"] == "claim-key-1"
    assert call["baseline_id"] == BASELINE_ID
    assert call["baseline_digest"] == BASELINE_DIGEST
    assert call["definition_revision_id"] == DEFINITION_REVISION_ID
    assert service.get_execution_calls == [{"execution_id": EXECUTION_ID}]

    row = service.rows[EXECUTION_ID]
    assert row.case_id == CASE_ID
    assert row.definition_revision_id == DEFINITION_REVISION_ID
    assert row.definition_digest == DEFINITION_DIGEST
    assert row.baseline_id == BASELINE_ID
    assert row.baseline_digest == BASELINE_DIGEST
    assert row.claim_id == "claim-key-1"


@pytest.mark.parametrize(
    "definition_revision_id",
    [None, "", " definition-case-1", "definition-case-1 ", "x" * 129],
)
def test_claim_registered_case_rejects_missing_or_invalid_definition_revision_id(
    definition_revision_id,
):
    service = StubM1Service()
    store = _store(service)
    with pytest.raises(ReceiptIntegrityError):
        store.claim_registered_case(
            owner_id=OWNER_ID,
            workflow_id=WORKFLOW_ID,
            workflow_revision_id=REVISION_ID,
            idempotency_key="claim-key-1",
            input_digest=_input_digest(PAYLOAD),
            case_id=CASE_ID,
            definition_revision_id=definition_revision_id,
            definition_digest=DEFINITION_DIGEST,
        )
    assert service.claim_calls == []


def test_claim_registered_case_rejects_inconsistent_revision_baseline_before_claim():
    service = StubM1Service(revision=_revision(baseline_id="bl-ffffffffffffffff"))
    with pytest.raises(ReceiptIntegrityError):
        _claim(_store(service))
    assert service.claim_calls == []


def test_claim_registered_case_rejects_input_digest_mismatch_before_claim():
    service = StubM1Service()
    store = _store(service)
    with pytest.raises(ReceiptIntegrityError):
        store.claim_registered_case(
            owner_id=OWNER_ID,
            workflow_id=WORKFLOW_ID,
            workflow_revision_id=REVISION_ID,
            idempotency_key="claim-key-1",
            input_digest="b" * 64,
            case_id=CASE_ID,
            definition_revision_id=DEFINITION_REVISION_ID,
            definition_digest=DEFINITION_DIGEST,
        )
    assert service.claim_calls == []


def test_claim_registered_case_rejects_missing_authoritative_revision_before_claim():
    service = StubM1Service()
    service.revision = _revision(id="other-revision")
    with pytest.raises(WorkflowRevisionUnavailable):
        _claim(_store(service))
    assert service.claim_calls == []


def test_claim_registered_case_rejects_missing_or_wrong_owner_before_claim():
    service = StubM1Service(owner_id="someone-else")
    with pytest.raises(PermissionError):
        _claim(_store(service))
    assert service.claim_calls == []


def test_rejected_persisted_binding_produces_zero_dispatch():
    service = StubM1Service(persisted_overrides={"definition_revision_id": None})
    runner = CountingRunner()
    with pytest.raises(ReceiptIntegrityError):
        _run_adapter(service, runner)
    assert runner.dispatch_count == 0
    assert len(service.claim_calls) == 1
    assert service.update_calls == []


def test_conflicting_claim_produces_zero_dispatch():
    service = StubM1Service(claim_mode="conflict")
    runner = CountingRunner()
    with pytest.raises(IdempotencyConflict):
        _run_adapter(service, runner)
    assert runner.dispatch_count == 0
    assert len(service.claim_calls) == 1
    assert service.update_calls == []


def test_rejected_claim_via_persisted_baseline_mismatch_produces_zero_dispatch():
    service = StubM1Service(persisted_overrides={"baseline_digest": "c" * 64})
    runner = CountingRunner()
    with pytest.raises(ReceiptIntegrityError):
        _run_adapter(service, runner)
    assert runner.dispatch_count == 0
    assert service.update_calls == []


def test_registered_case_adapter_full_contract_flow():
    service = StubM1Service()
    runner = CountingRunner()
    result = _run_adapter(service, runner)

    assert result.status == "SUCCESS"
    assert result.execution_id == EXECUTION_ID
    assert result.case_id == CASE_ID
    assert result.definition_revision_id == DEFINITION_REVISION_ID
    assert result.definition_digest == DEFINITION_DIGEST
    assert runner.dispatch_count == 1
    assert len(service.claim_calls) == 1
    assert len(service.update_calls) == 1
    assert service.update_calls[0]["execution_id"] == EXECUTION_ID
    assert service.update_calls[0]["trusted_runner"] is True
    assert service.receipt_calls == [
        {"execution_id": EXECUTION_ID, "principal": OWNER}
    ]
    assert service.provenance_calls == [
        {"execution_id": EXECUTION_ID, "principal": OWNER}
    ]
    assert result.receipt.case_id == CASE_ID
    assert result.receipt.definition_revision_id == DEFINITION_REVISION_ID
    assert result.receipt.definition_digest == DEFINITION_DIGEST


def test_provenance_uses_exact_m1_positional_order_and_maps_outcomes():
    service = StubM1Service()
    store = _store(service)
    _claim(store)

    provenance = store.get_registered_case_provenance(
        principal=OWNER,
        execution_id=EXECUTION_ID,
    )
    assert provenance == RegisteredClaimProvenance(
        claim_id="claim-key-1",
        execution_id=EXECUTION_ID,
        owner_id=OWNER_ID,
        workflow_id=WORKFLOW_ID,
        workflow_revision_id=REVISION_ID,
        baseline_id=BASELINE_ID,
        baseline_digest=BASELINE_DIGEST,
        case_id=CASE_ID,
        definition_revision_id=DEFINITION_REVISION_ID,
        definition_digest=DEFINITION_DIGEST,
        input_digest=_input_digest(PAYLOAD),
        idempotency_key="claim-key-1",
    )
    assert service.provenance_calls == [
        {"execution_id": EXECUTION_ID, "principal": OWNER}
    ]

    for mode, expected in (
        ("none", None),
        ("404", None),
    ):
        service.provenance_mode = mode
        assert (
            store.get_registered_case_provenance(
                principal=OWNER, execution_id=EXECUTION_ID
            )
            is expected
        )

    service.provenance_mode = "403"
    with pytest.raises(PermissionError):
        store.get_registered_case_provenance(
            principal=OWNER, execution_id=EXECUTION_ID
        )

    for mode in ("wrong-type", "different-execution"):
        service.provenance_mode = mode
        with pytest.raises(ReceiptIntegrityError):
            store.get_registered_case_provenance(
                principal=OWNER, execution_id=EXECUTION_ID
            )


def test_authorized_receipt_uses_exact_m1_positional_order_and_preserves_unbound_history():
    service = StubM1Service()
    store = _store(service)
    _claim(store)
    service.rows[EXECUTION_ID].is_trusted = True

    receipt = store.get_authorized_receipt(
        principal=OWNER,
        execution_id=EXECUTION_ID,
    )
    assert service.receipt_calls == [
        {"execution_id": EXECUTION_ID, "principal": OWNER}
    ]
    assert receipt.is_trusted is True
    assert receipt.case_id == CASE_ID
    assert receipt.definition_revision_id == DEFINITION_REVISION_ID
    assert receipt.definition_digest == DEFINITION_DIGEST

    historical = StubM1Service()
    historical_store = _store(historical)
    historical.rows[EXECUTION_ID] = SimpleNamespace(
        id=EXECUTION_ID,
        workflow_id=WORKFLOW_ID,
        revision_id=REVISION_ID,
        idempotency_key="historical-key",
        input_digest=_input_digest(PAYLOAD),
        input_data=copy.deepcopy(PAYLOAD),
        status="SUCCESS",
        output_data={"result": "ok"},
        error_message=None,
        error_code=None,
        failed_node_id=None,
        node_logs=[],
        metrics={"total_duration_ms": 1.0},
        is_trusted=True,
        workflow=SimpleNamespace(owner_id=OWNER_ID),
    )
    unbound = historical_store.get_authorized_receipt(
        principal=OWNER,
        execution_id=EXECUTION_ID,
    )
    assert unbound.case_id is None
    assert unbound.definition_revision_id is None
    assert unbound.definition_digest is None


def test_m4_adapter_claim_registered_case_signature_is_exact_and_keyword_only():
    expected = [
        "self",
        "owner_id",
        "workflow_id",
        "workflow_revision_id",
        "idempotency_key",
        "input_digest",
        "case_id",
        "definition_revision_id",
        "definition_digest",
    ]
    for target in (M1ExecutionReceiptStore, RegisteredCaseClaimProvider):
        signature = inspect.signature(target.claim_registered_case)
        assert list(signature.parameters) == expected
        for parameter in list(signature.parameters.values())[1:]:
            assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
            assert parameter.default is inspect.Parameter.empty
        # Caller-substituted baseline identity is never part of M4's claim.
        assert "baseline_id" not in signature.parameters
        assert "baseline_digest" not in signature.parameters


def test_claim_registered_case_without_definition_revision_argument_never_claims():
    service = StubM1Service()
    store = _store(service)
    with pytest.raises(TypeError):
        store.claim_registered_case(
            owner_id=OWNER_ID,
            workflow_id=WORKFLOW_ID,
            workflow_revision_id=REVISION_ID,
            idempotency_key="claim-key-1",
            input_digest=_input_digest(PAYLOAD),
            case_id=CASE_ID,
            definition_digest=DEFINITION_DIGEST,
        )
    assert service.claim_calls == []


def test_claim_registered_case_rejects_tampered_revision_graph_before_claim():
    service = StubM1Service(revision=_revision(graph_digest="0" * 64))
    with pytest.raises(WorkflowRevisionUnavailable):
        _claim(_store(service))
    assert service.claim_calls == []

import inspect

import pytest
from fastapi import HTTPException

from app.core.security import VerifiedPrincipal, derive_principal_id
from app.schemas.workflow import ExecutionClaimRequest, WorkflowCreate
from app.services.member4_execution_bindings import M1ExecutionReceiptStore
from app.services.workflow_service import WorkflowService

ISSUER = "https://test-project.supabase.co/auth/v1"


def make_principal(subject):
    return VerifiedPrincipal(
        principal_id=derive_principal_id(ISSUER, subject),
        issuer=ISSUER,
        subject=subject,
        provider_role="authenticated",
        roles=["user"],
        permissions=[],
        is_authenticated=True,
    )


def _workflow(db_session):
    service = WorkflowService(db_session)
    workflow = service.create_workflow(
        WorkflowCreate(name="Correction WF", nodes=[{"id": "n1"}], edges=[]),
        creator_id="owner",
    )
    revision = service.get_revision(workflow.id, workflow.active_revision_id)
    revision.baseline_id = "bl-1"
    revision.baseline_digest = "c" * 64
    revision.requirements_baseline = {"baseline_id": "bl-1", "baseline_digest": "c" * 64}
    db_session.commit()
    return service, workflow


def test_store_claim_registered_case_requires_definition_revision_id():
    signature = inspect.signature(M1ExecutionReceiptStore.claim_registered_case)
    params = list(signature.parameters.values())
    assert [param.name for param in params] == [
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
    definition_revision = signature.parameters["definition_revision_id"]
    assert definition_revision.default is inspect.Parameter.empty


def test_store_missing_definition_revision_id_is_rejected():
    from app.services.workflow_service import WorkflowService

    service = WorkflowService.__new__(WorkflowService)
    store = M1ExecutionReceiptStore(service, inputs={"a": 1})
    with pytest.raises(TypeError):
        store.claim_registered_case(
            owner_id="owner",
            workflow_id="wf-1",
            workflow_revision_id="rev-1",
            idempotency_key="key-1",
            input_digest="a" * 64,
            case_id="case-1",
            definition_digest="b" * 64,
        )


def test_matching_stored_and_revision_baseline_accepted(db_session):
    service, workflow = _workflow(db_session)
    digest = "a" * 64
    request = ExecutionClaimRequest(
        idempotency_key="corr-match",
        revision_id=workflow.active_revision_id,
        input_payload={"a": 1},
    )
    claimed = service.claim_execution(
        workflow.id,
        request,
        case_id="case-1",
        definition_digest=digest,
        definition_revision_id="definition-1",
    )
    owner = make_principal("corr-owner")
    # Re-create workflow under owner to satisfy authorization.
    service2 = WorkflowService(db_session)
    wf2 = service2.create_workflow(
        WorkflowCreate(name="Correction WF2", nodes=[{"id": "n1"}], edges=[]),
        creator_id=owner.principal_id,
        principal=owner,
    )
    rev2 = service2.get_revision(wf2.id, wf2.active_revision_id)
    rev2.baseline_id = "bl-1"
    rev2.baseline_digest = "c" * 64
    rev2.requirements_baseline = {"baseline_id": "bl-1", "baseline_digest": "c" * 64}
    db_session.commit()
    req2 = ExecutionClaimRequest(
        idempotency_key="corr-match-2",
        revision_id=wf2.active_revision_id,
        input_payload={"a": 1},
    )
    claimed2 = service2.claim_execution(
        wf2.id,
        req2,
        case_id="case-1",
        definition_digest=digest,
        definition_revision_id="definition-1",
    )
    provenance = service2.get_registered_case_provenance(claimed2.execution.id, owner)
    assert provenance is not None
    assert provenance.baseline_id == "bl-1"
    assert provenance.baseline_digest == "c" * 64


def test_contradictory_stored_baseline_id_rejected(db_session):
    service, workflow = _workflow(db_session)
    digest = "a" * 64
    request = ExecutionClaimRequest(
        idempotency_key="corr-baseline-id",
        revision_id=workflow.active_revision_id,
        input_payload={"a": 1},
    )
    claimed = service.claim_execution(
        workflow.id,
        request,
        case_id="case-1",
        definition_digest=digest,
        definition_revision_id="definition-1",
        baseline_id="bl-1",
        baseline_digest="c" * 64,
    )
    from app.models.workflow import WorkflowExecutionModel

    row = db_session.query(WorkflowExecutionModel).filter_by(id=claimed.execution.id).one()
    row.baseline_id = "bl-2"
    db_session.commit()

    # Need an owner principal for authorization.
    owner_principal = None
    # Use service principal bypass by making workflow owner match default? Use None-safe path:
    # get_registered_case_provenance requires principal; create one with same id as workflow owner.
    from app.core.security import VerifiedPrincipal, derive_principal_id

    principal = VerifiedPrincipal(
        principal_id="owner",
        issuer=ISSUER,
        subject="owner",
        provider_role="authenticated",
        roles=["user"],
        permissions=[],
        is_authenticated=True,
    )
    provenance = service.get_registered_case_provenance(claimed.execution.id, principal)
    assert provenance is None


def test_contradictory_stored_baseline_digest_rejected(db_session):
    service, workflow = _workflow(db_session)
    digest = "a" * 64
    request = ExecutionClaimRequest(
        idempotency_key="corr-baseline-digest",
        revision_id=workflow.active_revision_id,
        input_payload={"a": 1},
    )
    claimed = service.claim_execution(
        workflow.id,
        request,
        case_id="case-1",
        definition_digest=digest,
        definition_revision_id="definition-1",
        baseline_id="bl-1",
        baseline_digest="c" * 64,
    )
    from app.models.workflow import WorkflowExecutionModel

    row = db_session.query(WorkflowExecutionModel).filter_by(id=claimed.execution.id).one()
    row.baseline_digest = "d" * 64
    db_session.commit()

    from app.core.security import VerifiedPrincipal

    principal = VerifiedPrincipal(
        principal_id="owner",
        issuer=ISSUER,
        subject="owner",
        provider_role="authenticated",
        roles=["user"],
        permissions=[],
        is_authenticated=True,
    )
    provenance = service.get_registered_case_provenance(claimed.execution.id, principal)
    assert provenance is None


def test_legacy_missing_stored_baseline_falls_back(db_session):
    service, workflow = _workflow(db_session)
    digest = "a" * 64
    request = ExecutionClaimRequest(
        idempotency_key="corr-legacy",
        revision_id=workflow.active_revision_id,
        input_payload={"a": 1},
    )
    claimed = service.claim_execution(
        workflow.id,
        request,
        case_id="case-1",
        definition_digest=digest,
        definition_revision_id="definition-1",
    )
    # Simulate a legacy row where stored baseline is absent.
    from app.models.workflow import WorkflowExecutionModel

    row = db_session.query(WorkflowExecutionModel).filter_by(id=claimed.execution.id).one()
    row.baseline_id = None
    row.baseline_digest = None
    db_session.commit()

    from app.core.security import VerifiedPrincipal

    principal = VerifiedPrincipal(
        principal_id="owner",
        issuer=ISSUER,
        subject="owner",
        provider_role="authenticated",
        roles=["user"],
        permissions=[],
        is_authenticated=True,
    )
    provenance = service.get_registered_case_provenance(claimed.execution.id, principal)
    assert provenance is not None
    assert provenance.baseline_id == "bl-1"
    assert provenance.baseline_digest == "c" * 64


def test_ordinary_nonregistered_claim_compatible(db_session):
    service, workflow = _workflow(db_session)
    request = ExecutionClaimRequest(
        idempotency_key="corr-ordinary",
        revision_id=workflow.active_revision_id,
        input_payload={"a": 1},
    )
    claimed = service.claim_execution(workflow.id, request)
    assert claimed.outcome.value == "NEWLY_CLAIMED"
    assert claimed.execution.definition_revision_id is None

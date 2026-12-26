import pytest
from fastapi import HTTPException

from app.core.security import DEFAULT_USER_PERMISSIONS, VerifiedPrincipal, create_service_principal, derive_principal_id
from app.schemas.workflow import ExecutionClaimOutcome, ExecutionClaimRequest, WorkflowCreate
from app.services.workflow_service import WorkflowService


ISSUER = "https://test-project.supabase.co/auth/v1"


def make_principal(subject):
    return VerifiedPrincipal(
        principal_id=derive_principal_id(ISSUER, subject),
        issuer=ISSUER,
        subject=subject,
        provider_role="authenticated",
        roles=["user"],
        permissions=DEFAULT_USER_PERMISSIONS,
        is_authenticated=True,
    )


def _workflow(db_session):
    service = WorkflowService(db_session)
    workflow = service.create_workflow(
        WorkflowCreate(name="Phase 1 WF", nodes=[{"id": "n1"}], edges=[]),
        creator_id="owner",
    )
    revision = service.get_revision(workflow.id, workflow.active_revision_id)
    revision.baseline_id = "bl-1"
    revision.baseline_digest = "c" * 64
    revision.requirements_baseline = {"baseline_id": "bl-1", "baseline_digest": "c" * 64}
    db_session.commit()
    return service, workflow


def test_phase1_missing_definition_revision_is_rejected(db_session):
    service, workflow = _workflow(db_session)
    request = ExecutionClaimRequest(
        idempotency_key="phase1-missing",
        revision_id=workflow.active_revision_id,
        input_payload={"a": 1},
    )

    with pytest.raises(HTTPException) as exc:
        service.claim_execution(
            workflow.id,
            request,
            case_id="case-1",
            definition_digest="a" * 64,
        )
    assert exc.value.status_code == 422


def test_phase1_empty_and_invalid_registered_identity_is_rejected(db_session):
    service, workflow = _workflow(db_session)
    digest = "a" * 64

    for definition_revision_id in ("", "   "):
        request = ExecutionClaimRequest(
            idempotency_key=f"phase1-empty-{definition_revision_id!r}",
            revision_id=workflow.active_revision_id,
            input_payload={"a": 1},
        )
        with pytest.raises(HTTPException) as exc:
            service.claim_execution(
                workflow.id,
                request,
                case_id="case-1",
                definition_digest=digest,
                definition_revision_id=definition_revision_id,
            )
        assert exc.value.status_code == 422

    request = ExecutionClaimRequest(
        idempotency_key="phase1-invalid-digest",
        revision_id=workflow.active_revision_id,
        input_payload={"a": 1},
    )
    with pytest.raises(HTTPException) as exc:
        service.claim_execution(
            workflow.id,
            request,
            case_id="case-1",
            definition_digest="g" * 64,
            definition_revision_id="definition-1",
        )
    assert exc.value.status_code == 422

    request = ExecutionClaimRequest(
        idempotency_key="phase1-invalid-case",
        revision_id=workflow.active_revision_id,
        input_payload={"a": 1},
    )
    with pytest.raises(HTTPException) as exc:
        service.claim_execution(
            workflow.id,
            request,
            case_id="",
            definition_digest=digest,
            definition_revision_id="definition-1",
        )
    assert exc.value.status_code == 422


def test_phase1_contradictory_registered_identity_is_rejected(db_session):
    service, workflow = _workflow(db_session)
    digest = "a" * 64

    # definition_revision_id is not valid for an ordinary claim.
    ordinary = ExecutionClaimRequest(
        idempotency_key="phase1-ordinary-contradiction",
        revision_id=workflow.active_revision_id,
        input_payload={"a": 1},
    )
    with pytest.raises(HTTPException) as exc:
        service.claim_execution(
            workflow.id,
            ordinary,
            definition_revision_id="definition-1",
        )
    assert exc.value.status_code == 422

    # Ordinary claims cannot carry registered-case-only identity.
    with pytest.raises(HTTPException) as exc:
        service.claim_execution(
            workflow.id,
            ordinary,
            claim_id="claim-1",
        )
    assert exc.value.status_code == 422

    # case_id and definition_digest must be paired.
    with pytest.raises(HTTPException) as exc:
        service.claim_execution(
            workflow.id,
            ExecutionClaimRequest(
                idempotency_key="phase1-partial",
                revision_id=workflow.active_revision_id,
                input_payload={"a": 1},
            ),
            case_id="case-1",
        )
    assert exc.value.status_code == 422

    # Contradictory baseline identity is rejected.
    with pytest.raises(HTTPException) as exc:
        service.claim_execution(
            workflow.id,
            ExecutionClaimRequest(
                idempotency_key="phase1-baseline",
                revision_id=workflow.active_revision_id,
                input_payload={"a": 1},
            ),
            case_id="case-1",
            definition_digest=digest,
            definition_revision_id="definition-1",
            baseline_id="bl-2",
        )
    assert exc.value.status_code == 422


def test_phase1_ordinary_execution_backward_compatibility(db_session):
    service, workflow = _workflow(db_session)
    request = ExecutionClaimRequest(
        idempotency_key="phase1-ordinary",
        revision_id=workflow.active_revision_id,
        input_payload={"a": 1},
    )

    claimed = service.claim_execution(workflow.id, request)
    assert claimed.outcome == ExecutionClaimOutcome.NEWLY_CLAIMED
    assert claimed.execution is not None
    assert claimed.execution.definition_revision_id is None


def test_phase1_atomic_registered_claim_and_replay(db_session):
    service, workflow = _workflow(db_session)
    digest = "a" * 64
    request = ExecutionClaimRequest(
        idempotency_key="phase1-registered",
        revision_id=workflow.active_revision_id,
        input_payload={"a": 1},
    )

    first = service.claim_execution(
        workflow.id,
        request,
        case_id="case-1",
        definition_digest=digest,
        definition_revision_id="definition-1",
    )
    assert first.outcome == ExecutionClaimOutcome.NEWLY_CLAIMED
    assert first.execution is not None
    assert first.execution.definition_revision_id == "definition-1"
    from app.models.workflow import WorkflowExecutionModel
    row = db_session.query(WorkflowExecutionModel).filter_by(id=first.execution.id).one()
    assert row.case_id == "case-1"
    assert row.definition_digest == digest

    replay = service.claim_execution(
        workflow.id,
        ExecutionClaimRequest(
            idempotency_key="phase1-registered",
            revision_id=workflow.active_revision_id,
            input_payload={"a": 1},
        ),
        case_id="case-1",
        definition_digest=digest,
        definition_revision_id="definition-1",
    )
    assert replay.outcome in (ExecutionClaimOutcome.IN_PROGRESS, ExecutionClaimOutcome.COMPLETED)
    assert replay.execution is not None
    assert replay.execution.id == first.execution.id


def test_phase1_protected_provenance_and_cross_owner_rejection(db_session):
    owner = make_principal("phase1-owner")
    service = WorkflowService(db_session)
    workflow = service.create_workflow(
        WorkflowCreate(name="Phase 1 Provenance WF", nodes=[{"id": "n1"}], edges=[]),
        creator_id=owner.principal_id,
        principal=owner,
    )
    revision = service.get_revision(workflow.id, workflow.active_revision_id)
    revision.baseline_id = "bl-1"
    revision.baseline_digest = "c" * 64
    revision.requirements_baseline = {"baseline_id": "bl-1", "baseline_digest": "c" * 64}
    db_session.commit()

    digest = "a" * 64
    request = ExecutionClaimRequest(
        idempotency_key="phase1-provenance",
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

    provenance = service.get_registered_case_provenance(claimed.execution.id, owner)
    assert provenance is not None
    assert provenance.case_id == "case-1"
    assert provenance.definition_digest == digest
    assert provenance.definition_revision_id == "definition-1"

    other = make_principal("phase1-other")
    with pytest.raises(HTTPException) as exc:
        service.get_registered_case_provenance(claimed.execution.id, other)
    assert exc.value.status_code == 403

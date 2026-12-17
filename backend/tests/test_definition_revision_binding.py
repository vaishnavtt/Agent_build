import pytest
from fastapi import HTTPException

from app.schemas.workflow import ExecutionClaimOutcome, WorkflowCreate
from app.services.workflow_service import WorkflowService


def test_definition_revision_binding_requires_authoritative_value(db_session):
    service = WorkflowService(db_session)
    workflow = service.create_workflow(
        WorkflowCreate(name="Definition Revision WF", nodes=[{"id": "n1"}], edges=[]),
        creator_id="owner",
    )

    digest = "a" * 64
    from app.schemas.workflow import ExecutionClaimRequest

    base_request = {
        "workflow_id": workflow.id,
        "idempotency_key": "defrev-1",
        "revision_id": workflow.active_revision_id,
        "input_payload": {"a": 1},
        "initial_status": "running",
    }

    with pytest.raises(HTTPException) as missing:
        service.claim_execution(
            workflow.id,
            ExecutionClaimRequest(**base_request),
            case_id="case-1",
            definition_digest=digest,
        )
    assert missing.value.status_code == 422

    with pytest.raises(HTTPException) as invalid:
        service.claim_execution(
            workflow.id,
            ExecutionClaimRequest(**base_request),
            case_id="case-1",
            definition_digest=digest,
            definition_revision_id=" bad",
        )
    assert invalid.value.status_code == 422

    ordinary = service.claim_execution(
        workflow.id,
        ExecutionClaimRequest(**{**base_request, "idempotency_key": "ordinary-1"}),
    )
    assert ordinary.outcome == ExecutionClaimOutcome.NEWLY_CLAIMED
    assert ordinary.execution.definition_revision_id is None


def test_definition_revision_binding_stores_authoritative_value(db_session):
    from app.schemas.workflow import ExecutionClaimRequest

    service = WorkflowService(db_session)
    workflow = service.create_workflow(
        WorkflowCreate(name="Definition Revision Store WF", nodes=[{"id": "n1"}], edges=[]),
        creator_id="owner",
    )
    digest = "a" * 64
    request = ExecutionClaimRequest(
        idempotency_key="defrev-store",
        revision_id=workflow.active_revision_id,
        input_payload={"a": 1},
        initial_status="running",
    )

    authoritative = "definition-case-1"
    claimed = service.claim_execution(
        workflow.id,
        request,
        case_id="case-1",
        definition_digest=digest,
        definition_revision_id=authoritative,
    )
    assert claimed.outcome == ExecutionClaimOutcome.NEWLY_CLAIMED
    assert claimed.execution.definition_revision_id == authoritative

    replay = service.claim_execution(
        workflow.id,
        ExecutionClaimRequest(
            idempotency_key="defrev-store",
            revision_id=workflow.active_revision_id,
            input_payload={"a": 1},
            initial_status="running",
        ),
        case_id="case-1",
        definition_digest=digest,
        definition_revision_id=authoritative,
    )
    assert replay.outcome in (ExecutionClaimOutcome.IN_PROGRESS, ExecutionClaimOutcome.COMPLETED)
    assert replay.execution.id == claimed.execution.id
    assert replay.execution.definition_revision_id == authoritative


def test_definition_revision_binding_rejects_conflicting_value(db_session):
    from app.schemas.workflow import ExecutionClaimRequest

    service = WorkflowService(db_session)
    workflow = service.create_workflow(
        WorkflowCreate(name="Definition Revision Conflict WF", nodes=[{"id": "n1"}], edges=[]),
        creator_id="owner",
    )
    digest = "a" * 64
    first = service.claim_execution(
        workflow.id,
        ExecutionClaimRequest(
            idempotency_key="defrev-conflict",
            revision_id=workflow.active_revision_id,
            input_payload={"a": 1},
            initial_status="running",
        ),
        case_id="case-1",
        definition_digest=digest,
        definition_revision_id="definition-case-1",
    )
    assert first.outcome == ExecutionClaimOutcome.NEWLY_CLAIMED

    conflicting = service.claim_execution(
        workflow.id,
        ExecutionClaimRequest(
            idempotency_key="defrev-conflict",
            revision_id=workflow.active_revision_id,
            input_payload={"a": 1},
            initial_status="running",
        ),
        case_id="case-1",
        definition_digest=digest,
        definition_revision_id="definition-case-2",
    )
    assert conflicting.outcome == ExecutionClaimOutcome.CONFLICT
    assert conflicting.conflict_reason is not None
    assert "definition revision" in conflicting.conflict_reason


def test_registered_case_provenance_matches_authoritative_definition_revision(db_session):
    from app.core.security import create_service_principal
    from app.schemas.workflow import ExecutionClaimRequest

    service = WorkflowService(db_session)
    workflow = service.create_workflow(
        WorkflowCreate(name="Provenance WF", nodes=[{"id": "n1"}], edges=[]),
        creator_id="owner",
    )
    revision = service.get_revision(workflow.id, workflow.active_revision_id)
    revision.requirements_baseline = {"baseline_id": "bl-1", "baseline_digest": "c" * 64}
    revision.baseline_id = "bl-1"
    revision.baseline_digest = "c" * 64
    db_session.commit()

    digest = "a" * 64
    authoritative = "definition-prov-1"
    claimed = service.claim_execution(
        workflow.id,
        ExecutionClaimRequest(
            idempotency_key="prov-1",
            revision_id=workflow.active_revision_id,
            input_payload={"a": 1},
            initial_status="running",
        ),
        case_id="case-1",
        definition_digest=digest,
        definition_revision_id=authoritative,
    )
    assert claimed.outcome in (
        ExecutionClaimOutcome.NEWLY_CLAIMED,
        ExecutionClaimOutcome.IN_PROGRESS,
    )

    principal = create_service_principal("prov-test")
    prov = service.get_registered_case_provenance(claimed.execution.id, principal)
    assert prov is not None
    assert prov.definition_revision_id == authoritative
    assert prov.case_id == "case-1"
    assert prov.definition_digest == digest

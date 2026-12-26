import pytest
from fastapi import HTTPException

from app.schemas.workflow import ExecutionClaimRequest, WorkflowCreate
from app.services.workflow_service import WorkflowService


def _workflow(db_session):
    service = WorkflowService(db_session)
    workflow = service.create_workflow(
        WorkflowCreate(name="Baseline Contradiction WF", nodes=[{"id": "n1"}], edges=[]),
        creator_id="owner",
    )
    revision = service.get_revision(workflow.id, workflow.active_revision_id)
    revision.baseline_id = "bl-1"
    revision.baseline_digest = "c" * 64
    revision.requirements_baseline = {"baseline_id": "bl-1", "baseline_digest": "c" * 64}
    db_session.commit()
    return service, workflow


def _registered_request(workflow, key):
    return ExecutionClaimRequest(
        idempotency_key=key,
        revision_id=workflow.active_revision_id,
        input_payload={"a": 1},
    )


def test_matching_baseline_id_and_digest_succeeds(db_session):
    service, workflow = _workflow(db_session)
    request = _registered_request(workflow, "match")
    response = service.claim_execution(
        workflow.id,
        request,
        case_id="case-1",
        definition_digest="a" * 64,
        definition_revision_id="rev-1",
        baseline_id="bl-1",
        baseline_digest="c" * 64,
    )
    assert response.outcome in ("NEWLY_CLAIMED", "IN_PROGRESS", "COMPLETED")


def test_contradictory_baseline_id_rejected(db_session):
    service, workflow = _workflow(db_session)
    request = _registered_request(workflow, "bad-id")
    with pytest.raises(HTTPException) as exc:
        service.claim_execution(
            workflow.id,
            request,
            case_id="case-1",
            definition_digest="a" * 64,
            definition_revision_id="rev-1",
            baseline_id="bl-2",
            baseline_digest="c" * 64,
        )
    assert exc.value.status_code == 422
    assert "baseline_id contradicts" in exc.value.detail


def test_contradictory_baseline_digest_rejected(db_session):
    service, workflow = _workflow(db_session)
    request = _registered_request(workflow, "bad-digest")
    with pytest.raises(HTTPException) as exc:
        service.claim_execution(
            workflow.id,
            request,
            case_id="case-1",
            definition_digest="a" * 64,
            definition_revision_id="rev-1",
            baseline_id="bl-1",
            baseline_digest="d" * 64,
        )
    assert exc.value.status_code == 422
    assert "baseline_digest contradicts" in exc.value.detail


def test_both_baseline_values_contradictory_rejected(db_session):
    service, workflow = _workflow(db_session)
    request = _registered_request(workflow, "bad-both")
    with pytest.raises(HTTPException) as exc:
        service.claim_execution(
            workflow.id,
            request,
            case_id="case-1",
            definition_digest="a" * 64,
            definition_revision_id="rev-1",
            baseline_id="bl-2",
            baseline_digest="d" * 64,
        )
    assert exc.value.status_code == 422


def test_conflicting_baseline_during_idempotent_replay(db_session):
    service, workflow = _workflow(db_session)
    first_request = _registered_request(workflow, "replay")
    service.claim_execution(
        workflow.id,
        first_request,
        case_id="case-1",
        definition_digest="a" * 64,
        definition_revision_id="rev-1",
        baseline_id="bl-1",
        baseline_digest="c" * 64,
    )

    replay_request = _registered_request(workflow, "replay")
    with pytest.raises(HTTPException) as exc:
        service.claim_execution(
            workflow.id,
            replay_request,
            case_id="case-1",
            definition_digest="a" * 64,
            definition_revision_id="rev-1",
            baseline_id="bl-2",
            baseline_digest="c" * 64,
        )
    assert exc.value.status_code == 422


def test_no_database_commit_after_rejected_claim(db_session):
    from sqlalchemy import func, select
    from app.models.workflow import WorkflowExecutionModel

    service, workflow = _workflow(db_session)
    before = db_session.query(func.count(WorkflowExecutionModel.id)).scalar()
    request = _registered_request(workflow, "rejected-no-commit")
    with pytest.raises(HTTPException):
        service.claim_execution(
            workflow.id,
            request,
            case_id="case-1",
            definition_digest="a" * 64,
            definition_revision_id="rev-1",
            baseline_id="bl-2",
            baseline_digest="c" * 64,
        )
    after = db_session.query(func.count(WorkflowExecutionModel.id)).scalar()
    assert before == after


def test_ordinary_execution_compatibility(db_session):
    service, workflow = _workflow(db_session)
    request = ExecutionClaimRequest(
        idempotency_key="ordinary",
        revision_id=workflow.active_revision_id,
        input_payload={"a": 1},
    )
    response = service.claim_execution(workflow.id, request)
    assert response.outcome in ("NEWLY_CLAIMED", "IN_PROGRESS", "COMPLETED")

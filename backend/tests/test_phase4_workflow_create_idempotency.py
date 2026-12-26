"""Focused tests for durable workflow Create idempotency."""

import pytest

from app.models.workflow import WorkflowModel
from app.schemas.workflow import WorkflowCreate
from app.services.workflow_service import WorkflowService
from tests.conftest import make_test_principal

BASE = "/api/v1/workflows"


def _payload(name="Phase 4 WF"):
    return {
        "name": name,
        "nodes": [{"id": "n1", "type": "Input"}],
        "edges": [],
    }


def test_create_idempotency_first_and_replay(client):
    headers = {"Idempotency-Key": "create-key-1"}
    first = client.post(BASE, json=_payload(), headers=headers)
    assert first.status_code == 201
    first_id = first.json()["id"]

    replay = client.post(BASE, json=_payload(), headers=headers)
    assert replay.status_code in (200, 201)
    assert replay.json()["id"] == first_id


def test_create_idempotency_conflict_on_different_payload(client):
    headers = {"Idempotency-Key": "create-key-2"}
    first = client.post(BASE, json=_payload("WF A"), headers=headers)
    assert first.status_code == 201

    second = client.post(BASE, json=_payload("WF B"), headers=headers)
    assert second.status_code == 409


def test_create_without_idempotency_key_backward_compatible(client):
    response = client.post(BASE, json=_payload("No Key WF"))
    assert response.status_code == 201
    assert response.json()["name"] == "No Key WF"


def test_create_idempotency_cross_owner_isolation(db_session):
    owner_a = make_test_principal("owner-a")
    owner_b = make_test_principal("owner-b")
    service = WorkflowService(db_session)

    wf_a = service.create_workflow(
        WorkflowCreate(name="Owner A WF", nodes=[{"id": "n1"}], edges=[]),
        creator_id=owner_a.principal_id,
        principal=owner_a,
        idempotency_key="shared-key",
    )
    wf_b = service.create_workflow(
        WorkflowCreate(name="Owner B WF", nodes=[{"id": "n1"}], edges=[]),
        creator_id=owner_b.principal_id,
        principal=owner_b,
        idempotency_key="shared-key",
    )
    db_session.commit()
    assert wf_a.id != wf_b.id


def test_create_idempotency_persists_key(db_session):
    principal = make_test_principal("persist-owner")
    service = WorkflowService(db_session)
    workflow = service.create_workflow(
        WorkflowCreate(name="Persisted WF", nodes=[{"id": "n1"}], edges=[]),
        creator_id=principal.principal_id,
        principal=principal,
        idempotency_key="persist-key",
    )
    db_session.commit()

    row = db_session.query(WorkflowModel).filter_by(id=workflow.id).one()
    assert row.create_idempotency_key == "persist-key"
    assert row.create_request_digest is not None


from concurrent.futures import ThreadPoolExecutor
from app.core.security import get_current_principal
from app.database.session import get_db
from app.database.session import SessionLocal as AppSessionLocal
from tests.conftest import TestingSessionLocal


def _offline_plan():
    from app.services.requirement_analysis_service import RequirementAnalysisService

    return RequirementAnalysisService().analyze_requirements(
        "Translate the supplied Malayalam product reviews into English summaries and flag toxic reviews.",
        {"output_language": "English"},
        offline=True,
    )


def _plan_pieces(plan):
    data = plan.model_dump(mode="json")
    return dict(
        original_text=data.get("original_text") or data.get("project_objective") or "",
        project_objective=data.get("project_objective") or "",
        clarification_answers=data.get("clarification_answers") or {},
        requirements=data.get("requirements") or {},
        acceptance_criteria=data.get("acceptance_criteria") or [],
        edge_cases=data.get("edge_cases") or [],
        test_scenarios=data.get("test_scenarios") or [],
        plan_snapshot=data,
    )


@pytest.fixture
def registered_baseline_for_replay(db_session):
    from app.services.requirement_baseline_service import RequirementBaselineService

    owner = make_test_principal("test-user-1")
    plan = _offline_plan()
    pieces = _plan_pieces(plan)
    record = RequirementBaselineService(db_session).register_baseline(
        original_text=pieces["original_text"],
        project_objective=pieces["project_objective"],
        clarification_answers=pieces["clarification_answers"],
        requirements=pieces["requirements"],
        acceptance_criteria=pieces["acceptance_criteria"],
        edge_cases=pieces["edge_cases"],
        test_scenarios=pieces["test_scenarios"],
        plan_snapshot=pieces["plan_snapshot"],
        principal=owner,
    )
    db_session.commit()
    return record.baseline_id, record.baseline_digest


def test_create_idempotency_concurrent_duplicate(client):
    import app.main as app_main
    from fastapi.testclient import TestClient

    principal = make_test_principal("concurrent-owner")
    app_main.app.dependency_overrides[get_current_principal] = lambda: principal

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app_main.app.dependency_overrides[get_db] = override_get_db

    payload = _payload("Concurrent WF")
    headers = {"Idempotency-Key": "concurrent-key"}

    with TestClient(app_main.app) as tc:
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [
                executor.submit(tc.post, BASE, json=payload, headers=headers)
                for _ in range(2)
            ]
            responses = [future.result() for future in futures]

    app_main.app.dependency_overrides.clear()

    assert all(response.status_code in (200, 201) for response in responses)
    ids = {response.json()["id"] for response in responses}
    assert len(ids) == 1

    from app.models.workflow import WorkflowModel

    db = TestingSessionLocal()
    try:
        count = db.query(WorkflowModel).filter_by(owner_id=principal.principal_id).count()
    finally:
        db.close()
    assert count == 1


def test_create_idempotency_baseline_bound_replay(client, db_session, registered_baseline_for_replay):
    baseline_id, baseline_digest = registered_baseline_for_replay
    payload = {
        "name": "Baseline Replay WF",
        "nodes": [{"id": "n1", "type": "Input"}],
        "edges": [],
        "requirements_baseline": {
            "baseline_id": baseline_id,
            "baseline_digest": baseline_digest,
        },
    }
    headers = {"Idempotency-Key": "baseline-replay-key"}

    first = client.post(BASE, json=payload, headers=headers)
    assert first.status_code == 201
    first_id = first.json()["id"]
    assert first.json()["requirements_baseline"] == {
        "baseline_id": baseline_id,
        "baseline_digest": baseline_digest,
    }

    second = client.post(BASE, json=payload, headers=headers)
    assert second.status_code in (200, 201)
    assert second.json()["id"] == first_id
    assert second.json()["requirements_baseline"] == {
        "baseline_id": baseline_id,
        "baseline_digest": baseline_digest,
    }

    from app.models.workflow import WorkflowModel, WorkflowRevisionModel
    from app.models.requirement_baseline import WorkflowBaselineBindingModel

    workflow_count = db_session.query(WorkflowModel).filter_by(owner_id=make_test_principal("test-user-1").principal_id).count()
    assert workflow_count == 1

    workflow = db_session.query(WorkflowModel).filter_by(id=first_id).one()
    revision = db_session.query(WorkflowRevisionModel).filter_by(id=workflow.active_revision_id).one()
    assert revision.baseline_id == baseline_id
    assert revision.baseline_digest == baseline_digest

    binding_count = (
        db_session.query(WorkflowBaselineBindingModel)
        .filter_by(workflow_id=first_id, revision_id=revision.id)
        .count()
    )
    assert binding_count == 1


def test_create_idempotency_persistence_across_session(client, db_session):
    headers = {"Idempotency-Key": "persist-replay-key"}
    first = client.post(BASE, json=_payload("Persisted Replay WF"), headers=headers)
    assert first.status_code == 201
    first_id = first.json()["id"]

    # Reinitialize against the same persistent database with a new session.
    new_session = TestingSessionLocal()
    try:
        from app.services.workflow_service import WorkflowService
        from app.schemas.workflow import WorkflowCreate

        service = WorkflowService(new_session)
        principal = make_test_principal("test-user-1")
        replayed = service.create_workflow(
            WorkflowCreate(name="Persisted Replay WF", nodes=[{"id": "n1", "type": "Input"}], edges=[]),
            creator_id=principal.principal_id,
            principal=principal,
            idempotency_key="persist-replay-key",
        )
        assert replayed.id == first_id
    finally:
        new_session.close()

"""Database-backed acceptance tests for durable workflow Create."""

from app.models.workflow import WorkflowModel, WorkflowRevisionModel
from app.schemas.workflow import WorkflowCreate
from app.services.workflow_service import WorkflowService
from tests.conftest import make_test_principal, TestingSessionLocal

BASE = "/api/v1/workflows"


def _payload(name="Durable Create WF"):
    return {"name": name, "nodes": [{"id": "n1", "type": "Input"}], "edges": []}


def test_durable_create_concurrent_identical_creates_one_workflow_and_revision(client):
    import app.main as app_main
    from fastapi.testclient import TestClient
    from concurrent.futures import ThreadPoolExecutor
    from app.core.security import get_current_principal
    from app.database.session import get_db

    principal = make_test_principal("durable-concurrent-owner")

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app_main.app.dependency_overrides[get_current_principal] = lambda: principal
    app_main.app.dependency_overrides[get_db] = override_get_db

    payload = _payload("Concurrent Durable")
    headers = {"Idempotency-Key": "durable-concurrent-key"}

    with TestClient(app_main.app) as tc:
        with ThreadPoolExecutor(max_workers=4) as executor:
            futures = [executor.submit(tc.post, BASE, json=payload, headers=headers) for _ in range(4)]
            responses = [f.result() for f in futures]

    app_main.app.dependency_overrides.clear()

    assert all(r.status_code in (200, 201) for r in responses)
    ids = {r.json()["id"] for r in responses}
    assert len(ids) == 1
    workflow_id = ids.pop()

    db = TestingSessionLocal()
    try:
        workflows = db.query(WorkflowModel).filter_by(owner_id=principal.principal_id).all()
        assert len(workflows) == 1
        revisions = db.query(WorkflowRevisionModel).filter_by(workflow_id=workflow_id).all()
        assert len(revisions) == 1
        assert revisions[0].revision_number == 1
    finally:
        db.close()


def test_durable_create_lost_response_retry_returns_original_id(client):
    headers = {"Idempotency-Key": "lost-response-key"}
    first = client.post(BASE, json=_payload("Lost Response WF"), headers=headers)
    assert first.status_code == 201
    first_id = first.json()["id"]

    retry = client.post(BASE, json=_payload("Lost Response WF"), headers=headers)
    assert retry.status_code in (200, 201)
    assert retry.json()["id"] == first_id


def test_durable_create_retry_after_session_reinit_returns_original(client, db_session):
    headers = {"Idempotency-Key": "restart-replay-key"}
    first = client.post(BASE, json=_payload("Restart Replay WF"), headers=headers)
    assert first.status_code == 201
    first_id = first.json()["id"]

    new_session = TestingSessionLocal()
    try:
        service = WorkflowService(new_session)
        principal = make_test_principal("test-user-1")
        replayed = service.create_workflow(
            WorkflowCreate(name="Restart Replay WF", nodes=[{"id": "n1", "type": "Input"}], edges=[]),
            creator_id=principal.principal_id,
            principal=principal,
            idempotency_key="restart-replay-key",
        )
        assert replayed.id == first_id
    finally:
        new_session.close()


def test_durable_create_same_key_different_payload_returns_409(client):
    headers = {"Idempotency-Key": "conflict-key"}
    first = client.post(BASE, json=_payload("WF A"), headers=headers)
    assert first.status_code == 201

    second = client.post(BASE, json=_payload("WF B"), headers=headers)
    assert second.status_code == 409


def test_durable_create_same_key_different_owners_no_cross_exposure(db_session):
    owner_a = make_test_principal("durable-owner-a")
    owner_b = make_test_principal("durable-owner-b")
    service = WorkflowService(db_session)

    wf_a = service.create_workflow(
        WorkflowCreate(name="Owner A Durable", nodes=[{"id": "n1"}], edges=[]),
        creator_id=owner_a.principal_id,
        principal=owner_a,
        idempotency_key="shared-durable-key",
    )
    wf_b = service.create_workflow(
        WorkflowCreate(name="Owner B Durable", nodes=[{"id": "n1"}], edges=[]),
        creator_id=owner_b.principal_id,
        principal=owner_b,
        idempotency_key="shared-durable-key",
    )
    db_session.commit()

    assert wf_a.id != wf_b.id

    a_workflows = db_session.query(WorkflowModel).filter_by(owner_id=owner_a.principal_id).all()
    b_workflows = db_session.query(WorkflowModel).filter_by(owner_id=owner_b.principal_id).all()
    assert len(a_workflows) == 1 and a_workflows[0].id == wf_a.id
    assert len(b_workflows) == 1 and b_workflows[0].id == wf_b.id


def test_durable_create_original_revision_retrievable_after_edits(client, db_session):
    headers = {"Idempotency-Key": "edit-revision-key"}
    created = client.post(BASE, json=_payload("Editable WF"), headers=headers)
    assert created.status_code == 201
    workflow_id = created.json()["id"]
    original_revision_id = created.json().get("activeRevisionId") or created.json().get("active_revision_id")

    update_payload = {"name": "Editable WF Updated", "nodes": [{"id": "n1", "type": "Input"}], "edges": []}
    updated = client.put(f"{BASE}/{workflow_id}", json=update_payload)
    assert updated.status_code == 200

    revisions = db_session.query(WorkflowRevisionModel).filter_by(workflow_id=workflow_id).all()
    assert len(revisions) >= 2
    original = db_session.query(WorkflowRevisionModel).filter_by(id=original_revision_id).one()
    assert original is not None
    assert original.revision_number == 1


def test_durable_create_baseline_and_digest_unchanged_on_replay(client, db_session):
    from app.services.requirement_baseline_service import RequirementBaselineService
    from app.services.requirement_analysis_service import RequirementAnalysisService

    owner = make_test_principal()
    plan = RequirementAnalysisService().analyze_requirements(
        "Translate the supplied Malayalam product reviews into English summaries and flag toxic reviews.",
        {"output_language": "English"},
        offline=True,
    )
    pieces = plan.model_dump(mode="json")
    baseline = RequirementBaselineService(db_session).register_baseline(
        original_text=pieces.get("original_text") or pieces.get("project_objective") or "",
        project_objective=pieces.get("project_objective") or "",
        clarification_answers=pieces.get("clarification_answers") or {},
        requirements=pieces.get("requirements") or {},
        acceptance_criteria=pieces.get("acceptance_criteria") or [],
        edge_cases=pieces.get("edge_cases") or [],
        test_scenarios=pieces.get("test_scenarios") or [],
        plan_snapshot=pieces,
        principal=owner,
    )
    db_session.commit()

    payload = {
        "name": "Baseline Durable WF",
        "nodes": [{"id": "n1", "type": "Input"}],
        "edges": [],
        "requirements_baseline": {
            "baseline_id": baseline.baseline_id,
            "baseline_digest": baseline.baseline_digest,
        },
    }
    headers = {"Idempotency-Key": "baseline-durable-key"}

    first = client.post(BASE, json=payload, headers=headers)
    assert first.status_code == 201
    first_id = first.json()["id"]

    second = client.post(BASE, json=payload, headers=headers)
    assert second.status_code in (200, 201)
    assert second.json()["id"] == first_id
    assert second.json().get("requirements_baseline") == {
        "baseline_id": baseline.baseline_id,
        "baseline_digest": baseline.baseline_digest,
    }

    row = db_session.query(WorkflowModel).filter_by(id=first_id).one()
    assert row.create_idempotency_key == "baseline-durable-key"
    assert row.create_request_digest is not None

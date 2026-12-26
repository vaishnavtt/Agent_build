"""Focused acceptance tests for baseline-bound workflow Create via FastAPI."""

import pytest

from app.core.security import get_current_principal
from app.main import app as fastapi_app
from app.models.requirement_baseline import WorkflowBaselineBindingModel
from app.models.workflow import WorkflowModel, WorkflowRevisionModel
from app.services.requirement_analysis_service import RequirementAnalysisService
from app.services.requirement_baseline_service import RequirementBaselineService
from tests.conftest import make_test_principal

BASE = "/api/v1/workflows"


def _offline_plan():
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
def registered_baseline(db_session):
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


def test_openapi_exposes_requirements_baseline(client):
    schema = client.get("/openapi.json").json()
    schemas = schema["components"]["schemas"]
    create_schema = None
    for name, value in schemas.items():
        if value.get("title") == "WorkflowCreate":
            create_schema = value
            break
    assert create_schema is not None
    assert "requirements_baseline" in (create_schema.get("properties") or {})


def test_create_with_registered_baseline_persists_and_projects(client, db_session, registered_baseline):
    baseline_id, baseline_digest = registered_baseline
    payload = {
        "name": "Baseline Bound WF",
        "nodes": [{"id": "n1", "type": "Input"}],
        "edges": [],
        "requirements_baseline": {
            "baseline_id": baseline_id,
            "baseline_digest": baseline_digest,
        },
    }
    response = client.post(BASE, json=payload)
    assert response.status_code == 201, response.text
    data = response.json()
    workflow_id = data["id"]
    assert data["requirements_baseline"] == {
        "baseline_id": baseline_id,
        "baseline_digest": baseline_digest,
    }

    workflow = db_session.query(WorkflowModel).filter_by(id=workflow_id).one()
    revision = db_session.query(WorkflowRevisionModel).filter_by(id=workflow.active_revision_id).one()
    assert revision.baseline_id == baseline_id
    assert revision.baseline_digest == baseline_digest

    binding = (
        db_session.query(WorkflowBaselineBindingModel)
        .filter_by(workflow_id=workflow_id, revision_id=revision.id)
        .one()
    )
    assert binding.baseline_id == baseline_id
    assert binding.baseline_digest == baseline_digest

    readback = client.get(f"{BASE}/{workflow_id}")
    assert readback.status_code == 200, readback.text
    assert readback.json()["requirements_baseline"] == {
        "baseline_id": baseline_id,
        "baseline_digest": baseline_digest,
    }


def test_cross_owner_create_rejected(client, registered_baseline):
    baseline_id, baseline_digest = registered_baseline
    intruder = make_test_principal("intruder-user")
    fastapi_app.dependency_overrides[get_current_principal] = lambda: intruder
    try:
        payload = {
            "name": "Foreign Baseline WF",
            "nodes": [{"id": "n1", "type": "Input"}],
            "edges": [],
            "requirements_baseline": {
                "baseline_id": baseline_id,
                "baseline_digest": baseline_digest,
            },
        }
        response = client.post(BASE, json=payload)
        assert response.status_code == 403, response.text
    finally:
        fastapi_app.dependency_overrides[get_current_principal] = lambda: make_test_principal("test-user-1")


def test_cross_owner_read_rejected(client, db_session, registered_baseline):
    baseline_id, baseline_digest = registered_baseline
    owner = make_test_principal("test-user-1")
    fastapi_app.dependency_overrides[get_current_principal] = lambda: owner
    payload = {
        "name": "Owner WF",
        "nodes": [{"id": "n1", "type": "Input"}],
        "edges": [],
        "requirements_baseline": {
            "baseline_id": baseline_id,
            "baseline_digest": baseline_digest,
        },
    }
    created = client.post(BASE, json=payload)
    assert created.status_code == 201, created.text
    workflow_id = created.json()["id"]

    intruder = make_test_principal("intruder-user")
    fastapi_app.dependency_overrides[get_current_principal] = lambda: intruder
    try:
        response = client.get(f"{BASE}/{workflow_id}")
        assert response.status_code == 403, response.text
    finally:
        fastapi_app.dependency_overrides[get_current_principal] = lambda: make_test_principal("test-user-1")


def test_invalid_baseline_reference_rejected(client):
    # Malformed baseline_id pattern -> Pydantic 422.
    payload = {
        "name": "Bad Ref WF",
        "nodes": [{"id": "n1", "type": "Input"}],
        "edges": [],
        "requirements_baseline": {
            "baseline_id": "not-a-baseline",
            "baseline_digest": "0" * 64,
        },
    }
    response = client.post(BASE, json=payload)
    assert response.status_code == 422, response.text

    # Digest mismatch for a well-formed but unregistered pair is advisory (allowed).
    # Digest mismatch for a registered baseline is covered at service level.


def test_digest_mismatch_rejected(client, db_session, registered_baseline):
    baseline_id, _ = registered_baseline
    payload = {
        "name": "Bad Digest WF",
        "nodes": [{"id": "n1", "type": "Input"}],
        "edges": [],
        "requirements_baseline": {
            "baseline_id": baseline_id,
            "baseline_digest": "0" * 64,
        },
    }
    response = client.post(BASE, json=payload)
    assert response.status_code == 409, response.text

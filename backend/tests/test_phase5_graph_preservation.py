"""Focused tests for complete workflow graph preservation."""

import copy

from app.models.workflow import WorkflowModel, WorkflowRevisionModel
from app.services.workflow_service import canonical_graph_digest

BASE = "/api/v1/workflows"


def _graph_payload(name="Graph Preservation WF", collect_metrics=False):
    return {
        "name": name,
        "description": "Graph preservation description",
        "version": "1.2.3",
        "tags": ["phase5", "graph"],
        "nodes": [
            {"id": "n1", "type": "Input", "data": {"value": 42}},
            {"id": "n2", "type": "Output", "data": {"label": "done"}},
        ],
        "edges": [{"id": "e1", "source": "n1", "target": "n2", "animated": True}],
        "configuration": {
            "timeoutSeconds": 120,
            "maxRetries": 3,
            "autoRepairEnabled": False,
            "executionMode": "dag",
            "collectMetrics": collect_metrics,
        },
    }


def test_create_preserves_complete_graph(client, db_session):
    payload = _graph_payload(collect_metrics=False)
    response = client.post(BASE, json=payload)
    assert response.status_code == 201, response.text
    data = response.json()

    assert data["name"] == payload["name"]
    assert data["description"] == payload["description"]
    assert data["version"] == payload["version"]
    assert data["tags"] == payload["tags"]
    assert data["nodes"] == payload["nodes"]
    assert data["edges"] == payload["edges"]
    assert data["configuration"] == payload["configuration"]
    assert data["configuration"]["collectMetrics"] is False

    workflow_id = data["id"]
    readback = client.get(f"{BASE}/{workflow_id}")
    assert readback.status_code == 200, readback.text
    read_data = readback.json()
    for field in ("name", "description", "version", "tags", "nodes", "edges", "configuration"):
        assert read_data[field] == payload[field], field

    workflow = db_session.query(WorkflowModel).filter_by(id=workflow_id).one()
    assert workflow.nodes == payload["nodes"]
    assert workflow.edges == payload["edges"]
    assert workflow.configuration == payload["configuration"]
    assert workflow.tags == payload["tags"]


def test_create_revision_preserves_graph_and_digest(client, db_session):
    payload = _graph_payload(collect_metrics=True)
    response = client.post(BASE, json=payload)
    assert response.status_code == 201, response.text
    data = response.json()
    workflow_id = data["id"]

    workflow = db_session.query(WorkflowModel).filter_by(id=workflow_id).one()
    revision = db_session.query(WorkflowRevisionModel).filter_by(id=workflow.active_revision_id).one()

    assert revision.snapshot["nodes"] == payload["nodes"]
    assert revision.snapshot["edges"] == payload["edges"]
    assert revision.snapshot["configuration"] == payload["configuration"]
    assert revision.graph_digest == canonical_graph_digest(revision.snapshot)


def test_save_preserves_complete_graph(client, db_session):
    created = client.post(BASE, json=_graph_payload(collect_metrics=True))
    assert created.status_code == 201, created.text
    workflow_id = created.json()["id"]

    updated_payload = _graph_payload(name="Saved Graph WF", collect_metrics=False)
    updated = client.put(f"{BASE}/{workflow_id}", json=updated_payload)
    assert updated.status_code == 200, updated.text
    updated_data = updated.json()

    for field in ("name", "description", "version", "tags", "nodes", "edges", "configuration"):
        assert updated_data[field] == updated_payload[field], field
    assert updated_data["configuration"]["collectMetrics"] is False

    readback = client.get(f"{BASE}/{workflow_id}")
    assert readback.status_code == 200, readback.text
    for field in ("name", "description", "version", "tags", "nodes", "edges", "configuration"):
        assert readback.json()[field] == updated_payload[field], field


def test_graph_preservation_across_session_reinitialization(client, db_session):
    payload = _graph_payload(collect_metrics=False)
    created = client.post(BASE, json=payload)
    assert created.status_code == 201, created.text
    workflow_id = created.json()["id"]

    new_session = db_session.__class__() if False else None
    from tests.conftest import TestingSessionLocal

    session = TestingSessionLocal()
    try:
        workflow = session.query(WorkflowModel).filter_by(id=workflow_id).one()
        assert workflow.nodes == payload["nodes"]
        assert workflow.edges == payload["edges"]
        assert workflow.configuration == payload["configuration"]
        assert workflow.configuration["collectMetrics"] is False
    finally:
        session.close()


def test_collect_metrics_false_survives_create_and_save(client):
    created = client.post(BASE, json={"name": "Collect Metrics Phase 5", "configuration": {"collectMetrics": False}})
    assert created.status_code == 201, created.text
    workflow_id = created.json()["id"]
    assert created.json()["configuration"]["collectMetrics"] is False

    saved = client.put(
        f"{BASE}/{workflow_id}",
        json={"configuration": {"timeoutSeconds": 300, "maxRetries": 2, "autoRepairEnabled": True, "executionMode": "langgraph", "collectMetrics": False}},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["configuration"]["collectMetrics"] is False

    readback = client.get(f"{BASE}/{workflow_id}")
    assert readback.status_code == 200, readback.text
    assert readback.json()["configuration"]["collectMetrics"] is False


def test_graph_digest_matches_canonical_snapshot(client, db_session):
    payload = _graph_payload(collect_metrics=False)
    created = client.post(BASE, json=payload)
    assert created.status_code == 201, created.text
    workflow_id = created.json()["id"]

    workflow = db_session.query(WorkflowModel).filter_by(id=workflow_id).one()
    revision = db_session.query(WorkflowRevisionModel).filter_by(id=workflow.active_revision_id).one()

    recomputed = canonical_graph_digest(revision.snapshot)
    assert revision.graph_digest == recomputed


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


def test_baseline_identity_preserved_on_create_and_update(client, db_session):
    from app.services.requirement_baseline_service import RequirementBaselineService

    owner = __import__("tests.conftest", fromlist=["make_test_principal"]).make_test_principal("test-user-1")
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
    baseline_id = record.baseline_id
    baseline_digest = record.baseline_digest

    payload = {
        "name": "Baseline Graph WF",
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
    assert created.json()["requirements_baseline"] == {
        "baseline_id": baseline_id,
        "baseline_digest": baseline_digest,
    }

    readback = client.get(f"{BASE}/{workflow_id}")
    assert readback.status_code == 200, readback.text
    assert readback.json()["requirements_baseline"] == {
        "baseline_id": baseline_id,
        "baseline_digest": baseline_digest,
    }

    from app.models.workflow import WorkflowModel, WorkflowRevisionModel

    workflow = db_session.query(WorkflowModel).filter_by(id=workflow_id).one()
    revision = db_session.query(WorkflowRevisionModel).filter_by(id=workflow.active_revision_id).one()
    assert revision.baseline_id == baseline_id
    assert revision.baseline_digest == baseline_digest

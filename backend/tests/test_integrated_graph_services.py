from fastapi.testclient import TestClient

from app.core.security import get_current_principal
from app.main import create_app
from tests.conftest import make_test_principal
from app.schemas.canonical_workflow import WorkflowConfigurationSchema
from app.services.workflow import (
    compare_workflows,
    create_conditional_branching_workflow,
    workflow_generator,
)


def test_canonical_graph_round_trip_preserves_metadata_configuration_and_ports():
    workflow = create_conditional_branching_workflow()
    workflow.version = "2.1.0"
    workflow.tags = ["branching"]
    workflow.configuration = WorkflowConfigurationSchema(collectMetrics=False)

    restored = workflow_generator.from_react_flow(workflow_generator.to_react_flow(workflow))

    assert restored.model_dump() == workflow.model_dump()


def test_comparison_reports_layout_change_without_mutating_original():
    workflow = create_conditional_branching_workflow()
    original = workflow.model_dump()
    canvas = workflow_generator.to_react_flow(workflow)
    canvas["nodes"][0]["position"]["x"] += 40

    edited = workflow_generator.from_react_flow(canvas)
    changes = compare_workflows(workflow, edited)

    assert workflow.model_dump() == original
    assert not changes.added_nodes
    assert not changes.removed_nodes
    assert not changes.added_edges
    assert not changes.removed_edges
    assert changes.modified_nodes[0].node_id == workflow.nodes[0].id
    assert set(changes.modified_nodes[0].field_changes) == {"position"}


def test_baseline_legacy_graph_round_trips_without_mounting_batch_routes():
    legacy_app = create_app(assembly_routes=False)
    principal = make_test_principal()
    legacy_app.dependency_overrides[get_current_principal] = lambda: principal
    with TestClient(legacy_app) as client:
        routes = client.get("/openapi.json").json()["paths"]
        assert "/api/v1/workflows/generate" not in routes
        assert "/api/v1/workflows/{workflow_id}/validate-full" not in routes
        assert not any("/repair/" in route for route in routes)

        node = {"id": "legacy-node", "type": "customWorkflow", "data": {"label": "Legacy"}}
        response = client.post("/api/v1/workflows", json={"name": "Legacy receipt", "nodes": [node]})
        assert response.status_code == 201
        workflow_id = response.json()["id"]
        assert client.get(f"/api/v1/workflows/{workflow_id}").json()["nodes"] == [node]
        assert client.delete(f"/api/v1/workflows/{workflow_id}").status_code in (200, 204)

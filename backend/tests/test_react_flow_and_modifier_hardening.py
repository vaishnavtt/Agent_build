"""Focused tests for React Flow round-trip metadata preservation and modifier/history hardening."""

from copy import deepcopy
from fastapi.testclient import TestClient
import pytest

from app.main import app
from app.schemas.workflow import WorkflowConfigurationSchema
from app.services.workflow import (
    WorkflowHistory,
    compare_workflows,
    create_conditional_branching_workflow,
    create_simple_execution_workflow,
    workflow_generator,
    workflow_modifier,
)
from app.services.workflow.versioning import workflow_history

client = TestClient(app)


def test_react_flow_round_trip_preserves_metadata_handles_and_config():
    """Verify to_react_flow -> from_react_flow (service & API) preserves full metadata and config."""
    wf = create_conditional_branching_workflow()
    wf.version = "2.1.0"
    wf.description = "Preserved conditional branching pipeline"
    wf.tags = ["branching", "audit"]
    wf.configuration = WorkflowConfigurationSchema(
        timeoutSeconds=180,
        maxRetries=4,
        autoRepairEnabled=False,
        executionMode="dag",
        collectMetrics=False,
    )

    rf_payload = workflow_generator.to_react_flow(wf)
    assert rf_payload["description"] == wf.description
    assert rf_payload["version"] == "2.1.0"
    assert rf_payload["tags"] == ["branching", "audit"]
    assert rf_payload["configuration"]["collectMetrics"] is False
    assert rf_payload["configuration"]["autoRepairEnabled"] is False
    assert all(edge.get("animated") is True for edge in rf_payload["edges"])

    reconstructed = workflow_generator.from_react_flow(rf_payload)
    assert reconstructed.name == wf.name
    assert reconstructed.description == wf.description
    assert reconstructed.version == "2.1.0"
    assert reconstructed.tags == ["branching", "audit"]
    assert reconstructed.configuration == wf.configuration
    assert [n.id for n in reconstructed.nodes] == [n.id for n in wf.nodes]
    assert [n.inputHandles for n in reconstructed.nodes] == [n.inputHandles for n in wf.nodes]
    assert [n.outputHandles for n in reconstructed.nodes] == [n.outputHandles for n in wf.nodes]
    assert [(e.id, e.sourceHandle, e.targetHandle, e.condition) for e in reconstructed.edges] == [
        (e.id, e.sourceHandle, e.targetHandle, e.condition) for e in wf.edges
    ]

    resp_export = client.post("/api/v1/workflows/to-react-flow", json=wf.model_dump())
    assert resp_export.status_code == 200
    exported_json = resp_export.json()
    assert all(edge.get("animated") is True for edge in exported_json["edges"])

    resp_import = client.post("/api/v1/workflows/from-react-flow", json=exported_json)
    assert resp_import.status_code == 200
    imported_json = resp_import.json()
    assert imported_json["description"] == wf.description
    assert imported_json["version"] == "2.1.0"
    assert imported_json["tags"] == ["branching", "audit"]
    assert imported_json["configuration"]["collectMetrics"] is False
    assert imported_json["configuration"]["executionMode"] == "dag"


def test_react_flow_layout_only_edit_preserves_topology_and_config():
    """Verify layout-only node coordinate edits keep IDs, handles, configs, and edges identical."""
    wf = create_simple_execution_workflow()
    rf_payload = workflow_generator.to_react_flow(wf)
    rf_payload["nodes"][0]["position"] = {"x": 220.0, "y": 310.0}

    reconstructed = workflow_generator.from_react_flow(rf_payload)
    diff = compare_workflows(wf, reconstructed)
    assert not diff.added_nodes
    assert not diff.removed_nodes
    assert not diff.added_edges
    assert not diff.removed_edges
    assert [n.id for n in reconstructed.nodes] == [n.id for n in wf.nodes]
    assert [n.config for n in reconstructed.nodes] == [n.config for n in wf.nodes]
    assert diff.modified_nodes[0].field_changes == {
        "position": {
            "before": {"x": 100.0, "y": 150.0},
            "after": {"x": 220.0, "y": 310.0},
        }
    }


def test_from_react_flow_rejects_invalid_component_or_config():
    """Verify invalid React Flow payloads are rejected with 422 at the API boundary."""
    wf = create_conditional_branching_workflow()
    rf_payload = workflow_generator.to_react_flow(wf)
    llm_node = next(n for n in rf_payload["nodes"] if n["data"]["componentType"] == "LLM")
    llm_node["data"]["config"]["temperature"] = 5.0

    resp = client.post("/api/v1/workflows/from-react-flow", json=rf_payload)
    assert resp.status_code == 422
    assert "Failed to convert React Flow payload" in resp.json()["detail"]


def test_modifier_rejects_duplicate_ids_and_invalid_bump():
    """Verify WorkflowModifier rejects duplicate node/edge IDs and invalid bump_version values."""
    wf_dup_node = deepcopy(create_simple_execution_workflow())
    wf_dup_node.nodes.append(wf_dup_node.nodes[0].model_copy(deep=True))
    with pytest.raises(ValueError, match="Duplicate node ID"):
        workflow_modifier.validate_modification(wf_dup_node)

    wf_dup_edge = deepcopy(create_simple_execution_workflow())
    wf_dup_edge.edges.append(wf_dup_edge.edges[0].model_copy(deep=True))
    with pytest.raises(ValueError, match="Duplicate edge ID"):
        workflow_modifier.validate_modification(wf_dup_edge)

    wf = create_simple_execution_workflow()
    with pytest.raises(ValueError, match="Invalid bump_version"):
        workflow_modifier.apply_patch(wf, {"bump_version": "invalid"})

    patched, _ = workflow_modifier.apply_patch(
        wf,
        {"update_configs": [{"node_id": wf.nodes[0].id, "config": {"required": False}}], "bump_version": None},
    )
    assert patched.version == "1.0.1"


def test_workflow_history_instances_do_not_clobber_global_singleton():
    """Verify creating a local WorkflowHistory() instance leaves global workflow_history intact."""
    workflow_history._history.clear()
    wf = create_simple_execution_workflow()
    workflow_history.save_version(wf)

    local_history = WorkflowHistory()
    assert local_history is not workflow_history
    assert local_history.list_versions() == []
    assert workflow_history.list_versions() == [wf.version]
    workflow_history._history.clear()


def test_from_react_flow_minimal_legacy_payload_and_null_fields():
    """Verify legacy minimal ReactFlowPayload, null tags, and null node config are handled safely."""
    minimal_payload = {
        "name": "Legacy Minimal Flow",
        "nodes": [
            {
                "id": "n1",
                "type": "custom",
                "position": {"x": 50, "y": 100},
                "data": {"label": "Start", "componentType": "Input", "config": None, "outputHandles": ["output"]},
            },
            {
                "id": "n2",
                "type": "custom",
                "position": {"x": 300, "y": 100},
                "data": {"label": "End", "componentType": "Output", "inputHandles": ["input"]},
            },
        ],
        "edges": [
            {"id": "e1", "source": "n1", "target": "n2", "sourceHandle": "output", "targetHandle": "input"}
        ],
    }

    resp_minimal = client.post("/api/v1/workflows/from-react-flow", json=minimal_payload)
    assert resp_minimal.status_code == 200
    data_min = resp_minimal.json()
    assert data_min["name"] == "Legacy Minimal Flow"
    assert data_min["version"] == "1.0.0"
    assert data_min["tags"] == []
    assert data_min["nodes"][0]["config"] == {}

    null_tags_payload = {**minimal_payload, "tags": None}
    resp_null_tags = client.post("/api/v1/workflows/from-react-flow", json=null_tags_payload)
    assert resp_null_tags.status_code == 200
    assert resp_null_tags.json()["tags"] == []

    reconstructed = workflow_generator.from_react_flow(null_tags_payload)
    assert reconstructed.tags == []
    assert reconstructed.nodes[0].config == {}

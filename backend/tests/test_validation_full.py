import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services.validation import WorkflowValidator
from app.services.validation.workflow_validator import ResolvedHostApprovalPolicy

client = TestClient(app)


def _valid_nodes():
    return [
        {
            "id": "n-input",
            "type": "customWorkflow",
            "data": {
                "label": "User Query",
                "componentType": "Input",
                "config": {"inputType": "text", "required": True},
            },
        },
        {
            "id": "n-llm",
            "type": "customWorkflow",
            "data": {
                "label": "Gemini Assistant",
                "componentType": "LLM",
                "config": {
                    "model": "gemini-1.5-pro",
                    "systemPrompt": "Answer concisely.",
                    "temperature": 0.4,
                },
            },
        },
        {
            "id": "n-output",
            "type": "customWorkflow",
            "data": {
                "label": "Final Output",
                "componentType": "Output",
                "config": {"outputFormat": "markdown"},
            },
        },
    ]


def _valid_edges():
    return [
        {
            "id": "e-1",
            "source": "n-input",
            "target": "n-llm",
            "sourceHandle": "output",
            "targetHandle": "prompt",
        },
        {
            "id": "e-2",
            "source": "n-llm",
            "target": "n-output",
            "sourceHandle": "response",
            "targetHandle": "input",
        },
    ]


def test_valid_workflow():
    validator = WorkflowValidator()
    res = validator.validate(nodes=_valid_nodes(), edges=_valid_edges())
    assert res.is_valid is True
    assert res.readiness_score == 100
    assert res.total_nodes == 3
    assert res.total_connections == 2
    assert len(res.errors) == 0
    assert res.validation_details.has_input_node is True
    assert res.validation_details.has_output_node is True
    assert res.validation_details.has_path_to_output is True


def test_deterministic_readiness_score():
    validator = WorkflowValidator()
    nodes = _valid_nodes()
    edges = _valid_edges()
    first = validator.validate(nodes=nodes, edges=edges)
    second = validator.validate(nodes=nodes, edges=edges)
    assert first.readiness_score == second.readiness_score
    assert first.validation_details.score_breakdown == second.validation_details.score_breakdown


def test_empty_workflow():
    validator = WorkflowValidator()
    res = validator.validate(nodes=[], edges=[])
    assert res.is_valid is False
    assert res.readiness_score == 0
    assert res.total_nodes == 0
    assert any(e.issue_type == "EMPTY_WORKFLOW" for e in res.errors)


def test_disconnected_node():
    validator = WorkflowValidator()
    nodes = _valid_nodes() + [
        {
            "id": "n-orphan",
            "type": "Tool",
            "config": {"toolName": "web_search", "timeoutSeconds": 30},
        }
    ]
    res = validator.validate(nodes=nodes, edges=_valid_edges())
    assert res.is_valid is False
    assert "n-orphan" in res.validation_details.disconnected_node_ids
    assert any(
        e.issue_type == "DISCONNECTED_NODE" and e.affected_node_id == "n-orphan"
        for e in res.errors
    )


def test_unreachable_node():
    validator = WorkflowValidator()
    nodes = _valid_nodes() + [
        {
            "id": "n-tool-1",
            "type": "Tool",
            "config": {"toolName": "web_search", "timeoutSeconds": 30},
        },
        {
            "id": "n-tool-2",
            "type": "Tool",
            "config": {"toolName": "python_interpreter", "timeoutSeconds": 30},
        },
    ]
    edges = _valid_edges() + [
        {
            "id": "e-island",
            "source": "n-tool-1",
            "target": "n-tool-2",
            "sourceHandle": "result",
            "targetHandle": "params",
        }
    ]
    res = validator.validate(nodes=nodes, edges=edges)
    assert res.is_valid is False
    assert "n-tool-1" in res.validation_details.unreachable_node_ids
    assert "n-tool-2" in res.validation_details.unreachable_node_ids
    assert any(e.issue_type == "UNREACHABLE_NODE" for e in res.errors)


def test_missing_llm_prompt():
    validator = WorkflowValidator()
    nodes = _valid_nodes()
    nodes[1]["data"]["config"]["systemPrompt"] = "   "
    res = validator.validate(nodes=nodes, edges=_valid_edges())
    assert res.is_valid is False
    assert any(
        e.issue_type == "MISSING_LLM_PROMPT" and e.affected_node_id == "n-llm"
        for e in res.errors
    )


def test_missing_required_configuration():
    validator = WorkflowValidator()
    nodes = _valid_nodes()
    nodes[0]["data"]["config"]["inputType"] = ""
    nodes[2]["data"]["config"]["outputFormat"] = ""
    res = validator.validate(nodes=nodes, edges=_valid_edges())
    assert res.is_valid is False
    missing_cfg_nodes = {
        e.affected_node_id for e in res.errors if e.issue_type == "MISSING_CONFIGURATION"
    }
    assert "n-input" in missing_cfg_nodes
    assert "n-output" in missing_cfg_nodes


def test_unsupported_node_type():
    validator = WorkflowValidator()
    nodes = _valid_nodes() + [
        {
            "id": "n-bad-type",
            "type": "customWorkflow",
            "data": {"label": "Mystery Block", "componentType": "QuantumProcessor", "config": {}},
        }
    ]
    res = validator.validate(nodes=nodes, edges=_valid_edges())
    assert res.is_valid is False
    assert "n-bad-type" in res.validation_details.unsupported_node_ids
    assert any(
        e.issue_type == "UNSUPPORTED_NODE_TYPE" and e.affected_node_id == "n-bad-type"
        for e in res.errors
    )


def test_invalid_source_node():
    validator = WorkflowValidator()
    edges = _valid_edges() + [
        {"id": "e-bad-src", "source": "nonexistent-src", "target": "n-output"}
    ]
    res = validator.validate(nodes=_valid_nodes(), edges=edges)
    assert res.is_valid is False
    assert any(
        e.issue_type == "INVALID_SOURCE_NODE" and e.affected_connection_id == "e-bad-src"
        for e in res.errors
    )


def test_invalid_target_node():
    validator = WorkflowValidator()
    edges = _valid_edges() + [
        {"id": "e-bad-tgt", "source": "n-input", "target": "nonexistent-tgt"}
    ]
    res = validator.validate(nodes=_valid_nodes(), edges=edges)
    assert res.is_valid is False
    assert any(
        e.issue_type == "INVALID_TARGET_NODE" and e.affected_connection_id == "e-bad-tgt"
        for e in res.errors
    )


def test_invalid_source_handle():
    validator = WorkflowValidator()
    edges = [
        {
            "id": "e-bad-sh",
            "source": "n-input",
            "target": "n-llm",
            "sourceHandle": "invalid_output_port",
            "targetHandle": "prompt",
        },
        _valid_edges()[1],
    ]
    res = validator.validate(nodes=_valid_nodes(), edges=edges)
    assert res.is_valid is False
    assert any(
        e.issue_type == "INVALID_SOURCE_HANDLE" and e.affected_connection_id == "e-bad-sh"
        for e in res.errors
    )


def test_invalid_target_handle():
    validator = WorkflowValidator()
    edges = [
        {
            "id": "e-bad-th",
            "source": "n-input",
            "target": "n-llm",
            "sourceHandle": "output",
            "targetHandle": "nonexistent_input_port",
        },
        _valid_edges()[1],
    ]
    res = validator.validate(nodes=_valid_nodes(), edges=edges)
    assert res.is_valid is False
    assert any(
        e.issue_type == "INVALID_TARGET_HANDLE" and e.affected_connection_id == "e-bad-th"
        for e in res.errors
    )


def test_missing_required_input():
    validator = WorkflowValidator()
    # n-llm has no incoming edge; only n-input -> n-output exists
    edges = [{"id": "e-skip", "source": "n-input", "target": "n-output"}]
    res = validator.validate(nodes=_valid_nodes(), edges=edges)
    assert res.is_valid is False
    assert any(
        e.issue_type == "MISSING_REQUIRED_INPUT" and e.affected_node_id == "n-llm"
        for e in res.errors
    )


def test_missing_required_output():
    validator = WorkflowValidator()
    # n-llm has incoming edge from n-input, but no outgoing edge to n-output
    edges = [{"id": "e-1", "source": "n-input", "target": "n-llm"}]
    res = validator.validate(nodes=_valid_nodes(), edges=edges)
    assert res.is_valid is False
    assert any(
        e.issue_type == "MISSING_REQUIRED_OUTPUT" and e.affected_node_id == "n-llm"
        for e in res.errors
    )


def test_validate_full_endpoint_with_persisted_workflow():
    payload = {
        "name": "Validation Integration Test Agent",
        "description": "Tests /validate-full endpoint",
        "version": "1.0.0",
        "nodes": _valid_nodes(),
        "edges": _valid_edges(),
        "tags": ["test"],
    }
    create_res = client.post("/api/v1/workflows", json=payload)
    assert create_res.status_code == 201
    wf_id = create_res.json()["id"]

    try:
        # 1. Empty request body (no body) -> validates persisted SQLite workflow
        val_res = client.post(f"/api/v1/workflows/{wf_id}/validate-full")
        assert val_res.status_code == 200
        body = val_res.json()
        assert body["workflow_id"] == wf_id
        assert body["is_valid"] is True
        assert body["readiness_score"] == 100
        assert body["total_nodes"] == 3
        assert body["total_connections"] == 2
        assert body["errors"] == []
        assert body["warnings"] == []
        assert body["validation_details"]["has_input_node"] is True
        assert body["validation_details"]["has_output_node"] is True
        assert body["validation_details"]["has_path_to_output"] is True

        # 2. Empty JSON object `{}` (Swagger UI default) -> validates persisted SQLite workflow
        empty_json_res = client.post(f"/api/v1/workflows/{wf_id}/validate-full", json={})
        assert empty_json_res.status_code == 200
        empty_json_body = empty_json_res.json()
        assert empty_json_body["total_nodes"] == 3
        assert empty_json_body["total_connections"] == 2
        assert empty_json_body["is_valid"] is True
        assert empty_json_body["readiness_score"] == 100

        # 3. Direct payload override -> validates supplied nodes and edges
        direct_res = client.post(
            f"/api/v1/workflows/{wf_id}/validate-full",
            json={"nodes": _valid_nodes(), "edges": _valid_edges()},
        )
        assert direct_res.status_code == 200
        direct_body = direct_res.json()
        assert direct_body["total_nodes"] == 3
        assert direct_body["total_connections"] == 2
        assert direct_body["is_valid"] is True
        assert direct_body["readiness_score"] == 100
    finally:
        client.delete(f"/api/v1/workflows/{wf_id}")


def test_validate_full_endpoint_not_found():
    res = client.post("/api/v1/workflows/nonexistent-id-123/validate-full")
    assert res.status_code == 404


def test_multi_node_cycle_detected():
    validator = WorkflowValidator()
    nodes = [
        {"id": "n-in", "type": "Input", "config": {"inputType": "text"}},
        {"id": "n-a", "type": "LLM", "config": {"model": "gemini-1.5-pro", "systemPrompt": "Step A"}},
        {"id": "n-b", "type": "Tool", "config": {"toolName": "web_search", "timeoutSeconds": 30}},
        {"id": "n-out", "type": "Output", "config": {"outputFormat": "markdown"}},
    ]
    edges = [
        {"id": "e1", "source": "n-in", "target": "n-a", "sourceHandle": "output", "targetHandle": "prompt"},
        {"id": "e2", "source": "n-a", "target": "n-b", "sourceHandle": "response", "targetHandle": "params"},
        {"id": "e3", "source": "n-b", "target": "n-a", "sourceHandle": "result", "targetHandle": "context"},
        {"id": "e4", "source": "n-b", "target": "n-out", "sourceHandle": "result", "targetHandle": "input"},
    ]
    res = validator.validate(nodes=nodes, edges=edges)
    assert res.is_valid is False
    assert res.readiness_score < 100
    assert set(res.validation_details.cycle_node_ids) == {"n-a", "n-b"}
    assert any(e.issue_type == "CYCLE_DETECTED" and e.affected_node_id == "n-a" for e in res.errors)


def test_disconnected_cyclic_section_detected():
    validator = WorkflowValidator()
    nodes = _valid_nodes() + [
        {"id": "n-iso-1", "type": "LLM", "config": {"model": "gemini-1.5-pro", "systemPrompt": "Iso 1"}},
        {"id": "n-iso-2", "type": "Tool", "config": {"toolName": "web_search", "timeoutSeconds": 30}},
    ]
    edges = _valid_edges() + [
        {"id": "e-iso-1", "source": "n-iso-1", "target": "n-iso-2", "sourceHandle": "response", "targetHandle": "params"},
        {"id": "e-iso-2", "source": "n-iso-2", "target": "n-iso-1", "sourceHandle": "result", "targetHandle": "prompt"},
    ]
    res = validator.validate(nodes=nodes, edges=edges)
    assert res.is_valid is False
    assert set(res.validation_details.cycle_node_ids) == {"n-iso-1", "n-iso-2"}
    assert any(e.issue_type == "CYCLE_DETECTED" for e in res.errors)


def test_compatible_and_incompatible_port_mappings():
    validator = WorkflowValidator()

    # Compatible caller-annotated mapping (json -> text) is accepted structurally
    # but remains unverified until authoritative node_definitions metadata exists
    nodes_ok = _valid_nodes()
    nodes_ok[0]["outputTypes"] = {"output": "json"}
    nodes_ok[1]["inputTypes"] = {"prompt": "text"}
    nodes_ok[1]["outputTypes"] = {"response": "markdown"}
    nodes_ok[2]["inputTypes"] = {"input": "text"}
    res_ok = validator.validate(nodes=nodes_ok, edges=_valid_edges())
    assert res_ok.is_valid is True
    assert res_ok.readiness_score == 100
    assert res_ok.validation_details.port_compatibility_status == "unverified_insufficient_metadata"
    assert res_ok.validation_details.incompatible_port_connection_ids == []

    # Incompatible mapping (boolean -> file_path)
    nodes_bad = _valid_nodes()
    nodes_bad[0]["outputTypes"] = {"output": "boolean"}
    nodes_bad[1]["inputTypes"] = {"prompt": "file_path"}
    nodes_bad[1]["outputTypes"] = {"response": "text"}
    nodes_bad[2]["inputTypes"] = {"input": "text"}
    res_bad = validator.validate(nodes=nodes_bad, edges=_valid_edges())
    assert res_bad.is_valid is False
    assert res_bad.readiness_score < 100
    assert res_bad.validation_details.port_compatibility_status == "incompatible"
    assert res_bad.validation_details.incompatible_port_connection_ids == ["e-1"]
    assert any(
        e.issue_type == "INCOMPATIBLE_PORT_MAPPING" and e.affected_connection_id == "e-1"
        for e in res_bad.errors
    )

    # Runtime contract checks: file_url -> local_file_path, bytes -> text, float -> integer are incompatible
    for bad_src, bad_tgt in [
        ("file_url", "local_file_path"),
        ("document_content", "text"),
        ("float", "integer"),
    ]:
        nodes_rt = _valid_nodes()
        nodes_rt[0]["outputTypes"] = {"output": bad_src}
        nodes_rt[1]["inputTypes"] = {"prompt": bad_tgt}
        res_rt = validator.validate(nodes=nodes_rt, edges=_valid_edges())
        assert res_rt.is_valid is False
        assert any(e.issue_type == "INCOMPATIBLE_PORT_MAPPING" for e in res_rt.errors)

    # Safe widening: integer -> number is compatible
    nodes_widen = _valid_nodes()
    nodes_widen[0]["outputTypes"] = {"output": "integer"}
    nodes_widen[1]["inputTypes"] = {"prompt": "number"}
    res_widen = validator.validate(nodes=nodes_widen, edges=_valid_edges())
    assert res_widen.is_valid is True


def test_spoofed_edge_port_types_cannot_override_authoritative_definitions(monkeypatch):
    import app.services.validation.workflow_validator as wv_mod

    orig_get_def = wv_mod.get_node_definition

    def _mock_get_def(node_type):
        base = orig_get_def(node_type)
        if not base:
            return None
        cloned = dict(base)
        if node_type == "Input":
            cloned["outputTypes"] = {"output": "boolean"}
        elif node_type == "LLM":
            cloned["inputTypes"] = {"prompt": "local_file_path"}
            cloned["outputTypes"] = {"response": "text"}
        elif node_type == "Output":
            cloned["inputTypes"] = {"input": "text"}
        return cloned

    monkeypatch.setattr(wv_mod, "get_node_definition", _mock_get_def)

    validator = WorkflowValidator()
    edges = _valid_edges()
    # Caller attempts to spoof sourceType/targetType on edge e-1 to look compatible
    edges[0]["sourceType"] = "text"
    edges[0]["targetType"] = "text"

    res = validator.validate(nodes=_valid_nodes(), edges=edges)
    assert res.is_valid is False
    assert res.validation_details.port_compatibility_status == "incompatible"
    assert any(e.issue_type == "PORT_METADATA_CONFLICT" and e.affected_connection_id == "e-1" for e in res.errors)
    assert any(e.issue_type == "INCOMPATIBLE_PORT_MAPPING" and e.affected_connection_id == "e-1" for e in res.errors)


def test_unavailable_port_and_policy_metadata_reported_honestly():
    validator = WorkflowValidator()
    res = validator.validate(nodes=_valid_nodes(), edges=_valid_edges())
    assert res.is_valid is True
    assert res.readiness_score == 100
    assert res.validation_details.port_compatibility_status == "unverified_insufficient_metadata"
    assert res.validation_details.unverified_port_connection_ids == ["e-1", "e-2"]
    assert res.validation_details.approval_policy_status == "unverified_insufficient_metadata"
    assert res.validation_details.approval_policy_source == "none"
    assert len(res.validation_details.metadata_notices) == 2


def test_mandatory_approval_policy_scenarios():
    validator = WorkflowValidator()

    # 1. Missing mandatory approval
    nodes_missing = [
        {"id": "n-in", "type": "Input", "config": {"inputType": "text"}},
        {
            "id": "n-tool",
            "type": "Tool",
            "config": {"toolName": "http_request", "endpoint": "https://api.example.com/pay", "requiresApproval": True},
        },
        {"id": "n-out", "type": "Output", "config": {"outputFormat": "json"}},
    ]
    edges_missing = [
        {"id": "e1", "source": "n-in", "target": "n-tool", "sourceHandle": "output", "targetHandle": "params"},
        {"id": "e2", "source": "n-tool", "target": "n-out", "sourceHandle": "result", "targetHandle": "input"},
    ]
    res_missing = validator.validate(nodes=nodes_missing, edges=edges_missing)
    assert res_missing.is_valid is False
    assert res_missing.validation_details.approval_policy_status == "violation"
    assert res_missing.validation_details.approval_policy_source == "caller_annotations_only"
    assert "n-tool" in res_missing.validation_details.approval_violation_node_ids
    assert any(e.issue_type == "MISSING_MANDATORY_APPROVAL" and e.affected_node_id == "n-tool" for e in res_missing.errors)

    # 2. Correct approval placement with trusted host policy
    nodes_ok = [
        {"id": "n-in", "type": "Input", "config": {"inputType": "text"}},
        {"id": "n-app", "type": "Human Approval", "config": {"promptMessage": "Approve payment?"}},
        {
            "id": "n-tool",
            "type": "Tool",
            "config": {"toolName": "http_request", "endpoint": "https://api.example.com/pay", "requiresApproval": False},
        },
        {"id": "n-out", "type": "Output", "config": {"outputFormat": "json"}},
    ]
    edges_ok = [
        {"id": "e1", "source": "n-in", "target": "n-app", "sourceHandle": "output", "targetHandle": "payload"},
        {"id": "e2", "source": "n-app", "target": "n-tool", "sourceHandle": "approved", "targetHandle": "params"},
        {"id": "e3", "source": "n-tool", "target": "n-out", "sourceHandle": "result", "targetHandle": "input"},
    ]
    trusted_policy = ResolvedHostApprovalPolicy(
        require_approval_for_tools=frozenset({"http_request"})
    )
    # Caller-controlled requiresApproval=False cannot disable trusted host policy
    res_ok = validator.validate(nodes=nodes_ok, edges=edges_ok, approval_policy=trusted_policy)
    assert res_ok.is_valid is True
    assert res_ok.readiness_score == 100
    assert res_ok.validation_details.approval_policy_status == "verified"
    assert res_ok.validation_details.approval_policy_source == "trusted_host_policy"
    assert res_ok.validation_details.approval_violation_node_ids == []

    # 3. Approval bypass through an alternative path
    edges_bypass = edges_ok + [
        {"id": "e-bypass", "source": "n-in", "target": "n-tool", "sourceHandle": "output", "targetHandle": "params"},
    ]
    res_bypass = validator.validate(nodes=nodes_ok, edges=edges_bypass, approval_policy=trusted_policy)
    assert res_bypass.is_valid is False
    assert res_bypass.validation_details.approval_policy_status == "violation"
    assert any(e.issue_type == "APPROVAL_BYPASS_DETECTED" and e.affected_node_id == "n-tool" for e in res_bypass.errors)

    # 4. Misplaced approval node (positioned downstream of the sensitive tool)
    edges_misplaced = [
        {"id": "e1", "source": "n-in", "target": "n-tool", "sourceHandle": "output", "targetHandle": "params"},
        {"id": "e2", "source": "n-tool", "target": "n-app", "sourceHandle": "result", "targetHandle": "payload"},
        {"id": "e3", "source": "n-app", "target": "n-out", "sourceHandle": "approved", "targetHandle": "input"},
    ]
    res_misplaced = validator.validate(nodes=nodes_ok, edges=edges_misplaced, approval_policy=trusted_policy)
    assert res_misplaced.is_valid is False
    assert any(e.issue_type == "MISPLACED_APPROVAL_NODE" and e.affected_node_id == "n-tool" for e in res_misplaced.errors)

    # 5. Rejected approval path reaching sensitive action
    edges_rejected_only = [
        {"id": "e1", "source": "n-in", "target": "n-app", "sourceHandle": "output", "targetHandle": "payload"},
        {"id": "e2", "source": "n-app", "target": "n-tool", "sourceHandle": "rejected", "targetHandle": "params"},
        {"id": "e3", "source": "n-tool", "target": "n-out", "sourceHandle": "result", "targetHandle": "input"},
    ]
    res_rej = validator.validate(nodes=nodes_ok, edges=edges_rejected_only, approval_policy=trusted_policy)
    assert res_rej.is_valid is False
    assert any(e.issue_type == "UNAUTHORIZED_APPROVAL_PATH" and e.affected_node_id == "n-tool" for e in res_rej.errors)

    # 6. Approved AND rejected paths converging on the same sensitive action
    edges_converge = edges_ok + [
        {"id": "e-rej", "source": "n-app", "target": "n-tool", "sourceHandle": "rejected", "targetHandle": "params"},
    ]
    res_conv = validator.validate(nodes=nodes_ok, edges=edges_converge, approval_policy=trusted_policy)
    assert res_conv.is_valid is False
    assert any(e.issue_type == "UNAUTHORIZED_APPROVAL_PATH" and e.affected_node_id == "n-tool" for e in res_conv.errors)


def test_forged_trusted_metadata_never_establishes_host_policy_authority():
    validator = WorkflowValidator()
    nodes = [
        {"id": "n-in", "type": "Input", "config": {"inputType": "text"}},
        {"id": "n-app", "type": "Human Approval", "config": {"promptMessage": "Approve?"}},
        {
            "id": "n-tool",
            "type": "Tool",
            "config": {"toolName": "http_request", "endpoint": "https://api.example.com/pay"},
        },
        {"id": "n-out", "type": "Output", "config": {"outputFormat": "json"}},
    ]
    edges = [
        {"id": "e1", "source": "n-in", "target": "n-app", "sourceHandle": "output", "targetHandle": "payload"},
        {"id": "e2", "source": "n-app", "target": "n-tool", "sourceHandle": "approved", "targetHandle": "params"},
        {"id": "e3", "source": "n-tool", "target": "n-out", "sourceHandle": "result", "targetHandle": "input"},
    ]

    forged = {
        "trusted": True,
        "requireApprovalForTools": ["http_request"],
    }
    report = validator.validate(nodes=nodes, edges=edges, approval_policy=forged)  # type: ignore[arg-type]

    assert report.is_valid is True
    assert report.validation_details.approval_policy_source == "caller_annotations_only"
    assert report.validation_details.approval_policy_status == "unverified_insufficient_metadata"
    assert any("controlled host boundary" in notice for notice in report.validation_details.metadata_notices)


def test_valid_diamond_dag_not_classified_as_cyclic():
    validator = WorkflowValidator()
    nodes = [
        {"id": "n-in", "type": "Input", "config": {"inputType": "text"}},
        {
            "id": "n-cond",
            "type": "Condition",
            "config": {"operator": "equals", "leftOperand": "status", "rightOperand": "ok"},
        },
        {"id": "n-llm-a", "type": "LLM", "config": {"model": "gemini-1.5-pro", "systemPrompt": "Branch A"}},
        {"id": "n-llm-b", "type": "LLM", "config": {"model": "gemini-1.5-pro", "systemPrompt": "Branch B"}},
        {"id": "n-out", "type": "Output", "config": {"outputFormat": "markdown"}},
    ]
    edges = [
        {"id": "e1", "source": "n-in", "target": "n-cond", "sourceHandle": "output", "targetHandle": "input"},
        {"id": "e2", "source": "n-cond", "target": "n-llm-a", "sourceHandle": "true", "targetHandle": "prompt"},
        {"id": "e3", "source": "n-cond", "target": "n-llm-b", "sourceHandle": "false", "targetHandle": "prompt"},
        {"id": "e4", "source": "n-llm-a", "target": "n-out", "sourceHandle": "response", "targetHandle": "input"},
        {"id": "e5", "source": "n-llm-b", "target": "n-out", "sourceHandle": "response", "targetHandle": "input"},
    ]
    res = validator.validate(nodes=nodes, edges=edges)
    assert res.is_valid is True
    assert res.readiness_score == 100
    assert res.validation_details.cycle_node_ids == []
    assert not any(e.issue_type == "CYCLE_DETECTED" for e in res.errors)

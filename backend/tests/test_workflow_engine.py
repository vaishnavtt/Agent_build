"""
AgentForge AI - Member 3 Test Suite: Workflow Generation, Component Management & Validation
Tests all 17 required scenarios:
1. Successful workflow generation
2. Generation of all seven supported node types
3. Unique node ID generation
4. Correct edge generation
5. Invalid node configuration
6. Unsupported node types
7. Missing required inputs / handle validation
8. Invalid connections (nonexistent source/target)
9. Disconnected nodes
10. Duplicate node IDs
11. Workflow JSON structure
12. Workflow version compatibility
13. Workflow version comparison
14. Added and removed nodes in diff
15. Modified node configurations in diff
16. Targeted workflow modifications
17. Preservation of original workflow (immutability)
Plus:
- Valid and invalid execution plans
- API endpoint integration
"""

import copy
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.schemas.workflow import (
    WorkflowBase,
    WorkflowCreate,
    WorkflowNodeSchema,
    WorkflowEdgeSchema,
    NodePosition,
    WorkflowConfigurationSchema,
)
from app.services.workflow import (
    component_library,
    workflow_generator,
    workflow_validator,
    workflow_modifier,
    compare_workflows,
    increment_version,
    restore_version,
    rollback_to_version,
    WorkflowHistory,
    ExecutionPlan,
    ExecutionPlanStep,
    ValidationSeverity,
    ValidationCategory,
    create_simple_execution_workflow,
    create_conditional_branching_workflow,
    create_branch_joins_workflow,
    create_human_approval_workflow,
)

client = TestClient(app)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def sample_valid_plan() -> ExecutionPlan:
    """A realistic execution plan from Member 2 (AI Architect)."""
    return ExecutionPlan(
        name="Financial Analysis Pipeline",
        description="Reads earnings PDF, extracts summary via Gemini, branches on growth, and outputs report.",
        version="1.0.0",
        steps=[
            ExecutionPlanStep(
                title="User Document Upload",
                component_type="Input",
                config={"inputType": "file_url", "required": True},
                next_steps=["Extract PDF Text"],
            ),
            ExecutionPlanStep(
                title="Extract PDF Text",
                component_type="Document Reader",
                config={"chunkSize": 1200, "chunkOverlap": 150},
                next_steps=["Summarize Financials"],
            ),
            ExecutionPlanStep(
                title="Summarize Financials",
                component_type="LLM",
                config={"model": "gemini-1.5-pro", "temperature": 0.3},
                next_steps=["Evaluate Performance"],
            ),
            ExecutionPlanStep(
                title="Evaluate Performance",
                component_type="Condition",
                config={"operator": "contains", "leftOperand": "revenue", "rightOperand": "positive"},
                branch_conditions={
                    "true": "Generate Executive Summary",
                    "false": "Human Financial Audit",
                },
            ),
            ExecutionPlanStep(
                title="Human Financial Audit",
                component_type="Human Approval",
                config={"promptMessage": "Review negative financial performance indicators."},
                next_steps=["Generate Executive Summary"],
            ),
            ExecutionPlanStep(
                title="Generate Executive Summary",
                component_type="Output",
                config={"outputFormat": "markdown"},
            ),
        ],
    )


# ---------------------------------------------------------------------------
# Test 1 & 2: Generation of workflow & all 7 supported node types
# ---------------------------------------------------------------------------

def test_1_successful_workflow_generation(sample_valid_plan):
    """Test 1: Verify successful workflow generation from a valid execution plan."""
    wf = workflow_generator.generate(sample_valid_plan)
    assert wf is not None
    assert wf.name == "Financial Analysis Pipeline"
    assert len(wf.nodes) == 6
    assert len(wf.edges) == 6  # 4 sequential + 2 branch edges
    assert wf.version == "1.0.0"
    assert "generated" in wf.tags


def test_2_generation_of_all_seven_supported_node_types():
    """Test 2: Verify generation of all 7 canonical node types in a single workflow."""
    plan = ExecutionPlan(
        name="All 7 Node Types Test Plan",
        steps=[
            ExecutionPlanStep(title="Input Step", component_type="Input"),
            ExecutionPlanStep(title="Doc Reader Step", component_type="Document Reader"),
            ExecutionPlanStep(title="LLM Reasoning Step", component_type="LLM"),
            ExecutionPlanStep(title="External API Step", component_type="Tool"),
            ExecutionPlanStep(
                title="Decision Step",
                component_type="Condition",
                branch_conditions={"true": "Approval Gate Step", "false": "Output Terminal Step"},
            ),
            ExecutionPlanStep(title="Approval Gate Step", component_type="Human Approval"),
            ExecutionPlanStep(title="Output Terminal Step", component_type="Output"),
        ],
    )

    wf = workflow_generator.generate(plan)
    generated_types = {n.type for n in wf.nodes}
    expected_types = {
        "Input",
        "LLM",
        "Document Reader",
        "Tool",
        "Condition",
        "Human Approval",
        "Output",
    }
    assert generated_types == expected_types
    assert len(wf.nodes) == 7

    # Validate that generated workflow passes validation
    res = workflow_validator.validate(wf)
    assert res.is_valid is True
    assert res.metrics.supported_nodes_count == 7


# ---------------------------------------------------------------------------
# Test 3: Unique node ID generation
# ---------------------------------------------------------------------------

def test_3_unique_node_id_generation():
    """Test 3: Verify that multiple nodes of the same type receive unique deterministic IDs."""
    plan = ExecutionPlan(
        name="Multi LLM Pipeline",
        steps=[
            ExecutionPlanStep(title="Primary LLM", component_type="LLM"),
            ExecutionPlanStep(title="Critic LLM", component_type="LLM"),
            ExecutionPlanStep(title="Final Polish LLM", component_type="LLM"),
        ],
    )
    wf = workflow_generator.generate(plan)
    node_ids = [n.id for n in wf.nodes]
    assert len(node_ids) == len(set(node_ids))
    assert len(node_ids) == 3
    assert node_ids == ["node_llm_1", "node_llm_2", "node_llm_3"]


# ---------------------------------------------------------------------------
# Test 4: Correct edge generation
# ---------------------------------------------------------------------------

def test_4_correct_edge_generation(sample_valid_plan):
    """Test 4: Verify sequential and conditional edge generation connects correct node IDs."""
    wf = workflow_generator.generate(sample_valid_plan)
    node_map = {n.name: n.id for n in wf.nodes}

    # Verify input -> doc reader
    edge1 = next(
        e for e in wf.edges
        if e.source == node_map["User Document Upload"] and e.target == node_map["Extract PDF Text"]
    )
    assert edge1 is not None

    # Verify condition branches
    cond_true_edge = next(
        e for e in wf.edges
        if e.source == node_map["Evaluate Performance"] and e.condition == "true"
    )
    assert cond_true_edge.target == node_map["Generate Executive Summary"]

    cond_false_edge = next(
        e for e in wf.edges
        if e.source == node_map["Evaluate Performance"] and e.condition == "false"
    )
    assert cond_false_edge.target == node_map["Human Financial Audit"]


# ---------------------------------------------------------------------------
# Test 5: Invalid node configuration
# ---------------------------------------------------------------------------

def test_5_invalid_node_configuration():
    """Test 5: Validator detects invalid config values (e.g. temperature > 1.0, overlap > chunkSize)."""
    invalid_wf = WorkflowBase(
        name="Invalid Config Test",
        nodes=[
            WorkflowNodeSchema(
                id="node_llm_bad",
                type="LLM",
                name="Bad LLM",
                position=NodePosition(x=100, y=100),
                config={"temperature": 2.5, "model": "gemini-1.5-pro"},  # invalid: temp > 1.0
            ),
            WorkflowNodeSchema(
                id="node_doc_bad",
                type="Document Reader",
                name="Bad Doc Reader",
                position=NodePosition(x=300, y=100),
                config={"chunkSize": 500, "chunkOverlap": 800},  # invalid: overlap >= chunkSize
            ),
        ],
        edges=[],
    )
    res = workflow_validator.validate(invalid_wf)
    assert res.is_valid is False
    config_errors = [e for e in res.errors if e.category == ValidationCategory.CONFIGURATION]
    assert len(config_errors) >= 2
    assert any("temperature" in e.description for e in config_errors)
    assert any("chunkOverlap" in e.description for e in config_errors)


# ---------------------------------------------------------------------------
# Test 6: Unsupported node types
# ---------------------------------------------------------------------------

def test_6_unsupported_node_types():
    """Test 6: Public rejection boundary rejects unsupported node types with controlled validation error."""
    # 1. Construct a request containing an unsupported node type without failing prematurely during test setup
    raw_invalid_workflow = {
        "name": "Unsupported Node Type Test",
        "nodes": [
            {
                "id": "node_quantum_ai",
                "type": "Quantum AI Engine",  # unsupported type
                "name": "Quantum Node",
                "position": {"x": 100.0, "y": 100.0},
                "config": {},
                "inputHandles": [],
                "outputHandles": [],
            }
        ],
        "edges": [],
    }

    # 2a. Submit through validator public boundary
    res = workflow_validator.validate(raw_invalid_workflow)
    assert res.is_valid is False
    unsupported_errs = [e for e in res.errors if "unsupported" in e.title.lower()]
    assert len(unsupported_errs) == 1
    assert unsupported_errs[0].node_id == "node_quantum_ai"
    assert "Unsupported Component Type" in unsupported_errs[0].title
    assert "Supported types" in unsupported_errs[0].description

    # 2b. Submit through public REST API validation endpoint
    response_validate = client.post("/api/v1/workflows/validate", json={"workflow": raw_invalid_workflow})
    assert response_validate.status_code == 200
    val_data = response_validate.json()
    assert val_data["is_valid"] is False
    assert any("unsupported" in err["title"].lower() for err in val_data["errors"])

    # 2c. Submit through public REST API generation endpoint
    gen_payload = {
        "name": "Unsupported Generation Test",
        "tasks": [
            {
                "task_id": "task_quantum",
                "name": "Quantum Processing",
                "task_type": "Quantum AI Engine",
                "parameters": {},
            }
        ],
    }
    response_gen = client.post("/api/v1/workflows/generate", json=gen_payload)
    # 3 & 4. Verify system rejects with controlled validation error (HTTP 422, not HTTP 500)
    assert response_gen.status_code == 422
    assert response_gen.json()["detail"]["code"] == "INVALID_EXECUTION_PLAN_SCHEMA"
    with pytest.raises(ValueError, match="Unsupported task/component type .*Quantum AI Engine.*Supported types are"):
        workflow_generator.generate(gen_payload)

    # 5. Verify direct WorkflowBase schema instance also validates cleanly without test setup crashes
    invalid_wf_model = WorkflowBase(
        name="Unsupported Node Model",
        nodes=[
            WorkflowNodeSchema(
                id="node_quantum_ai",
                type="Quantum AI Engine",
                name="Quantum Node",
                position=NodePosition(x=100.0, y=100.0),
                config={},
            )
        ],
        edges=[],
    )
    res_model = workflow_validator.validate(invalid_wf_model)
    assert res_model.is_valid is False


# ---------------------------------------------------------------------------
# Test 7: Missing required inputs / handle validation
# ---------------------------------------------------------------------------

def test_7_missing_required_inputs_and_handle_warnings():
    """Test 7: Validator warns if edge points to non-existent handles on a node."""
    wf = WorkflowBase(
        name="Handle Test",
        nodes=[
            WorkflowNodeSchema(
                id="node_in",
                type="Input",
                name="Input",
                position=NodePosition(x=0, y=0),
                outputHandles=["output"],
            ),
            WorkflowNodeSchema(
                id="node_llm",
                type="LLM",
                name="LLM",
                position=NodePosition(x=200, y=0),
                inputHandles=["prompt", "context"],
            ),
        ],
        edges=[
            WorkflowEdgeSchema(
                id="edge_1",
                source="node_in",
                target="node_llm",
                sourceHandle="non_existent_output",
                targetHandle="non_existent_input",
            )
        ],
    )
    res = workflow_validator.validate(wf)
    warnings = [w for w in res.warnings if "Handle" in w.title]
    assert len(warnings) == 2


# ---------------------------------------------------------------------------
# Test 8: Invalid connections (nonexistent source/target)
# ---------------------------------------------------------------------------

def test_8_invalid_connections_nonexistent_nodes():
    """Test 8: Validator errors out on edges referencing phantom nodes."""
    wf = WorkflowBase(
        name="Phantom Edge Test",
        nodes=[
            WorkflowNodeSchema(
                id="node_1",
                type="Input",
                name="Valid Node",
                position=NodePosition(x=0, y=0),
            )
        ],
        edges=[
            WorkflowEdgeSchema(
                id="edge_phantom_1",
                source="node_1",
                target="node_ghost_target",
            ),
            WorkflowEdgeSchema(
                id="edge_phantom_2",
                source="node_ghost_source",
                target="node_1",
            ),
        ],
    )
    res = workflow_validator.validate(wf)
    assert res.is_valid is False
    conn_errors = [e for e in res.errors if e.category == ValidationCategory.CONNECTION]
    assert len(conn_errors) == 2


# ---------------------------------------------------------------------------
# Test 9: Disconnected / orphaned nodes
# ---------------------------------------------------------------------------

def test_9_disconnected_orphaned_nodes():
    """Test 9: Validator flags completely disconnected components in multi-node workflows."""
    wf = WorkflowBase(
        name="Disconnected Node Test",
        nodes=[
            WorkflowNodeSchema(
                id="node_in",
                type="Input",
                name="Input",
                position=NodePosition(x=0, y=0),
            ),
            WorkflowNodeSchema(
                id="node_out",
                type="Output",
                name="Output",
                position=NodePosition(x=400, y=0),
            ),
            WorkflowNodeSchema(
                id="node_orphan",
                type="Tool",
                name="Forgotten Web Search",
                position=NodePosition(x=200, y=200),
            ),
        ],
        edges=[
            WorkflowEdgeSchema(id="edge_in_out", source="node_in", target="node_out")
        ],
    )
    res = workflow_validator.validate(wf)
    assert res.is_valid is False
    orphan_errors = [e for e in res.errors if e.id == "disconnected_node_node_orphan"]
    assert len(orphan_errors) == 1
    assert res.metrics.disconnected_nodes_count == 1


# ---------------------------------------------------------------------------
# Test 10: Duplicate node IDs
# ---------------------------------------------------------------------------

def test_10_duplicate_node_ids():
    """Test 10: Validator strictly flags duplicate node IDs."""
    wf = WorkflowBase(
        name="Duplicate IDs Test",
        nodes=[
            WorkflowNodeSchema(
                id="duplicate_node_id",
                type="Input",
                name="First Node",
                position=NodePosition(x=0, y=0),
            ),
            WorkflowNodeSchema(
                id="duplicate_node_id",
                type="Output",
                name="Second Node With Same ID",
                position=NodePosition(x=200, y=0),
            ),
        ],
        edges=[],
    )
    res = workflow_validator.validate(wf)
    assert res.is_valid is False
    dup_errors = [e for e in res.errors if "Duplicate Node ID" in e.title]
    assert len(dup_errors) == 1
    assert dup_errors[0].node_id == "duplicate_node_id"


# ---------------------------------------------------------------------------
# Test 11: Workflow JSON structure & Schema conformance
# ---------------------------------------------------------------------------

def test_11_workflow_json_structure(sample_valid_plan):
    """Test 11: Validate generated JSON has required keys matching shared/workflow.schema.json."""
    wf = workflow_generator.generate(sample_valid_plan)
    json_data = wf.model_dump()

    assert "name" in json_data
    assert "version" in json_data
    assert "configuration" in json_data
    assert "nodes" in json_data
    assert "edges" in json_data

    # Check node structure
    for node in json_data["nodes"]:
        assert "id" in node
        assert "type" in node
        assert "name" in node
        assert "position" in node
        assert "x" in node["position"]
        assert "y" in node["position"]
        assert "config" in node

    # Check edge structure
    for edge in json_data["edges"]:
        assert "id" in edge
        assert "source" in edge
        assert "target" in edge

    # Canonical schema definition export
    definition = workflow_generator.to_workflow_definition(wf)
    assert definition["schemaVersion"] == "1.0.0"
    assert "metadata" in definition
    assert "id" in definition["metadata"]
    assert definition["metadata"]["name"] == wf.name
    assert "createdAt" in definition["metadata"]
    assert "updatedAt" in definition["metadata"]
    assert len(definition["nodes"]) == len(wf.nodes)
    assert len(definition["edges"]) == len(wf.edges)

    # Validate canonical definition through validator
    canonical_res = workflow_validator.validate(definition)
    assert canonical_res.is_valid is True

    # Reconstruct back via from_workflow_definition
    reconstructed = workflow_generator.from_workflow_definition(definition)
    assert reconstructed.name == wf.name
    assert len(reconstructed.nodes) == len(wf.nodes)
    assert len(reconstructed.edges) == len(wf.edges)


# ---------------------------------------------------------------------------
# Test 12: Workflow version compatibility
# ---------------------------------------------------------------------------

def test_12_workflow_version_compatibility():
    """Test 12: Test semver incrementing and version compatibility checks."""
    assert increment_version("1.0.0", "patch") == "1.0.1"
    assert increment_version("1.0.0", "minor") == "1.1.0"
    assert increment_version("1.0.0", "major") == "2.0.0"

    v1 = WorkflowBase(
        name="V1 Workflow",
        version="1.0.0",
        nodes=[
            WorkflowNodeSchema(id="in_1", type="Input", name="In", position=NodePosition(x=0, y=0)),
            WorkflowNodeSchema(id="out_1", type="Output", name="Out", position=NodePosition(x=200, y=0)),
        ],
        edges=[WorkflowEdgeSchema(id="e1", source="in_1", target="out_1")],
    )

    # V2 removes the Input node - breaking external contract
    v2 = WorkflowBase(
        name="V2 Incompatible",
        version="2.0.0",
        nodes=[
            WorkflowNodeSchema(id="llm_1", type="LLM", name="Solo LLM", position=NodePosition(x=100, y=0)),
        ],
        edges=[],
    )

    diff = compare_workflows(v1, v2)
    assert diff.is_compatible is False


# ---------------------------------------------------------------------------
# Test 13: Workflow version comparison
# ---------------------------------------------------------------------------

def test_13_workflow_version_comparison():
    """Test 13: Compare two versions and verify diff object captures all structural delta."""
    v1 = WorkflowBase(
        name="Search Pipeline",
        version="1.0.0",
        nodes=[
            WorkflowNodeSchema(id="n_in", type="Input", name="Prompt", position=NodePosition(x=0, y=0)),
            WorkflowNodeSchema(id="n_tool", type="Tool", name="Search", position=NodePosition(x=200, y=0)),
        ],
        edges=[WorkflowEdgeSchema(id="e1", source="n_in", target="n_tool")],
    )

    v2 = WorkflowBase(
        name="Search Pipeline Enhanced",
        version="1.1.0",
        nodes=[
            WorkflowNodeSchema(id="n_in", type="Input", name="Prompt", position=NodePosition(x=0, y=0)),
            WorkflowNodeSchema(
                id="n_tool",
                type="Tool",
                name="Search",
                position=NodePosition(x=200, y=0),
                config={"timeoutSeconds": 45},  # Modified config
            ),
            WorkflowNodeSchema(id="n_out", type="Output", name="Output", position=NodePosition(x=400, y=0)),  # Added node
        ],
        edges=[
            WorkflowEdgeSchema(id="e1", source="n_in", target="n_tool"),
            WorkflowEdgeSchema(id="e2", source="n_tool", target="n_out"),  # Added edge
        ],
    )

    diff = compare_workflows(v1, v2)
    assert diff.version_from == "1.0.0"
    assert diff.version_to == "1.1.0"
    assert len(diff.added_nodes) == 1
    assert diff.added_nodes[0].id == "n_out"
    assert len(diff.modified_nodes) == 1
    assert diff.modified_nodes[0].node_id == "n_tool"
    assert len(diff.added_edges) == 1
    assert diff.added_edges[0].id == "e2"
    assert diff.is_compatible is True


# ---------------------------------------------------------------------------
# Test 14: Added and removed nodes tracking
# ---------------------------------------------------------------------------

def test_14_added_and_removed_nodes_tracking():
    """Test 14: Accurately tracks both added and removed nodes."""
    v1 = WorkflowBase(
        name="Old Pipeline",
        version="1.0.0",
        nodes=[
            WorkflowNodeSchema(id="node_a", type="Input", name="A", position=NodePosition(x=0, y=0)),
            WorkflowNodeSchema(id="node_b", type="Tool", name="B", position=NodePosition(x=200, y=0)),
        ],
        edges=[],
    )

    v2 = WorkflowBase(
        name="New Pipeline",
        version="1.1.0",
        nodes=[
            WorkflowNodeSchema(id="node_a", type="Input", name="A", position=NodePosition(x=0, y=0)),
            WorkflowNodeSchema(id="node_c", type="LLM", name="C", position=NodePosition(x=300, y=0)),
        ],
        edges=[],
    )

    diff = compare_workflows(v1, v2)
    assert len(diff.removed_nodes) == 1
    assert diff.removed_nodes[0].id == "node_b"
    assert len(diff.added_nodes) == 1
    assert diff.added_nodes[0].id == "node_c"


# ---------------------------------------------------------------------------
# Test 15: Modified node configurations tracking
# ---------------------------------------------------------------------------

def test_15_modified_node_configurations_tracking():
    """Test 15: Accurately captures before and after values for changed node config parameters."""
    v1 = WorkflowBase(
        name="LLM Tuning",
        version="1.0.0",
        nodes=[
            WorkflowNodeSchema(
                id="llm_1",
                type="LLM",
                name="Reasoning Agent",
                position=NodePosition(x=100, y=100),
                config={"model": "gemini-1.5-pro", "temperature": 0.2},
            )
        ],
        edges=[],
    )

    v2 = WorkflowBase(
        name="LLM Tuning",
        version="1.0.1",
        nodes=[
            WorkflowNodeSchema(
                id="llm_1",
                type="LLM",
                name="Reasoning Agent",
                position=NodePosition(x=100, y=100),
                config={"model": "gemini-1.5-pro", "temperature": 0.8},
            )
        ],
        edges=[],
    )

    diff = compare_workflows(v1, v2)
    assert len(diff.modified_nodes) == 1
    mod = diff.modified_nodes[0]
    assert mod.node_id == "llm_1"
    assert "temperature" in mod.config_changes
    assert mod.config_changes["temperature"]["before"] == 0.2
    assert mod.config_changes["temperature"]["after"] == 0.8


# ---------------------------------------------------------------------------
# Test 16: Targeted workflow modifications
# ---------------------------------------------------------------------------

def test_16_targeted_workflow_modifications(sample_valid_plan):
    """Test 16: Test targeted modifications (config update, add node, remove node with reconnect)."""
    wf = workflow_generator.generate(sample_valid_plan)
    original_node_count = len(wf.nodes)

    # 1. Update LLM prompt and temperature
    updated_wf = workflow_modifier.update_node_config(
        wf,
        node_id="node_llm_1",
        config_updates={"temperature": 0.1, "systemPrompt": "You are an expert equity research analyst."},
    )
    llm_node = next(n for n in updated_wf.nodes if n.id == "node_llm_1")
    assert llm_node.config["temperature"] == 0.1
    assert "equity research" in llm_node.config["systemPrompt"]
    assert updated_wf.version == "1.0.1"

    # 2. Add an intermediate tool node after Extract PDF Text
    tool_node = WorkflowNodeSchema(
        id="node_sec_filing_search",
        type="Tool",
        name="SEC Filing Web Query",
        position=NodePosition(x=300, y=250),
        config={"toolName": "web_search"},
    )
    with_tool_wf = workflow_modifier.add_node(
        updated_wf,
        node=tool_node,
        connect_after_node_id="node_document_reader_1",
        connect_before_node_id="node_llm_1",
    )
    assert len(with_tool_wf.nodes) == original_node_count + 1
    assert with_tool_wf.version == "1.1.0"

    # 3. Remove Human Audit node and reconnect
    without_audit_wf = workflow_modifier.remove_node(
        with_tool_wf,
        node_id="node_human_approval_1",
        reconnect=True,
    )
    assert not any(n.id == "node_human_approval_1" for n in without_audit_wf.nodes)
    assert without_audit_wf.version == "1.2.0"


# ---------------------------------------------------------------------------
# Test 17: Preservation of the original workflow (immutability)
# ---------------------------------------------------------------------------

def test_17_preservation_of_original_workflow(sample_valid_plan):
    """Test 17: Verify original workflow remains strictly unmodified when new versions are generated."""
    wf_original = workflow_generator.generate(sample_valid_plan)
    original_dump = copy.deepcopy(wf_original.model_dump())

    # Perform extensive modifications
    wf_v2 = workflow_modifier.update_node_config(wf_original, "node_llm_1", {"temperature": 0.05})
    wf_v3 = workflow_modifier.add_node(
        wf_v2,
        WorkflowNodeSchema(
            id="brand_new_node",
            type="Output",
            name="Backup Export",
            position=NodePosition(x=800, y=200),
            config={"outputFormat": "json"},
        )
    )

    # Verify original workflow is 100% byte-for-byte identical to its initial state
    assert wf_original.model_dump() == original_dump
    assert wf_original.version == "1.0.0"
    assert len(wf_original.nodes) == len(original_dump["nodes"])


# ---------------------------------------------------------------------------
# API Endpoints Integration Tests
# ---------------------------------------------------------------------------

def test_api_component_catalog():
    """Verify GET /api/v1/workflows/components returns all 7 components."""
    response = client.get("/api/v1/workflows/components")
    assert response.status_code == 200
    data = response.json()
    assert data["total_components"] == 7
    types = [c["type"] for c in data["components"]]
    assert "Input" in types
    assert "LLM" in types
    assert "Human Approval" in types


def test_legacy_fixture_workflow_generation(sample_valid_plan):
    """Keep the six-node legacy fixture on the internal generator path."""
    wf_data = workflow_generator.generate(sample_valid_plan.model_dump()).model_dump()
    assert wf_data["name"] == "Financial Analysis Pipeline"
    assert len(wf_data["nodes"]) == 6


def test_api_workflow_validate(sample_valid_plan):
    """Verify POST /api/v1/workflows/validate evaluates validity correctly."""
    wf = workflow_generator.generate(sample_valid_plan)
    response = client.post("/api/v1/workflows/validate", json={"workflow": wf.model_dump()})
    assert response.status_code == 200
    result = response.json()
    assert result["is_valid"] is True
    assert result["metrics"]["total_nodes"] == 6


def test_api_workflow_modify(sample_valid_plan):
    """Verify POST /api/v1/workflows/modify applies patches and returns diff."""
    wf = workflow_generator.generate(sample_valid_plan)
    patch = {
        "update_configs": [
            {"node_id": "node_llm_1", "config": {"temperature": 0.4}}
        ],
        "bump_version": "patch",
    }
    response = client.post(
        "/api/v1/workflows/modify",
        json={"workflow": wf.model_dump(), "patch": patch},
    )
    assert response.status_code == 200
    res_data = response.json()
    assert res_data["workflow"]["version"] == "1.0.1"
    assert res_data["diff"]["has_changes"] is True
    assert len(res_data["diff"]["modified_nodes"]) == 1


# ---------------------------------------------------------------------------
# Test: Workflow Rollback Preservation & Immutability
# ---------------------------------------------------------------------------

def test_workflow_rollback_preservation_and_immutability(sample_valid_plan):
    """
    Verifies that:
    1. restore_version creates an independent exact replica preserving node IDs, connections, and configurations.
    2. rollback_to_version creates a new forward version restoring target topology and configurations.
    3. Neither original historical versions nor current versions are unexpectedly mutated.
    4. WorkflowHistory correctly tracks revisions and executes rollback without corrupting past snapshots.
    """
    # 1. Generate baseline workflow v1 (version 1.0.0)
    wf_v1 = workflow_generator.generate(sample_valid_plan)
    wf_v1.version = "1.0.0"
    v1_dump = copy.deepcopy(wf_v1.model_dump())
    v1_node_ids = {n.id for n in wf_v1.nodes}
    v1_edge_ids = {e.id for e in wf_v1.edges}

    # Verify restore_version directly
    restored_v1 = restore_version(wf_v1)
    assert restored_v1.name == wf_v1.name
    assert {n.id for n in restored_v1.nodes} == v1_node_ids
    assert {e.id for e in restored_v1.edges} == v1_edge_ids
    # Check that mutating restored does not mutate wf_v1
    restored_v1.nodes[0].name = "Mutated Name"
    assert wf_v1.nodes[0].name != "Mutated Name"

    # 2. Apply a modification to create v2 (version 1.1.0)
    patch = {
        "update_configs": [
            {"node_id": "node_llm_1", "config": {"temperature": 0.95}}
        ],
        "add_nodes": [
            {
                "type": "Tool",
                "name": "Audit Logging Tool",
                "position": {"x": 800, "y": 400},
                "config": {"tool_name": "audit_logger"},
            }
        ],
        "bump_version": "minor",
    }
    wf_v2, diff_v1_to_v2 = workflow_modifier.apply_patch(wf_v1, patch)
    v2_dump = copy.deepcopy(wf_v2.model_dump())
    assert wf_v2.version == "1.1.0"
    assert len(wf_v2.nodes) == len(wf_v1.nodes) + 1

    # 3. Rollback from v2 to v1
    rolled_back_wf, rollback_diff = rollback_to_version(wf_v2, wf_v1, bump="minor")

    # Assert new forward version number (1.2.0)
    assert rolled_back_wf.version == "1.2.0"

    # Assert target topology and configuration preservation
    assert len(rolled_back_wf.nodes) == len(wf_v1.nodes)
    assert {n.id for n in rolled_back_wf.nodes} == v1_node_ids
    assert {e.id for e in rolled_back_wf.edges} == v1_edge_ids

    # Assert specific node config rolled back
    target_llm = next(n for n in wf_v1.nodes if n.id == "node_llm_1")
    rolled_back_llm = next(n for n in rolled_back_wf.nodes if n.id == "node_llm_1")
    assert rolled_back_llm.config["temperature"] == target_llm.config["temperature"]

    # Assert diff reflects the rollback removal of the newly added node in v2
    assert rollback_diff.has_changes is True
    assert len(rollback_diff.removed_nodes) == 1
    assert rollback_diff.removed_nodes[0].name == "Audit Logging Tool"

    # 4. Strict immutability: Ensure historical wf_v1 and wf_v2 are completely unmodified
    assert wf_v1.model_dump() == v1_dump
    assert wf_v2.model_dump() == v2_dump

    # 5. WorkflowHistory class verification
    history = WorkflowHistory()
    history.save_version(wf_v1)
    history.save_version(wf_v2)
    assert history.list_versions() == ["1.0.0", "1.1.0"]

    rolled_from_history, hist_diff = history.rollback(target_version="1.0.0", bump="minor")
    assert rolled_from_history.version == "1.2.0"
    assert len(rolled_from_history.nodes) == len(wf_v1.nodes)
    assert history.list_versions() == ["1.0.0", "1.1.0", "1.2.0"]

    # Past snapshots in history remain intact
    assert history.get_version("1.0.0").model_dump() == v1_dump
    assert history.get_version("1.1.0").model_dump() == v2_dump


# ---------------------------------------------------------------------------
# Test: Workflow Performance Tracking Configuration
# ---------------------------------------------------------------------------

def test_workflow_performance_tracking_configuration(sample_valid_plan):
    """
    Verifies that generated workflows contain configuration and metadata to support
    runtime execution performance tracking (duration, status, timestamps, metrics)
    WITHOUT inventing hallucinated runtime metrics during workflow generation.
    """
    wf = workflow_generator.generate(sample_valid_plan)

    # 1. Performance tracking flag on workflow configuration
    assert hasattr(wf.configuration, "collectMetrics")
    assert wf.configuration.collectMetrics is True
    assert wf.configuration.timeoutSeconds > 0

    # 2. Output node execution metrics reporting flag
    output_nodes = [n for n in wf.nodes if n.type == "Output"]
    assert len(output_nodes) > 0
    for out_node in output_nodes:
        assert "includeExecutionMetrics" in out_node.config
        assert out_node.config["includeExecutionMetrics"] is True

    # 3. Timestamp metadata for lifecycle and duration tracking
    definition = workflow_generator.to_workflow_definition(wf)
    metadata = definition.get("metadata", {})
    assert "createdAt" in metadata
    assert "updatedAt" in metadata
    # Verify ISO-8601 formatting
    assert "T" in metadata["createdAt"]
    assert "T" in metadata["updatedAt"]

    # 4. Strict check: static workflow generation does NOT invent fake runtime values
    # (e.g. execution duration, runtime status like 'completed', execution logs)
    wf_dict = wf.model_dump()
    for node in wf_dict.get("nodes", []):
        assert "executionDuration" not in node
        assert "runtimeStatus" not in node
        assert "logs" not in node
        assert "executionTimeMs" not in node


# ---------------------------------------------------------------------------
# Test: API Workflow Rollback Endpoint
# ---------------------------------------------------------------------------

def test_api_workflow_rollback(sample_valid_plan):
    """Verify POST /api/v1/workflows/rollback restores target workflow version."""
    wf_v1 = workflow_generator.generate(sample_valid_plan)
    wf_v1.version = "1.0.0"

    patch = {
        "update_configs": [
            {"node_id": "node_llm_1", "config": {"temperature": 0.1}}
        ],
        "bump_version": "minor",
    }
    wf_v2, _ = workflow_modifier.apply_patch(wf_v1, patch)

    payload = {
        "current": wf_v2.model_dump(),
        "target": wf_v1.model_dump(),
        "bump_version": "minor",
    }
    response = client.post("/api/v1/workflows/rollback", json=payload)
    assert response.status_code == 200
    data = response.json()
    assert data["workflow"]["version"] == "1.2.0"
    assert data["diff"]["has_changes"] is True
    # Verify temperature reverted back to original
    reverted_llm = next(n for n in data["workflow"]["nodes"] if n["id"] == "node_llm_1")
    original_llm = next(n for n in wf_v1.nodes if n.id == "node_llm_1")
    assert reverted_llm["config"]["temperature"] == original_llm.config["temperature"]


# ---------------------------------------------------------------------------
# Extended Audited Tests: Backend Startup, Step Refs, React Flow & Member 4
# ---------------------------------------------------------------------------

def test_backend_startup_and_health_without_member2():
    """Verify backend health endpoints work without requiring Member 2 planner."""
    resp = client.get("/api/v1/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["service"] == "AgentForge AI"
    assert data["details"]["supported_nodes_count"] == 7


def test_duplicate_step_identifier_rejection():
    """Verify generator rejects duplicate plan step IDs with ValueError."""
    plan = ExecutionPlan(
        name="Duplicate Step Plan",
        steps=[
            ExecutionPlanStep(
                id="step_dup",
                title="First Ingestion",
                component_type="Input",
            ),
            ExecutionPlanStep(
                id="step_dup",
                title="Second Ingestion",
                component_type="Input",
            ),
        ],
    )
    with pytest.raises(ValueError, match="Duplicate step identifier 'step_dup'"):
        workflow_generator.generate(plan)


def test_unresolved_step_reference_rejection():
    """Verify generator rejects unresolved step references in next_steps and branches."""
    # 1. Unresolved in next_steps
    plan_unresolved_next = ExecutionPlan(
        name="Unresolved Next Plan",
        steps=[
            ExecutionPlanStep(
                id="step_1",
                title="Input Step",
                component_type="Input",
                next_steps=["non_existent_step_target"],
            )
        ],
    )
    with pytest.raises(ValueError, match="Unresolved step reference in next_steps"):
        workflow_generator.generate(plan_unresolved_next)

    # 2. Unresolved in branch_conditions
    plan_unresolved_branch = ExecutionPlan(
        name="Unresolved Branch Plan",
        steps=[
            ExecutionPlanStep(
                id="step_1",
                title="Condition Step",
                component_type="Condition",
                branch_conditions={"true": "ghost_target_step"},
            )
        ],
    )
    with pytest.raises(ValueError, match="Unresolved step reference in branch 'true'"):
        workflow_generator.generate(plan_unresolved_branch)


def test_silently_missing_connections_and_self_loops_prevention():
    """Verify self-loops are rejected and all explicit references produce edges."""
    plan_self_loop = ExecutionPlan(
        name="Self Loop Plan",
        steps=[
            ExecutionPlanStep(
                id="step_loop",
                title="Self Looping Step",
                component_type="Input",
                next_steps=["step_loop"],
            )
        ],
    )
    with pytest.raises(ValueError, match="cannot connect to itself"):
        workflow_generator.generate(plan_self_loop)


def test_stable_node_identifiers_across_edits():
    """Verify node identifiers are deterministically derived and preserved across edits."""
    plan = ExecutionPlan(
        name="Deterministic Stable Plan",
        steps=[
            ExecutionPlanStep(
                id="upload_pdf",
                title="Upload PDF Document",
                component_type="Input",
                next_steps=["summarize_gemini"],
            ),
            ExecutionPlanStep(
                id="summarize_gemini",
                title="Summarize Document",
                component_type="LLM",
                config={"model": "gemini-1.5-pro"},
                next_steps=["deliver_result"],
            ),
            ExecutionPlanStep(
                id="deliver_result",
                title="Deliver Markdown Result",
                component_type="Output",
            ),
        ],
    )
    wf = workflow_generator.generate(plan)
    node_ids = [n.id for n in wf.nodes]
    assert "node_upload_pdf" in node_ids
    assert "node_summarize_gemini" in node_ids
    assert "node_deliver_result" in node_ids

    # Modify a node and verify all IDs remain identical
    patched_wf, diff = workflow_modifier.apply_patch(
        wf,
        patch={
            "update_configs": [
                {"node_id": "node_summarize_gemini", "config": {"temperature": 0.2}}
            ]
        },
    )
    patched_node_ids = [n.id for n in patched_wf.nodes]
    assert patched_node_ids == node_ids


def test_edge_handle_mappings_condition_and_approval():
    """Verify Condition nodes map true/false handles and Human Approval maps approved/rejected handles."""
    plan = ExecutionPlan(
        name="Handle Mapping Verification",
        steps=[
            ExecutionPlanStep(
                id="input_step",
                title="Input Step",
                component_type="Input",
                next_steps=["condition_step"],
            ),
            ExecutionPlanStep(
                id="condition_step",
                title="Gate Condition",
                component_type="Condition",
                branch_conditions={
                    "true": "approval_step",
                    "false": "output_step",
                },
            ),
            ExecutionPlanStep(
                id="approval_step",
                title="Human Approval Gate",
                component_type="Human Approval",
                next_steps=["output_step"],
            ),
            ExecutionPlanStep(
                id="output_step",
                title="Final Output",
                component_type="Output",
            ),
        ],
    )
    wf = workflow_generator.generate(plan)

    # Condition edge verification
    cond_true_edge = next(e for e in wf.edges if e.source == "node_condition_step" and e.target == "node_approval_step")
    assert cond_true_edge.sourceHandle == "true"
    assert cond_true_edge.condition == "true"
    assert cond_true_edge.targetHandle is not None

    cond_false_edge = next(e for e in wf.edges if e.source == "node_condition_step" and e.target == "node_output_step")
    assert cond_false_edge.sourceHandle == "false"
    assert cond_false_edge.condition == "false"
    assert cond_false_edge.targetHandle is not None

    # Approval edge verification
    approval_edge = next(e for e in wf.edges if e.source == "node_approval_step" and e.target == "node_output_step")
    assert approval_edge.sourceHandle == "approved"
    assert approval_edge.targetHandle is not None


def test_input_and_output_mappings_preservation():
    """Verify input and output contracts on plan steps are preserved on generated nodes."""
    plan = ExecutionPlan(
        name="Contract Mapping Preservation",
        steps=[
            ExecutionPlanStep(
                id="step_in",
                title="Data Input",
                component_type="Input",
                inputs=[],
                outputs=["payload", "metadata"],
                next_steps=["step_out"],
            ),
            ExecutionPlanStep(
                id="step_out",
                title="Data Output",
                component_type="Output",
                inputs=["payload"],
                outputs=[],
            ),
        ],
    )
    wf = workflow_generator.generate(plan)
    in_node = next(n for n in wf.nodes if n.id == "node_step_in")
    out_node = next(n for n in wf.nodes if n.id == "node_step_out")

    assert in_node.outputHandles == ["payload", "metadata"]
    assert in_node.config["outputs"] == ["payload", "metadata"]
    assert out_node.inputHandles == ["payload"]
    assert out_node.config["inputs"] == ["payload"]


def test_validation_rejection_on_invalid_modification(sample_valid_plan):
    """Verify modifier rejects modifications that produce invalid workflow configurations."""
    wf = workflow_generator.generate(sample_valid_plan)
    # Invalid temperature > 1.0
    with pytest.raises(ValueError):
        workflow_modifier.update_node_config(
            wf,
            node_id="node_llm_1",
            config_updates={"temperature": 99.9},
        )


def test_history_snapshot_immutability_overwrite_prevention(sample_valid_plan):
    """Verify WorkflowHistory prevents accidental overwriting of immutable snapshots."""
    wf = workflow_generator.generate(sample_valid_plan)
    wf.version = "1.0.0"

    history = WorkflowHistory()
    history.save_version(wf)

    # Attempting to re-save the exact same version without permission raises ValueError
    with pytest.raises(ValueError, match="already exists in history"):
        history.save_version(wf)


def test_react_flow_bidirectional_conversion(sample_valid_plan):
    """Verify roundtrip conversion between canonical workflow and React Flow formats."""
    wf = workflow_generator.generate(sample_valid_plan)

    # To React Flow
    rf_data = workflow_generator.to_react_flow(wf)
    assert "nodes" in rf_data
    assert "edges" in rf_data
    assert len(rf_data["nodes"]) == len(wf.nodes)
    for rf_node in rf_data["nodes"]:
        assert rf_node["type"] == "custom"
        assert "componentType" in rf_node["data"]
        assert "label" in rf_node["data"]

    # From React Flow
    reconstructed_wf = workflow_generator.from_react_flow(rf_data, name=wf.name)
    assert reconstructed_wf.name == wf.name
    assert len(reconstructed_wf.nodes) == len(wf.nodes)
    assert len(reconstructed_wf.edges) == len(wf.edges)

    # API endpoints integration
    resp_to_rf = client.post("/api/v1/workflows/to-react-flow", json=wf.model_dump())
    assert resp_to_rf.status_code == 200
    assert len(resp_to_rf.json()["nodes"]) == len(wf.nodes)

    resp_from_rf = client.post("/api/v1/workflows/from-react-flow", json=resp_to_rf.json())
    assert resp_from_rf.status_code == 200
    assert resp_from_rf.json()["name"] == wf.name


def test_member4_shared_fixtures_compatibility():
    """Verify all 4 shared Member 3 / Member 4 fixtures are valid and exposed via API."""
    f1 = create_simple_execution_workflow()
    f2 = create_conditional_branching_workflow()
    f3 = create_branch_joins_workflow()
    f4 = create_human_approval_workflow()

    for f in (f1, f2, f3, f4):
        val = workflow_validator.validate(f)
        assert val.is_valid is True, f"Fixture '{f.name}' failed validation: {val.summary()}"

    # Verify API fixtures endpoint
    resp = client.get("/api/v1/workflows/fixtures")
    assert resp.status_code == 200
    fixtures_data = resp.json()
    assert "simple_execution" in fixtures_data
    assert "conditional_branching" in fixtures_data
    assert "branch_joins" in fixtures_data
    assert "human_approval" in fixtures_data


# ---------------------------------------------------------------------------
# Task 2 Regression Tests: Metadata & Configuration Preservation
# ---------------------------------------------------------------------------

def test_collect_metrics_round_trip_true_and_false():
    """Task 2: Verify collectMetrics=True and collectMetrics=False survive generation, schema validation, and serialization."""
    # 1. Test explicit collectMetrics=False with WorkflowConfigurationSchema
    plan_false_model = ExecutionPlan(
        name="Metrics False Model Plan",
        configuration=WorkflowConfigurationSchema(
            timeoutSeconds=150,
            maxRetries=1,
            autoRepairEnabled=False,
            executionMode="langgraph",
            collectMetrics=False,
        ),
        steps=[
            ExecutionPlanStep(title="Input Step", component_type="Input"),
            ExecutionPlanStep(title="Output Step", component_type="Output"),
        ],
    )
    wf_false = workflow_generator.generate(plan_false_model)
    assert wf_false.configuration.collectMetrics is False
    assert wf_false.configuration.autoRepairEnabled is False
    assert wf_false.configuration.timeoutSeconds == 150
    assert wf_false.configuration.maxRetries == 1

    # Round-trip through definition export/import
    def_false = workflow_generator.to_workflow_definition(wf_false)
    assert def_false["configuration"]["collectMetrics"] is False
    assert def_false["configuration"]["autoRepairEnabled"] is False
    imported_false = workflow_generator.from_workflow_definition(def_false)
    assert imported_false.configuration.collectMetrics is False
    assert imported_false.configuration.autoRepairEnabled is False

    # 2. Test explicit collectMetrics=False with raw dict
    plan_false_dict = {
        "name": "Metrics False Dict Plan",
        "configuration": {
            "timeoutSeconds": 90,
            "maxRetries": 3,
            "autoRepairEnabled": True,
            "executionMode": "langgraph",
            "collectMetrics": False,
        },
        "tasks": [
            {"task_id": "t1", "name": "Input Step", "task_type": "Input"},
            {"task_id": "t2", "name": "Output Step", "task_type": "Output", "dependencies": ["t1"]},
        ],
    }
    wf_false_dict = workflow_generator.generate(plan_false_dict)
    assert wf_false_dict.configuration.collectMetrics is False
    assert wf_false_dict.configuration.timeoutSeconds == 90
    assert wf_false_dict.configuration.maxRetries == 3

    # Use a real producer envelope with a synthetic workflow configuration edit.
    from json import loads
    from app.services.workflow.member2_ingress import prepare_official_plan
    from tests.test_member2_official_preflight import published_body

    published_plan = loads(published_body("ready_summary_json"))
    prepared, connections = prepare_official_plan({
        **published_plan, "configuration": plan_false_dict["configuration"],
    })
    official_graph = workflow_generator.generate(prepared, explicit_connections=connections)
    assert official_graph.configuration.collectMetrics is False

    # 3. Test explicit collectMetrics=True
    plan_true = {
        "name": "Metrics True Plan",
        "configuration": {"collectMetrics": True, "timeoutSeconds": 240},
        "tasks": [
            {"task_id": "t1", "name": "In", "task_type": "Input"},
            {"task_id": "t2", "name": "Out", "task_type": "Output", "dependencies": ["t1"]},
        ],
    }
    wf_true = workflow_generator.generate(plan_true)
    assert wf_true.configuration.collectMetrics is True
    assert wf_true.configuration.timeoutSeconds == 240

    prepared, connections = prepare_official_plan({
        **published_plan, "configuration": plan_true["configuration"],
    })
    official_graph = workflow_generator.generate(prepared, explicit_connections=connections)
    assert official_graph.configuration.collectMetrics is True


def test_invalid_node_configurations_rejected():
    """Task 2: Verify missing required configuration and invalid values are rejected with controlled errors."""
    # 1. LLM with empty model
    wf_bad_llm = WorkflowBase(
        name="Bad LLM Config",
        nodes=[
            WorkflowNodeSchema(
                id="n_llm",
                type="LLM",
                name="LLM Node",
                position=NodePosition(x=100.0, y=100.0),
                config={"model": "   "},  # empty model
            )
        ],
        edges=[],
    )
    res = workflow_validator.validate(wf_bad_llm)
    assert res.is_valid is False
    assert any("model name must not be empty" in e.description.lower() for e in res.errors)

    # 2. LLM with temperature > 1.0
    wf_bad_temp = WorkflowBase(
        name="Bad Temperature Config",
        nodes=[
            WorkflowNodeSchema(
                id="n_llm",
                type="LLM",
                name="LLM Node",
                position=NodePosition(x=100.0, y=100.0),
                config={"model": "gemini-1.5-pro", "temperature": 2.5},
            )
        ],
        edges=[],
    )
    res_temp = workflow_validator.validate(wf_bad_temp)
    assert res_temp.is_valid is False
    assert any("less than or equal to 1" in e.description for e in res_temp.errors)

    # 3. Document Reader with chunkSize < 50
    wf_bad_chunk = WorkflowBase(
        name="Bad Chunk Config",
        nodes=[
            WorkflowNodeSchema(
                id="n_doc",
                type="Document Reader",
                name="Doc Reader",
                position=NodePosition(x=100.0, y=100.0),
                config={"chunkSize": 20},  # less than min 50
            )
        ],
        edges=[],
    )
    res_chunk = workflow_validator.validate(wf_bad_chunk)
    assert res_chunk.is_valid is False
    assert any("greater than or equal to 50" in e.description for e in res_chunk.errors)

    # 4. Document Reader with chunkOverlap >= chunkSize
    wf_bad_overlap = WorkflowBase(
        name="Bad Overlap Config",
        nodes=[
            WorkflowNodeSchema(
                id="n_doc",
                type="Document Reader",
                name="Doc Reader",
                position=NodePosition(x=100.0, y=100.0),
                config={"chunkSize": 500, "chunkOverlap": 600},
            )
        ],
        edges=[],
    )
    res_overlap = workflow_validator.validate(wf_bad_overlap)
    assert res_overlap.is_valid is False
    assert any("must be less than chunkSize" in e.description for e in res_overlap.errors)

    # 5. Tool with empty toolName
    wf_bad_tool = WorkflowBase(
        name="Bad Tool Config",
        nodes=[
            WorkflowNodeSchema(
                id="n_tool",
                type="Tool",
                name="Tool Node",
                position=NodePosition(x=100.0, y=100.0),
                config={"toolName": ""},
            )
        ],
        edges=[],
    )
    res_tool = workflow_validator.validate(wf_bad_tool)
    assert res_tool.is_valid is False
    assert any("toolName must not be empty" in e.description for e in res_tool.errors)

    # 6. Condition with empty leftOperand
    wf_bad_cond = WorkflowBase(
        name="Bad Condition Config",
        nodes=[
            WorkflowNodeSchema(
                id="n_cond",
                type="Condition",
                name="Condition Node",
                position=NodePosition(x=100.0, y=100.0),
                config={"operator": "equals", "leftOperand": ""},
            )
        ],
        edges=[],
    )
    res_cond = workflow_validator.validate(wf_bad_cond)
    assert res_cond.is_valid is False
    assert any("leftOperand (variable/path) must not be empty" in e.description for e in res_cond.errors)

    # 7. Output with unsupported outputFormat
    wf_bad_out = WorkflowBase(
        name="Bad Output Config",
        nodes=[
            WorkflowNodeSchema(
                id="n_out",
                type="Output",
                name="Output Node",
                position=NodePosition(x=100.0, y=100.0),
                config={"outputFormat": "unsupported_audio_format"},
            )
        ],
        edges=[],
    )
    res_out = workflow_validator.validate(wf_bad_out)
    assert res_out.is_valid is False
    assert any("outputFormat" in e.description for e in res_out.errors)


def test_invalid_condition_operators_rejected():
    """Task 2: Verify incorrect condition operators are rejected through controlled errors."""
    wf_invalid_op = WorkflowBase(
        name="Invalid Op Test",
        nodes=[
            WorkflowNodeSchema(
                id="n_cond",
                type="Condition",
                name="Check",
                position=NodePosition(x=100.0, y=100.0),
                config={"operator": "unsupported_comparison_operator_xyz", "leftOperand": "x", "rightOperand": "y"},
            )
        ],
        edges=[],
    )
    res = workflow_validator.validate(wf_invalid_op)
    assert res.is_valid is False
    assert any("Unsupported condition operator" in e.description for e in res.errors)

    # Submit via REST API generation endpoint
    payload = {
        "tasks": [
            {
                "task_id": "c1",
                "name": "Check Step",
                "task_type": "Condition",
                "parameters": {"operator": "invalid_op_xyz", "leftOperand": "status"},
            }
        ]
    }
    resp = client.post("/api/v1/workflows/generate", json=payload)
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "INVALID_EXECUTION_PLAN_SCHEMA"
    with pytest.raises(ValueError, match="Unsupported condition operator"):
        workflow_generator.generate(payload)


def test_invalid_approval_configurations_rejected():
    """Task 2: Verify invalid human approval configurations are rejected."""
    # 1. timeoutMinutes <= 0
    wf_zero_timeout = WorkflowBase(
        name="Zero Timeout Approval",
        nodes=[
            WorkflowNodeSchema(
                id="n_appr",
                type="Human Approval",
                name="Approval Gate",
                position=NodePosition(x=100.0, y=100.0),
                config={"timeoutMinutes": 0, "defaultAction": "reject"},
            )
        ],
        edges=[],
    )
    res = workflow_validator.validate(wf_zero_timeout)
    assert res.is_valid is False
    assert any("greater than or equal to 1" in e.description for e in res.errors)

    # 2. timeoutMinutes > 1440
    wf_excess_timeout = WorkflowBase(
        name="Excess Timeout Approval",
        nodes=[
            WorkflowNodeSchema(
                id="n_appr",
                type="Human Approval",
                name="Approval Gate",
                position=NodePosition(x=100.0, y=100.0),
                config={"timeoutMinutes": 3000, "defaultAction": "reject"},
            )
        ],
        edges=[],
    )
    res_excess = workflow_validator.validate(wf_excess_timeout)
    assert res_excess.is_valid is False
    assert any("less than or equal to 1440" in e.description for e in res_excess.errors)

    # 3. Invalid defaultAction
    wf_bad_action = WorkflowBase(
        name="Bad Action Approval",
        nodes=[
            WorkflowNodeSchema(
                id="n_appr",
                type="Human Approval",
                name="Approval Gate",
                position=NodePosition(x=100.0, y=100.0),
                config={"timeoutMinutes": 60, "defaultAction": "invalid_action_choice"},
            )
        ],
        edges=[],
    )
    res_action = workflow_validator.validate(wf_bad_action)
    assert res_action.is_valid is False
    assert any("defaultAction" in e.description for e in res_action.errors)


def test_invalid_handle_references_warning():
    """Task 2: Verify edges referencing non-existent handles produce controlled warnings."""
    wf_bad_handles = WorkflowBase(
        name="Bad Handles Test",
        nodes=[
            WorkflowNodeSchema(
                id="node_in",
                type="Input",
                name="Input Node",
                position=NodePosition(x=100.0, y=100.0),
                outputHandles=["output"],
            ),
            WorkflowNodeSchema(
                id="node_out",
                type="Output",
                name="Output Node",
                position=NodePosition(x=400.0, y=100.0),
                inputHandles=["input"],
            ),
        ],
        edges=[
            WorkflowEdgeSchema(
                id="e_bad_handle",
                source="node_in",
                target="node_out",
                sourceHandle="nonexistent_out_handle",
                targetHandle="nonexistent_in_handle",
            )
        ],
    )
    res = workflow_validator.validate(wf_bad_handles)
    # Unknown handle produces non-blocking warnings while keeping structure valid
    assert len(res.warnings) >= 2
    warn_titles = [w.title for w in res.warnings]
    assert "Unknown Source Handle" in warn_titles
    assert "Unknown Target Handle" in warn_titles


def test_condition_human_approval_and_dag_member4_compatibility():
    """Task 2: Detailed structural compatibility check for Condition, Human Approval, and DAG workflows with Member 4."""
    # 1. Condition workflow
    wf_cond = create_conditional_branching_workflow()
    cond_node = next(n for n in wf_cond.nodes if n.type == "Condition")
    assert cond_node.outputHandles == ["true", "false"]
    assert "operator" in cond_node.config
    assert "leftOperand" in cond_node.config or "variable" in cond_node.config
    # Verify edge conditions
    cond_edges = [e for e in wf_cond.edges if e.source == cond_node.id]
    assert len(cond_edges) == 2
    true_edge = next(e for e in cond_edges if e.condition == "true")
    false_edge = next(e for e in cond_edges if e.condition == "false")
    assert true_edge.sourceHandle == "true"
    assert false_edge.sourceHandle == "false"
    assert true_edge.target != false_edge.target

    # 2. Human approval workflow
    wf_appr = create_human_approval_workflow()
    appr_node = next(n for n in wf_appr.nodes if n.type == "Human Approval")
    assert "payload" in appr_node.inputHandles
    assert "approved" in appr_node.outputHandles
    assert "rejected" in appr_node.outputHandles
    assert "promptMessage" in appr_node.config or "prompt" in appr_node.config
    assert appr_node.config.get("defaultAction") in ("reject", "escalate", "proceed")
    # Verify outgoing continuation edge uses "approved" handle
    outgoing_appr = [e for e in wf_appr.edges if e.source == appr_node.id]
    assert len(outgoing_appr) == 1
    assert outgoing_appr[0].sourceHandle == "approved"

    # 3. DAG & branch join workflow
    wf_dag = create_branch_joins_workflow()
    assert len(wf_dag.nodes) == 6
    # No duplicate edges
    edge_ids = [e.id for e in wf_dag.edges]
    assert len(edge_ids) == len(set(edge_ids))
    # No unresolved node references
    node_ids = {n.id for n in wf_dag.nodes}
    for e in wf_dag.edges:
        assert e.source in node_ids
        assert e.target in node_ids
    # Convergent join at node_llm_join
    join_node = next(n for n in wf_dag.nodes if n.id == "node_llm_join")
    incoming_join = [e for e in wf_dag.edges if e.target == join_node.id]
    assert len(incoming_join) == 2
    # Both upstream tools target the LLM context handle
    for edge in incoming_join:
        assert edge.targetHandle == "context"

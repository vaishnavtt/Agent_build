import pytest

from app.schemas.workflow import WorkflowCreate
from app.services.workflow.generator import workflow_generator
from app.services.workflow.validator import workflow_validator


def make_graph(node_count, connections, mode="dag"):
    return {
        "name": "Validation regression",
        "configuration": {"executionMode": mode},
        "nodes": [
            {"id": str(i), "name": f"Node {i}", "type": "LLM", "position": {"x": i, "y": 0}}
            for i in range(node_count)
        ],
        "edges": [
            {"id": f"edge_{i}", "source": str(source), "target": str(target)}
            for i, (source, target) in enumerate(connections)
        ],
    }


@pytest.mark.parametrize("cyclic", [False, True])
def test_deep_graph_cycle_detection(cyclic):
    connections = [(i, i + 1) for i in range(1199)]
    if cyclic:
        connections.append((1199, 600))

    result = workflow_validator.validate(make_graph(1200, connections))

    assert result.is_valid is True
    assert result.metrics.has_cycles is cyclic


def test_cycle_in_separate_connected_component():
    result = workflow_validator.validate(make_graph(4, [(0, 1), (2, 3), (3, 2)]))

    assert result.is_valid is True
    assert result.metrics.has_cycles is True


@pytest.mark.parametrize("mode", ["dag", "sequential", "langgraph"])
def test_two_node_cycle_preserves_mode_policy(mode):
    result = workflow_validator.validate(make_graph(2, [(0, 1), (1, 0)], mode))

    assert result.is_valid is True
    assert result.metrics.has_cycles is True
    assert any(issue.id == "cycle_in_dag_mode" for issue in result.warnings) == (mode != "langgraph")


def test_self_loop_remains_an_error():
    result = workflow_validator.validate(make_graph(1, [(0, 0)], "langgraph"))

    assert result.is_valid is False
    assert result.metrics.has_cycles is True
    assert any(issue.id == "self_loop_edge_0" for issue in result.errors)


@pytest.mark.parametrize("payload", [[], "workflow", None, 42, True, {"name": "Bad", "nodes": 42}])
def test_invalid_payload_returns_structured_schema_error(payload):
    result = workflow_validator.validate(payload)

    assert result.is_valid is False
    assert result.metrics.error_count == 1
    assert [issue.id for issue in result.errors] == ["schema_syntax_error"]


@pytest.mark.parametrize("representation", ["flat", "typed", "canonical"])
def test_valid_acyclic_graph_in_supported_representations(representation):
    payload = make_graph(2, [(0, 1)])
    if representation == "typed":
        payload = WorkflowCreate.model_validate(payload)
    elif representation == "canonical":
        payload = workflow_generator.to_workflow_definition(WorkflowCreate.model_validate(payload))

    result = workflow_validator.validate(payload)

    assert result.is_valid is True
    assert result.metrics.has_cycles is False


@pytest.mark.parametrize(
    ("first_id", "second_id", "final_id"),
    [
        ("foo", "node_foo", "node_foo"),
        ("foo", " foo ", "node_foo"),
        ("node_output_1", None, "node_output_1"),
    ],
)
def test_normalized_id_collision_is_rejected_before_edge_resolution(first_id, second_id, final_id):
    plan = {"steps": [
        {"id": first_id, "title": "Input", "component_type": "Input", "next_steps": ["missing"]},
        {"id": second_id, "title": "Output", "component_type": "Output"},
    ]}

    with pytest.raises(ValueError) as exc:
        workflow_generator.generate(plan)

    assert str(exc.value) == f"Duplicate generated node ID '{final_id}' after normalization."


@pytest.mark.parametrize(
    ("source_id", "middle_title"),
    [("start", "start"), ("1", "Condition")],
)
@pytest.mark.parametrize("connection_field", ["dependencies", "next_steps"])
def test_explicit_reference_survives_title_or_index_alias(source_id, middle_title, connection_field):
    source = {"id": source_id, "title": "Input", "component_type": "Input"}
    condition = {
        "id": "check",
        "title": middle_title,
        "component_type": "Condition",
        "branch_conditions": {"true": "done"},
    }
    if connection_field == "dependencies":
        condition["dependencies"] = [source_id]
    else:
        source["next_steps"] = ["check"]
    plan = {"steps": [source, condition, {"id": "done", "title": "Output", "component_type": "Output"}]}

    first = workflow_generator.generate(plan)
    second = workflow_generator.generate(plan)

    assert [node.id for node in first.nodes] == [f"node_{source_id}", "node_check", "node_done"]
    assert len(first.edges) == 2
    assert {(edge.source, edge.target, edge.condition) for edge in first.edges} == {
        (f"node_{source_id}", "node_check", None),
        ("node_check", "node_done", "true"),
    }
    assert first.model_dump() == second.model_dump()

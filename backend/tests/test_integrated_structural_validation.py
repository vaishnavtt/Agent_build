from app.services.validation import WorkflowValidator
from app.services.workflow import ExecutionPlan, WorkflowGenerator


def test_structural_validator_accepts_canonical_echo_and_rejects_bad_handle():
    plan = ExecutionPlan(
        name="Echo",
        steps=[
            {
                "id": "message",
                "title": "Message",
                "component_type": "Input",
                "config": {"inputType": "text", "required": True},
            },
            {
                "id": "reply",
                "title": "Reply",
                "component_type": "Output",
                "dependencies": ["message"],
                "config": {"outputFormat": "raw_text"},
            },
        ],
    )
    graph = WorkflowGenerator().generate(plan)
    payload = graph.model_dump()
    nodes, edges = payload["nodes"], payload["edges"]
    assert [node["id"] for node in nodes] == ["node_message", "node_reply"]
    assert len(edges) == 1
    assert (edges[0]["sourceHandle"], edges[0]["targetHandle"]) == ("output", "input")

    validator = WorkflowValidator()
    report = validator.validate(nodes, edges)
    assert report.is_valid, report.errors

    wrong_edge = {**edges[0], "targetHandle": "missing"}
    rejected = validator.validate(nodes, [wrong_edge])
    assert not rejected.is_valid
    assert any(issue.issue_type == "INVALID_TARGET_HANDLE" for issue in rejected.errors)
    assert graph.model_dump() == payload

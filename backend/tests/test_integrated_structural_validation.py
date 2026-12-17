import json
from types import SimpleNamespace

from app.schemas.repair import VerificationStatus
from app.services.repair.graph_policy import fingerprint
from app.services.repair.service import WorkflowSnapshot
from app.services.repair.structural import Member5StructuralValidation, StructuralCandidateIdentity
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
    bridge = Member5StructuralValidation(validator)
    candidate = WorkflowSnapshot("workflow-1", "candidate-1", json.dumps(payload))
    expected = StructuralCandidateIdentity(candidate.workflow_id, candidate.revision_id, fingerprint(payload))
    assert bridge.check(candidate) is VerificationStatus.PASSED
    evidence = bridge.inspect_candidate(candidate, expected=expected)
    assert evidence is not None
    assert evidence.status is VerificationStatus.PASSED
    assert (evidence.node_count, evidence.connection_count) == (2, 1)
    assert bridge.inspect_candidate(candidate, expected=StructuralCandidateIdentity(
        candidate.workflow_id, "different-revision", expected.graph_digest,
    )) is None

    invalid = WorkflowSnapshot(
        candidate.workflow_id, candidate.revision_id, json.dumps({**payload, "edges": [wrong_edge]}),
    )
    assert bridge.check(invalid) is VerificationStatus.FAILED


def test_structural_bridge_rejects_candidate_changed_by_validator():
    class MutatingValidator:
        def validate(self, nodes, edges, workflow_id):
            nodes[0]["id"] = "substituted"
            return SimpleNamespace(
                workflow_id=workflow_id, is_valid=True, total_nodes=len(nodes),
                total_connections=len(edges), errors=[],
            )

    payload = {"nodes": [{"id": "original", "type": "Output"}], "edges": []}
    candidate = WorkflowSnapshot("workflow-1", "candidate-1", json.dumps(payload))
    expected = StructuralCandidateIdentity(candidate.workflow_id, candidate.revision_id, fingerprint(payload))
    bridge = Member5StructuralValidation(MutatingValidator())

    assert bridge.check(candidate) is VerificationStatus.NOT_RUN
    assert bridge.inspect_candidate(candidate, expected=expected) is None
    assert json.loads(candidate.graph_json) == payload

import json
from types import SimpleNamespace

import pytest

from app.schemas.repair import VerificationStatus
from app.services.repair.graph_policy import fingerprint
from app.services.repair.service import WorkflowSnapshot
from app.services.repair.structural import Member5StructuralValidation, StructuralCandidateIdentity
from app.services.validation import WorkflowValidator
from app.services.workflow import ExecutionPlan, WorkflowGenerator


def _echo_graph():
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
    return WorkflowGenerator().generate(plan)


def test_structural_validator_accepts_canonical_echo_and_rejects_bad_handle():
    graph = _echo_graph()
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

def test_structural_bridge_rejects_temporary_handle_correction_and_restoration():
    graph = _echo_graph().model_dump()
    graph["edges"][0]["targetHandle"] = "missing"
    candidate = WorkflowSnapshot("workflow-1", "candidate-1", json.dumps(graph))
    expected = StructuralCandidateIdentity(candidate.workflow_id, candidate.revision_id, fingerprint(graph))
    validator = WorkflowValidator()
    assert Member5StructuralValidation(validator).check(candidate) is VerificationStatus.FAILED

    class TemporaryNormalizer:
        def validate(self, nodes, edges, workflow_id):
            edge = edges[0]
            original_handle = edge["targetHandle"]
            edge["targetHandle"] = "input"
            try:
                return validator.validate(nodes=nodes, edges=edges, workflow_id=workflow_id)
            finally:
                edge["targetHandle"] = original_handle

    bridge = Member5StructuralValidation(TemporaryNormalizer())
    assert (
        bridge.check(candidate),
        bridge.inspect_candidate(candidate, expected=expected),
    ) == (VerificationStatus.NOT_RUN, None)
    assert json.loads(candidate.graph_json) == graph


def test_structural_bridge_preserves_and_protects_nested_react_flow_config():
    graph = _echo_graph().model_dump()
    node = graph["nodes"][0]
    node["data"] = {
        "componentType": node["type"],
        "config": {**node.pop("config"), "sample": [{"label": "original"}]},
    }
    node["type"] = "customWorkflow"
    candidate = WorkflowSnapshot("workflow-1", "candidate-1", json.dumps(graph))
    expected = StructuralCandidateIdentity(candidate.workflow_id, candidate.revision_id, fingerprint(graph))
    validator = WorkflowValidator()

    class InspectingValidator:
        def validate(self, nodes, edges, workflow_id):
            config = nodes[0]["data"]["config"]
            assert config["sample"][0]["label"] == "original"
            return validator.validate(nodes=nodes, edges=edges, workflow_id=workflow_id)

    bridge = Member5StructuralValidation(InspectingValidator())
    assert bridge.check(candidate) is VerificationStatus.PASSED
    evidence = bridge.inspect_candidate(candidate, expected=expected)
    assert evidence is not None
    assert evidence.candidate == expected
    assert evidence.status is VerificationStatus.PASSED

    class MutatingValidator:
        def validate(self, nodes, edges, workflow_id):
            nodes[0]["data"]["config"]["sample"][0]["label"] = "changed"
            return validator.validate(nodes=nodes, edges=edges, workflow_id=workflow_id)

    bridge = Member5StructuralValidation(MutatingValidator())
    assert bridge.check(candidate) is VerificationStatus.NOT_RUN
    assert bridge.inspect_candidate(candidate, expected=expected) is None
    assert json.loads(candidate.graph_json) == graph


@pytest.mark.parametrize("failure_mode", ["exception", "unavailable", "malformed"])
def test_structural_bridge_fails_closed_when_validation_is_unavailable(failure_mode):
    graph = _echo_graph().model_dump()
    candidate = WorkflowSnapshot("workflow-1", "candidate-1", json.dumps(graph))
    expected = StructuralCandidateIdentity(candidate.workflow_id, candidate.revision_id, fingerprint(graph))

    class UnavailableValidator:
        def validate(self, nodes, edges, workflow_id):
            if failure_mode == "exception":
                raise RuntimeError("Structural validator unavailable")
            if failure_mode == "malformed":
                return SimpleNamespace(workflow_id=workflow_id, total_nodes=len(nodes),
                                       total_connections=len(edges), is_valid=True, errors=None)
            return None

    bridge = Member5StructuralValidation(UnavailableValidator())
    assert bridge.check(candidate) is VerificationStatus.NOT_RUN
    assert bridge.inspect_candidate(candidate, expected=expected) is None
    assert json.loads(candidate.graph_json) == graph

"""Targeted consumer contract checks using synthetic records only."""

from copy import deepcopy
from dataclasses import asdict, replace

import pytest
from fastapi import Request

from app.schemas.repair import CandidateExecution, VerificationResult
from app.services.repair.consumer_adapter import (
    RegisteredAssertionRun, RegisteredCandidateRun, RegisteredFailure,
    check_registered_candidate_run, check_registered_failure, check_registered_verification, parse_member4_failure,
)
from app.services.repair.diagnosis_router import DiagnosisRouter
from app.services.repair.gemini_diagnosis import ProviderReply
from app.services.repair.graph_policy import canonical, fingerprint
from app.services.repair.history import StoredRecovery, project
from app.services.repair.integration import RepairService
from app.services.repair.recovery_contracts import BaselineTest, RecoveryScope, VerificationBaseline
from app.services.repair.service import WorkflowSnapshot
from app.services.repair.structural import StructuralCandidateIdentity, StructuralEvidence
from examples.member6_demo import GraphDemo
from tests.test_repair_gemini import FakeProvider, context, definitions, failure, requirements


@pytest.fixture
def envelope(failure, context):
    scope = RecoveryScope(**{key: getattr(failure, key) for key in RecoveryScope.model_fields})
    raw = asdict(context)
    raw.pop("external_evidence")
    return {"failure_information": failure.model_dump(), "diagnosis_context": raw}, scope


def test_configuration_evidence_absent_or_null(envelope):
    payload, scope = envelope
    assert parse_member4_failure(payload, scope=scope)[1].configuration_evidence is None
    payload["diagnosis_context"].pop("configuration_evidence")
    assert parse_member4_failure(payload, scope=scope)[1].configuration_evidence is None


@pytest.mark.parametrize("defect", ["null-field", "extra", "wrong-run", "replacement", "provider-clearance"])
def test_invalid_evidence_rejected(envelope, defect):
    payload, scope = envelope
    raw = payload["diagnosis_context"]
    if defect == "null-field":
        raw["configuration_evidence"] = {"node_id": "private-node", "field_name": None}
    elif defect == "extra":
        raw["nodes"][0]["unexpected"] = True
    elif defect == "wrong-run":
        raw["execution_run_id"] = "different"
    elif defect == "replacement":
        raw["configuration_evidence"] = {
            "node_id": "private-node", "field_name": "outputFormat", "has_trusted_replacement": True,
        }
    else:
        raw["external_evidence"] = {"authorized": True}
    with pytest.raises(ValueError):
        parse_member4_failure(payload, scope=scope)


@pytest.mark.parametrize("code", ["CONFIG_ERROR", "MAPPING_ERROR", "UNKNOWN_ERROR", "unsupported-future-code"])
def test_coarse_codes_are_not_upgraded(envelope, code, definitions, requirements):
    payload, scope = envelope
    payload["failure_information"]["error_code"] = code
    payload["diagnosis_context"]["configuration_evidence"] = {
        "node_id": "private-node", "field_name": "outputFormat", "has_trusted_replacement": False,
    }
    failure, context = parse_member4_failure(payload, scope=scope)
    provider = FakeProvider(ProviderReply())
    result = DiagnosisRouter(definitions, provider).diagnose(failure, requirements, context=context)
    assert failure.error_code == (code if code != "unsupported-future-code" else "UNKNOWN_ERROR")
    assert not result.repairable and result.requires_human_intervention
    assert provider.requests == []


def test_private_text_and_provider_exception_do_not_reach_projection(failure, context, definitions, requirements):
    markers = ("audit-document-canary", "audit-provider-canary", "audit-credential-canary", "audit-exception-canary")

    class FailingProvider:
        def generate(self, request):
            self.request = request.model_dump_json()
            raise RuntimeError(markers[3])

    provider = FailingProvider()
    failure = failure.model_copy(update={"error_message": markers[1], "safe_diagnostic_evidence": (markers[0],)})
    node = replace(context.nodes[0], configuration={"body": markers[0], "apiKey": markers[2]})
    outcome = DiagnosisRouter(definitions, provider).diagnose_with_details(
        failure, requirements, context=replace(context, nodes=(node,))
    )
    assert all(marker not in provider.request and marker not in repr(outcome) for marker in markers)
    assert outcome.provider_issue is not None

    team = GraphDemo()
    RepairService(team.bindings()).run(team.scope, Request({"type": "http"}), "recover")
    history = project(StoredRecovery("record", replace(team.finished, explanation=" ".join(markers))), team.scope)
    assert all(marker not in history.model_dump_json() for marker in markers)


def test_receipt_requires_authority_identity_distinct_run_and_unchanged_original():
    scope = RecoveryScope(workflow_id="workflow", workflow_revision_id="original", execution_run_id="failed")
    graph = {"nodes": [], "edges": [], "metadata": {"requirements_baseline": {
        "baseline_id": "bl-0123456789abcdef", "baseline_digest": "a" * 64,
    }}}
    original = WorkflowSnapshot("workflow", "original", canonical(graph))
    candidate = WorkflowSnapshot("workflow", "candidate", canonical(graph))
    receipt = CandidateExecution(run_id="new-run", status="passed")
    record = RegisteredCandidateRun(scope, original, StructuralCandidateIdentity(
        "workflow", "candidate", fingerprint(graph)
    ), receipt, "authorized-owner", True)
    assert check_registered_candidate_run(scope, original, candidate, subject_id="authorized-owner") is None
    assert check_registered_candidate_run(scope, original, candidate, subject_id="authorized-owner", lookup=lambda *_: record) == receipt
    for changed in (replace(candidate, workflow_id="other"), replace(candidate, revision_id="other"),
                    replace(candidate, graph_json=canonical({**graph, "edges": [{}]}))):
        assert check_registered_candidate_run(scope, original, changed, subject_id="authorized-owner", lookup=lambda *_: record) is None
    assert check_registered_candidate_run(scope, original, candidate, subject_id="different-owner", lookup=lambda *_: record) is None
    unsafe = replace(record, side_effect_safe=False)
    assert check_registered_candidate_run(scope, original, candidate, subject_id="authorized-owner", lookup=lambda *_: unsafe) is None
    reused = replace(record, execution=receipt.model_copy(update={"run_id": "failed"}))
    assert check_registered_candidate_run(scope, original, candidate, subject_id="authorized-owner", lookup=lambda *_: reused) is None
    changed_original = replace(original, graph_json=canonical({**graph, "nodes": [{}]}))
    assert check_registered_candidate_run(scope, changed_original, candidate, subject_id="authorized-owner", lookup=lambda *_: record) is None
    for reference in (None, {"baseline_id": "other", "baseline_digest": "b" * 64}):
        changed_graph = deepcopy(graph)
        changed_graph["metadata"]["requirements_baseline"] = reference
        changed = replace(candidate, graph_json=canonical(changed_graph))
        registered = replace(record, candidate=replace(record.candidate, graph_digest=fingerprint(changed_graph)))
        assert check_registered_candidate_run(scope, original, changed, subject_id="authorized-owner", lookup=lambda *_: registered) is None
    verdict = VerificationResult(candidate_revision_id="candidate", structural_validation="passed",
                                 execution=receipt, required_failed_test_ids=("case",),
                                 required_regression_test_ids=("regression",))
    assert verdict.status == "not_run"


def test_failure_provenance_and_projection_are_separate(envelope):
    payload, scope = envelope
    data = payload["failure_information"]
    data.update(error_code="CONFIG_ERROR", error_message="raw exception marker",
                safe_diagnostic_evidence=["private document marker"], failed_test_ids=["producer-claim"])
    data["failed_node_id"] = payload["diagnosis_context"]["nodes"][0]["node_id"]
    context = payload["diagnosis_context"]
    context["nodes"][0]["configuration"] = {"apiKey": "synthetic-secret"}
    context["affected_connection_id"] = "unverified-edge"
    context["configuration_evidence"] = {"node_id": data["failed_node_id"], "field_name": "outputFormat"}
    receipt = RegisteredFailure(scope, "owner", data["failed_node_id"], "CONFIG_ERROR", "FAILED")
    assert check_registered_failure(payload, scope=scope, subject_id="owner", receipt=None) is None
    assert check_registered_failure(payload, scope=scope, subject_id="other", receipt=receipt) is None
    assert check_registered_failure(payload, scope=scope, subject_id="owner",
                                    receipt=replace(receipt, error_code="MAPPING_ERROR")) is None
    assert check_registered_failure(payload, scope=scope, subject_id="owner",
                                    receipt=replace(receipt, failed_node_id="different")) is None
    assert check_registered_failure(payload, scope=scope, subject_id="owner",
                                    receipt=replace(receipt, status="SUCCESS")) is None
    failure, diagnostic = check_registered_failure(payload, scope=scope, subject_id="owner", receipt=receipt)
    assert failure.error_message == "The recorded execution failed. Review the scoped execution record."
    assert failure.safe_diagnostic_evidence == failure.failed_test_ids == ()
    assert diagnostic.nodes[0].configuration == {}
    assert diagnostic.configuration_evidence is None and diagnostic.affected_connection_id is None


def test_candidate_verification_matches_definitions_and_actual_assertions():
    scope = RecoveryScope(workflow_id="wf", workflow_revision_id="original", execution_run_id="failed-run")
    ref = ("baseline", "a" * 64)
    graph = {"nodes": [], "edges": [], "metadata": {"requirements_baseline": {
        "baseline_id": ref[0], "baseline_digest": ref[1],
    }}}
    original = WorkflowSnapshot("wf", "original", canonical(graph))
    candidate = replace(original, revision_id="candidate")
    identity = StructuralCandidateIdentity("wf", "candidate", fingerprint(graph))
    execution = CandidateExecution(run_id="candidate-run", status="passed")
    run = RegisteredCandidateRun(scope, original, identity, execution, "owner", True)
    baseline = VerificationBaseline(**scope.model_dump(),
        failed_tests=(BaselineTest(test_id="f", definition_revision_id="df"),),
        regression_tests=(BaselineTest(test_id="r", definition_revision_id="dr"),))
    structure = StructuralEvidence(identity, "passed", 0, 0, ())
    definitions = {"f": ("b" * 64, frozenset({"shape"})), "r": ("c" * 64, frozenset({"equality"}))}
    failed = RegisteredAssertionRun("owner", scope, identity, ref, "candidate-run",
                                    "f", "df", "b" * 64, {"shape": True})
    regression = replace(failed, test_id="r", definition_revision_id="dr", definition_digest="c" * 64,
                         assertions={"equality": True})

    def verify(*rows, candidate_run=run, supplied_baseline=ref):
        return check_registered_verification(candidate_run, original, candidate, baseline, structure,
                                             subject_id="owner", baseline_reference=supplied_baseline,
                                             definitions=definitions, receipts=rows)

    assert verify().status == "not_run"
    assert verify(failed).status == "not_run"
    assert verify(failed, regression).status == "passed"
    assert verify(failed, replace(regression, assertions={"equality": False})).status == "failed"
    assert verify(failed, regression, supplied_baseline=("other", ref[1])) is None
    assert verify(failed, regression, candidate_run=replace(run, side_effect_safe=False)) is None
    assert verify(failed, failed) is None
    for defect in (
        {"subject_id": "other"}, {"candidate_run_id": "failed-run"},
        {"definition_revision_id": "superseded"}, {"definition_digest": "e" * 64},
        {"baseline_reference": ("other", ref[1])}, {"assertions": {}}, {"assertions": {"equality": 1}},
    ):
        assert verify(failed, replace(regression, **defect)) is None


def test_structural_bridge_refuses_mismatched_or_mutated_evidence():
    from types import SimpleNamespace

    from app.services.repair.structural import Member5StructuralValidation

    graph = {"nodes": [{"id": "in"}], "edges": []}
    snapshot = WorkflowSnapshot("wf", "rev", canonical(graph))
    identity = StructuralCandidateIdentity("wf", "rev", fingerprint(graph))

    class Validator:
        called = False
        mutate = False

        def validate(self, nodes, edges, workflow_id):
            self.called = True
            if self.mutate:
                nodes[0]["id"] = "other"
            return SimpleNamespace(workflow_id=workflow_id, total_nodes=len(nodes),
                                   total_connections=len(edges), errors=[], is_valid=True)

    validator = Validator()
    bridge = Member5StructuralValidation(validator)
    assert bridge.inspect_candidate(snapshot, expected=replace(identity, revision_id="stale")) is None
    assert not validator.called
    assert bridge.inspect_candidate(snapshot, expected=identity).status == "passed"
    validator.mutate = True
    assert bridge.inspect_candidate(snapshot, expected=identity) is None
    assert snapshot.graph_json == canonical(graph)

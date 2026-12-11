"""Exercise published M4/M5/M6 code with controlled, read-only evidence sources."""

from copy import deepcopy
from dataclasses import dataclass, replace
from types import SimpleNamespace

import pytest

from app.schemas.repair import CandidateExecution, VerificationStatus
from app.schemas.testing import TestCaseSchema as Member5TestCase, TypedOutputAssertion
from app.services.member4_execution_adapter import _input_digest
from app.services.official_plan_assembly import analyze_offline, generate_verified_plan
from app.services.repair.consumer_adapter import RegisteredCandidateRun
from app.services.repair.graph_policy import canonical, fingerprint
from app.services.repair.receipt_verification import (
    ImmutableTestDefinition,
    ReceiptBackedRecoveryVerification,
    RegisteredVerificationBaseline,
    TerminalReceiptAssertions,
)
from app.services.repair.recovery_contracts import BaselineTest, RecoveryScope, VerificationBaseline
from app.services.repair.service import WorkflowSnapshot
from app.services.repair.structural import StructuralCandidateIdentity
from app.services.testing.definition_digest import compute_test_definition_digest

from tests.test_official_plan_assembly import ECHO


@dataclass(frozen=True)
class ControlledReceipt:
    execution_id: str
    workflow_revision_id: str
    input_digest: str
    output_result: dict | None
    owner_id: str = "owner"
    workflow_id: str = "workflow"
    idempotency_key: str = "fixture-request"
    status: str = "SUCCESS"
    error_message: str | None = None
    error_code: str | None = None
    failed_node_id: str | None = None
    node_logs: tuple = ()

    @property
    def metrics(self) -> dict:
        return {"total_duration_ms": 0.0}


class ControlledReaders:
    def __init__(self, baseline, candidate, receipts):
        self.baseline = baseline
        self.candidate = candidate
        self.receipts = {receipt.execution_id: receipt for receipt in receipts}

    def get_authorized_receipt(self, principal, execution_id):
        return self.receipts.get(execution_id)

    def get_baseline(self, principal, scope):
        return self.baseline

    def get_candidate_run(self, principal, scope, candidate_revision_id):
        return self.candidate


def make_definition(test_id, target, expected):
    reference = BaselineTest(test_id=test_id, definition_revision_id=f"definition-{test_id}")
    case = Member5TestCase(
        test_case_id=test_id,
        name=test_id,
        description="Immutable controlled echo test",
        category="normal",
        sample_input={"text": "echo"},
        expected_behavior="Preserve the approved output",
        criterion_id=f"criterion-{test_id}",
        generation_source="structured_requirement",
        typed_assertions=[
            TypedOutputAssertion(assertion_type="exact_value", target_field=target, expected_value=expected),
        ],
    )
    return ImmutableTestDefinition(reference, compute_test_definition_digest(case), case)


@pytest.fixture
def setup():
    plan = analyze_offline(ECHO)
    graph = generate_verified_plan(plan.model_dump(mode="json"), authorized_plan=plan).model_dump(mode="json")
    baseline_reference = graph.pop("requirements_baseline")
    graph["metadata"] = {"requirements_baseline": baseline_reference}
    original = WorkflowSnapshot("workflow", "original", canonical(graph))
    candidate_graph = deepcopy(graph)
    candidate_graph["nodes"][1]["position"]["x"] += 10
    candidate = WorkflowSnapshot("workflow", "candidate", canonical(candidate_graph))
    identity = StructuralCandidateIdentity("workflow", "candidate", fingerprint(candidate_graph))
    scope = RecoveryScope(workflow_id="workflow", workflow_revision_id="original", execution_run_id="original-run")
    run = CandidateExecution(run_id="candidate-run", status="passed")
    record = RegisteredCandidateRun(scope, original, identity, run, "owner", True)
    failed = make_definition("failed", "text", "echo")
    regression = make_definition("regression", "format", "plain")
    baseline = VerificationBaseline(
        **scope.model_dump(), failed_tests=(failed.reference,), regression_tests=(regression.reference,),
    )
    registered = RegisteredVerificationBaseline(
        "owner", baseline, (baseline_reference["baseline_id"], baseline_reference["baseline_digest"]),
        (failed, regression),
    )
    digest = _input_digest(failed.case.sample_input)
    receipts = (
        ControlledReceipt("original-run", "original", digest, {"text": "wrong", "format": "plain"}),
        ControlledReceipt("candidate-run", "candidate", digest, {"text": "echo", "format": "plain"}),
    )
    readers = ControlledReaders(registered, record, receipts)
    principal = SimpleNamespace(principal_id="owner", is_authenticated=True)
    assertions = TerminalReceiptAssertions(readers, evidence_source="injected_fixture")
    verifier = ReceiptBackedRecoveryVerification(principal, readers, assertions)
    return SimpleNamespace(
        baseline=baseline, scope=scope, readers=readers, candidate=candidate, verifier=verifier,
        principal=principal, assertions=assertions, failed=failed, regression=regression,
    )


def test_repaired_failed_assertion_and_passing_regression_use_actual_outcomes(setup):
    assert setup.verifier.get_baseline("workflow", "original", "original-run") == setup.baseline
    evidence = setup.verifier.verify(setup.candidate, setup.baseline)
    assert evidence.result.status is VerificationStatus.PASSED
    assert evidence.result.candidate_revision_id == "candidate"
    assert evidence.result.execution.run_id == "candidate-run"
    assert [(test.test_id, test.status) for test in evidence.result.failed_test_reruns] == [
        ("failed", VerificationStatus.PASSED),
    ]
    assert [(test.test_id, test.status) for test in evidence.result.regression_test_reruns] == [
        ("regression", VerificationStatus.PASSED),
    ]


def test_ordinary_receipt_evaluation_needs_no_recovery_or_execution_methods(setup):
    lookup = SimpleNamespace(get_authorized_receipt=setup.readers.get_authorized_receipt)
    reader = TerminalReceiptAssertions(lookup, evidence_source="injected_fixture")
    result = reader.evaluate(setup.principal, setup.scope, setup.regression)
    assert result.passed and result.evidence_source == "injected_fixture"
    assert result.scope == setup.scope and result.definition_digest == setup.regression.digest
    original_failure = reader.evaluate(setup.principal, setup.scope, setup.failed)
    assert original_failure.assertions == (("assertion-1", False),)
    assert reader.evaluate(SimpleNamespace(principal_id="other", is_authenticated=True),
                           setup.scope, setup.regression) is None


@pytest.mark.parametrize(("output", "group"), [
    ({"text": "incorrect", "format": "plain"}, "failed_test_reruns"),
    ({"text": "echo", "format": "different"}, "regression_test_reruns"),
])
def test_actual_candidate_output_can_fail_either_group(setup, output, group):
    receipt = setup.readers.receipts["candidate-run"]
    setup.readers.receipts["candidate-run"] = replace(receipt, output_result=output)
    result = setup.verifier.verify(setup.candidate, setup.baseline).result
    assert result.status is VerificationStatus.FAILED
    assert getattr(result, group)[0].status is VerificationStatus.FAILED


@pytest.mark.parametrize("defect", [
    "missing-failed-rerun", "incomplete-regression", "changed-definition-digest",
    "different-workflow", "different-revision", "reused-original-run", "wrong-graph-digest",
    "missing-receipt", "nonterminal-receipt", "different-subject", "unsafe-candidate",
    "different-baseline", "forged-complete-baseline", "mismatched-input", "unauthenticated",
    "changed-definition-revision", "missing-output", "disagreeing-terminal-status",
])
def test_incomplete_or_mismatched_evidence_cannot_verify(setup, defect):
    readers = setup.readers
    baseline, candidate = setup.baseline, setup.candidate
    receipt = readers.receipts["candidate-run"]
    if defect in {"missing-failed-rerun", "incomplete-regression"}:
        available = setup.regression if defect == "missing-failed-rerun" else setup.failed
        readers.baseline = replace(readers.baseline, definitions=(available,))
    elif defect == "changed-definition-digest":
        altered = setup.failed.case.model_copy(deep=True)
        altered.typed_assertions[0].expected_value = "wrong"
        readers.baseline = replace(readers.baseline, definitions=(
            replace(setup.failed, case=altered), setup.regression,
        ))
    elif defect == "changed-definition-revision":
        ref = setup.failed.reference.model_copy(update={"definition_revision_id": "different"})
        readers.baseline = replace(readers.baseline, definitions=(
            replace(setup.failed, reference=ref), setup.regression,
        ))
    elif defect == "different-workflow":
        readers.receipts["candidate-run"] = replace(receipt, workflow_id="other")
    elif defect == "different-revision":
        readers.receipts["candidate-run"] = replace(receipt, workflow_revision_id="other")
    elif defect == "reused-original-run":
        readers.candidate = replace(readers.candidate, execution=CandidateExecution(
            run_id="original-run", status="passed",
        ))
    elif defect == "wrong-graph-digest":
        readers.candidate = replace(readers.candidate, candidate=replace(readers.candidate.candidate,
                                                                        graph_digest="0" * 64))
    elif defect == "missing-receipt":
        del readers.receipts["candidate-run"]
    elif defect == "nonterminal-receipt":
        readers.receipts["candidate-run"] = replace(receipt, status="RUNNING")
    elif defect == "different-subject":
        readers.receipts["candidate-run"] = replace(receipt, owner_id="other")
    elif defect == "unsafe-candidate":
        readers.candidate = replace(readers.candidate, side_effect_safe=False)
    elif defect == "different-baseline":
        readers.baseline = replace(readers.baseline, requirements_reference=("not-original", "a" * 64))
    elif defect == "forged-complete-baseline":
        baseline = baseline.model_copy(update={"regression_tests": ()})
    elif defect == "mismatched-input":
        readers.receipts["candidate-run"] = replace(receipt, input_digest=_input_digest({"text": "other"}))
    elif defect == "unauthenticated":
        setup.principal.is_authenticated = False
    elif defect == "missing-output":
        readers.receipts["candidate-run"] = replace(receipt, output_result=None)
    elif defect == "disagreeing-terminal-status":
        readers.receipts["candidate-run"] = replace(receipt, status="FAILED")
    assert setup.verifier.verify(candidate, baseline) is None


def test_multiple_assertions_share_the_exact_receipt_input(setup):
    case = setup.failed.case.model_copy(deep=True)
    case.typed_assertions.append(TypedOutputAssertion(
        assertion_type="exact_value", target_field="format", expected_value="plain",
    ))
    definition = replace(setup.failed, case=case, digest=compute_test_definition_digest(case))
    setup.readers.baseline = replace(setup.readers.baseline, definitions=(definition, setup.regression))
    candidate_scope = RecoveryScope(
        workflow_id="workflow", workflow_revision_id="candidate", execution_run_id="candidate-run",
    )

    original = setup.assertions.evaluate(setup.principal, setup.scope, definition)
    candidate = setup.assertions.evaluate(setup.principal, candidate_scope, definition)
    assert original.assertions == (("assertion-1", False), ("assertion-2", True))
    assert candidate.assertions == (("assertion-1", True), ("assertion-2", True))
    assert setup.verifier.verify(setup.candidate, setup.baseline).result.status is VerificationStatus.PASSED


def test_multi_input_baseline_needs_case_specific_receipts(setup):
    case = setup.regression.case.model_copy(update={"sample_input": {"text": "different input"}})
    definition = replace(setup.regression, case=case, digest=compute_test_definition_digest(case))
    setup.readers.baseline = replace(setup.readers.baseline, definitions=(setup.failed, definition))
    candidate_scope = RecoveryScope(
        workflow_id="workflow", workflow_revision_id="candidate", execution_run_id="candidate-run",
    )

    assert setup.assertions.evaluate(setup.principal, candidate_scope, definition) is None
    assert setup.verifier.verify(setup.candidate, setup.baseline) is None

    alternate = replace(
        setup.readers.receipts["candidate-run"],
        execution_id="another-run",
        input_digest=_input_digest(case.sample_input),
    )
    setup.readers.receipts[alternate.execution_id] = alternate
    assert setup.verifier.verify(setup.candidate, setup.baseline) is None

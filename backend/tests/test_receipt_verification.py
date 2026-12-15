"""Exercise published M4/M5/M6 code with controlled, read-only evidence sources."""

from copy import deepcopy
from dataclasses import dataclass, replace
from types import SimpleNamespace

import pytest

from app.schemas.repair import CandidateExecution, VerificationStatus
from app.schemas.testing import TestCaseSchema as Member5TestCase, TypedOutputAssertion
from app.services.member4_execution_adapter import RegisteredClaimProvenance, _input_digest
from app.services.official_plan_assembly import analyze_offline, generate_verified_plan
from app.services.repair.consumer_adapter import RegisteredCandidateRun
from app.services.repair.graph_policy import canonical, fingerprint, read_graph
from app.services.repair.receipt_verification import (
    ImmutableTestDefinition,
    ReceiptBackedRecoveryVerification,
    RegisteredVerificationBaseline,
    RegisteredCaseExecution,
    TerminalReceiptAssertions,
)
from app.services.repair.recovery_contracts import BaselineTest, RecoveryScope, VerificationBaseline
from app.services.repair.service import WorkflowSnapshot
from app.services.repair.structural import StructuralCandidateIdentity
from app.services.testing.definition_digest import compute_test_definition_digest
from app.services.testing.registered_case_registry import RegisteredTestCaseLookup
from app.services.reliability.orchestration import ReliabilityOrchestrator, AssertionPersistenceAcknowledgment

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
    is_trusted: bool = True
    case_id: str | None = None
    definition_revision_id: str | None = None
    definition_digest: str | None = None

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

    def get_registered_case_provenance(self, principal, execution_id):
        receipt = self.receipts.get(execution_id)
        if receipt is None or receipt.case_id is None:
            return None
        if principal.principal_id != receipt.owner_id:
            raise PermissionError("Execution receipt access denied.")
        baseline_id, baseline_digest = self.baseline.requirements_reference
        return RegisteredClaimProvenance(
            claim_id=f"claim-{receipt.execution_id}",
            execution_id=receipt.execution_id,
            owner_id=receipt.owner_id,
            workflow_id=receipt.workflow_id,
            workflow_revision_id=receipt.workflow_revision_id,
            baseline_id=baseline_id,
            baseline_digest=baseline_digest,
            case_id=receipt.case_id,
            definition_revision_id=receipt.definition_revision_id,
            definition_digest=receipt.definition_digest,
            input_digest=receipt.input_digest,
            idempotency_key=receipt.idempotency_key,
        )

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
        ControlledReceipt("original-run", "original", digest, {"text": "wrong", "format": "plain"},
                          case_id=failed.case.test_case_id,
                          definition_revision_id=failed.reference.definition_revision_id,
                          definition_digest=failed.digest),
        ControlledReceipt("candidate-run", "candidate", digest, {"text": "echo", "format": "plain"},
                          case_id=failed.case.test_case_id,
                          definition_revision_id=failed.reference.definition_revision_id,
                          definition_digest=failed.digest),
    )
    readers = ControlledReaders(registered, record, receipts)
    principal = SimpleNamespace(principal_id="owner", is_authenticated=True)
    assertions = TerminalReceiptAssertions(readers, evidence_source="injected_fixture")
    # Two cases require independently associated, case-bound original and rerun receipts.
    original_second = replace(receipts[0], execution_id="original-regression",
        case_id=regression.case.test_case_id,
        definition_revision_id=regression.reference.definition_revision_id,
        definition_digest=regression.digest)
    candidate_second = replace(receipts[1], execution_id="candidate-regression",
        case_id=regression.case.test_case_id,
        definition_revision_id=regression.reference.definition_revision_id,
        definition_digest=regression.digest)
    readers.receipts.update({r.execution_id: r for r in (original_second, candidate_second)})
    second_scope = scope.model_copy(update={"execution_run_id": original_second.execution_id})
    second_run = replace(record, original_scope=second_scope,
        execution=CandidateExecution(run_id=candidate_second.execution_id, status="passed"))
    cases = {definition.reference: RegisteredCaseExecution(
        scope, definition.reference, definition.digest, registered.requirements_reference,
        fingerprint(read_graph(original)), case_run)
        for definition, case_run in ((failed, record), (regression, second_run))}
    verifier = ReceiptBackedRecoveryVerification(principal, readers, assertions,
        case_runs=SimpleNamespace(get_case_runs=lambda *_: cases))
    return SimpleNamespace(
        baseline=baseline, scope=scope, readers=readers, candidate=candidate, verifier=verifier,
        principal=principal, assertions=assertions, failed=failed, regression=regression, cases=cases,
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


def test_registered_case_lookup_requires_authoritative_scope_and_immutable_digests(setup):
    lookup = RegisteredTestCaseLookup(setup.readers)
    definition = setup.failed
    baseline_id, baseline_digest = setup.readers.baseline.requirements_reference
    input_digest = _input_digest(definition.case.sample_input)
    found = lookup.get_registered_case(
        setup.principal, setup.scope, baseline_id=baseline_id, baseline_digest=baseline_digest,
        case_id=definition.case.test_case_id, definition_digest=definition.digest, input_digest=input_digest,
    )
    assert found is not None
    assert found.input_payload == definition.case.sample_input
    assert found.typed_assertions == tuple(definition.case.typed_assertions)
    found.input_payload["mutated"] = True
    assert "mutated" not in definition.case.sample_input
    for field, value in (("case_id", "unknown"), ("baseline_digest", "wrong"),
                         ("definition_digest", "wrong"), ("input_digest", "wrong")):
        kwargs = dict(baseline_id=baseline_id, baseline_digest=baseline_digest,
                      case_id=definition.case.test_case_id, definition_digest=definition.digest,
                      input_digest=input_digest)
        kwargs[field] = value
        assert lookup.get_registered_case(setup.principal, setup.scope, **kwargs) is None
    assert lookup.get_registered_case(SimpleNamespace(principal_id="other", is_authenticated=True), setup.scope,
                                      baseline_id=baseline_id, baseline_digest=baseline_digest,
                                      case_id=definition.case.test_case_id, definition_digest=definition.digest,
                                      input_digest=input_digest) is None


def test_registered_case_resolver_returns_authoritative_input_without_client_digest(setup):
    lookup = RegisteredTestCaseLookup(setup.readers)
    definition = setup.failed
    baseline_id, baseline_digest = setup.readers.baseline.requirements_reference
    resolved = lookup.resolve_registered_case(
        setup.principal, setup.scope, baseline_id=baseline_id, baseline_digest=baseline_digest,
        case_id=definition.case.test_case_id, definition_digest=definition.digest,
    )
    assert resolved is not None
    assert resolved.input_digest == _input_digest(resolved.input_payload)
    assert lookup.resolve_registered_case(
        setup.principal, setup.scope, baseline_id=baseline_id, baseline_digest=baseline_digest,
        case_id=definition.case.test_case_id, definition_digest="wrong",
    ) is None


def test_orchestrator_projects_authoritative_not_run_scenarios_and_evaluates_receipts(setup):
    service = ReliabilityOrchestrator(setup.readers, assertions=setup.assertions)
    scenarios = service.scenarios(setup.principal, setup.scope)
    assert scenarios is not None and len(scenarios) == 2
    assert all(scenario.status == "NOT_RUN" for scenario in scenarios)
    definition = setup.failed
    baseline_id, baseline_digest = setup.readers.baseline.requirements_reference
    assert service.evaluate_case(setup.principal, setup.scope, baseline_id=baseline_id,
        baseline_digest=baseline_digest, case_id=definition.case.test_case_id,
        definition_digest=definition.digest, execution_id="original-run") == (("assertion-1", False),)
    assert service.scenarios(SimpleNamespace(principal_id="other", is_authenticated=True), setup.scope) is None


def test_durable_orchestration_requires_explicit_store_acknowledgement(setup):
    class Store:
        def __init__(self, accepted): self.accepted = accepted
        def persist(self, principal, context, execution_id, outcomes):
            if self.accepted is not True: return self.accepted
            return AssertionPersistenceAcknowledgment(principal.principal_id, context.workflow_id,
                context.workflow_revision_id, context.baseline_id, context.baseline_digest,
                context.case_id, context.definition_digest, context.input_digest, execution_id, outcomes, True)
    definition = setup.failed
    baseline_id, baseline_digest = setup.readers.baseline.requirements_reference
    kwargs = dict(baseline_id=baseline_id, baseline_digest=baseline_digest,
                  case_id=definition.case.test_case_id, definition_digest=definition.digest,
                  execution_id="original-run")
    assert ReliabilityOrchestrator(setup.readers, assertions=setup.assertions).durable_evaluate_case(setup.principal, setup.scope, **kwargs) is None
    assert ReliabilityOrchestrator(setup.readers, assertions=setup.assertions, store=Store(False)).durable_evaluate_case(setup.principal, setup.scope, **kwargs) is None
    assert ReliabilityOrchestrator(setup.readers, assertions=setup.assertions, store=Store(True)).durable_evaluate_case(setup.principal, setup.scope, **kwargs) == (("assertion-1", False),)


@pytest.mark.parametrize(("output", "group"), [
    ({"text": "incorrect", "format": "plain"}, "failed_test_reruns"),
    ({"text": "echo", "format": "different"}, "regression_test_reruns"),
])
def test_actual_candidate_output_can_fail_either_group(setup, output, group):
    run_id = "candidate-run" if group == "failed_test_reruns" else "candidate-regression"
    receipt = setup.readers.receipts[run_id]
    setup.readers.receipts[run_id] = replace(receipt, output_result=output)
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
    # Bind both receipts and the registered case association to the changed definition.
    for run_id in ("original-run", "candidate-run"):
        setup.readers.receipts[run_id] = replace(setup.readers.receipts[run_id], definition_digest=definition.digest)
    setup.cases[definition.reference] = replace(setup.cases[definition.reference], definition_digest=definition.digest)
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


@pytest.mark.parametrize("defect", [
    None, "missing", "missing-receipt", "wrong-input", "wrong-definition", "wrong-graph",
    "failed-output", "wrong-owner", "wrong-revision", "wrong-baseline", "reused-receipt",
])
def test_distinct_inputs_require_case_specific_receipts(setup, defect):
    from app.services.repair.receipt_verification import RegisteredCaseExecution

    readers = setup.readers
    record = readers.candidate
    case = setup.regression.case.model_copy(update={"sample_input": {"text": "\u0d2e\u0d32\u0d2f\u0d3e\u0d33\u0d02 \U0001f680", "options": [None, True, 1, 2.5, ""]}})
    regression = replace(setup.regression, case=case, digest=compute_test_definition_digest(case))
    readers.baseline = replace(readers.baseline, definitions=(setup.failed, regression))
    digest = _input_digest(case.sample_input)
    scope = setup.scope.model_copy(update={"execution_run_id": "original-second"})
    second = replace(record, original_scope=scope, execution=CandidateExecution(run_id="candidate-second", status="passed"))
    readers.receipts["original-second"] = ControlledReceipt("original-second", "original", digest, {"format": "plain"},
        case_id=regression.case.test_case_id,
        definition_revision_id=regression.reference.definition_revision_id,
        definition_digest=regression.digest)
    readers.receipts["candidate-second"] = ControlledReceipt(
        "candidate-second", "candidate",
        readers.receipts["candidate-run"].input_digest if defect == "wrong-input" else digest,
        {"format": "incorrect" if defect == "failed-output" else "plain"},
        case_id=regression.case.test_case_id,
        definition_revision_id=regression.reference.definition_revision_id,
        definition_digest=regression.digest,
    )
    original_digest = fingerprint(read_graph(record.original))
    cases = {
        definition.reference: RegisteredCaseExecution(
            setup.scope, definition.reference, definition.digest, readers.baseline.requirements_reference,
            original_digest, run,
        )
        for definition, run in ((setup.failed, record), (regression, second))
    }
    if defect == "missing":
        del cases[regression.reference]
    if defect == "wrong-definition":
        cases[regression.reference] = replace(cases[regression.reference], definition_digest=setup.failed.digest)
    if defect == "wrong-graph":
        cases[regression.reference] = replace(cases[regression.reference], original_graph_digest="0" * 64)
    if defect == "missing-receipt":
        del readers.receipts["candidate-second"]
    if defect == "wrong-owner":
        receipt = readers.receipts["candidate-second"]
        readers.receipts["candidate-second"] = replace(receipt, owner_id="other")
    if defect == "wrong-revision":
        receipt = readers.receipts["candidate-second"]
        readers.receipts["candidate-second"] = replace(receipt, workflow_revision_id="other")
    if defect == "wrong-baseline":
        association = cases[regression.reference]
        cases[regression.reference] = replace(association, requirements_reference=("other", "0" * 64))
    if defect == "reused-receipt":
        cases[regression.reference] = replace(cases[regression.reference], run=record)
    verifier = ReceiptBackedRecoveryVerification(
        setup.principal, readers, setup.assertions, case_runs=SimpleNamespace(get_case_runs=lambda *_: cases),
    )
    evidence = verifier.verify(setup.candidate, setup.baseline)
    if defect is None:
        assert evidence.result.status == VerificationStatus.PASSED
    elif defect == "failed-output":
        assert evidence.result.status == VerificationStatus.FAILED
    else:
        assert evidence is None


@pytest.mark.parametrize("defect", [None, "subject", "graph", "run", "input", "unsafe"])
def test_isolated_candidate_consumer_checks_registration_and_terminal_result(setup, defect):
    import asyncio

    from app.services.repair.candidate_execution import CandidateRegistration, IsolatedCandidateConsumer
    from app.services.repair.graph_policy import read_graph

    record = setup.readers.candidate
    registration = CandidateRegistration(
        setup.scope, "other" if defect == "subject" else "owner", record.original,
        "0" * 64 if defect == "graph" else fingerprint(read_graph(record.original)),
        record.candidate, setup.readers.baseline.requirements_reference,
    )
    calls = []

    def gate(graph):
        if defect == "unsafe":
            raise ValueError("Side effects forbidden")

    async def runner(**request):
        calls.append(request)
        return SimpleNamespace(
            run_id=setup.scope.execution_run_id if defect == "run" else "fresh-run",
            workflow_id=request["workflow_id"], candidate_revision_id=request["candidate_revision_id"],
            input_digest="wrong" if defect == "input" else _input_digest(request["inputs"]), status="SUCCESS",
        )

    consumer = IsolatedCandidateConsumer(lambda *_: registration, gate, runner)
    request = consumer.execute(setup.principal, setup.scope, setup.candidate, {"text": "echo"})
    if defect is None:
        assert asyncio.run(request).run_id == "fresh-run"
    else:
        with pytest.raises((PermissionError, ValueError)):
            asyncio.run(request)
    assert bool(calls) == (defect in (None, "run", "input"))


def test_wrong_receipt_is_rejected_before_persistence(setup):
    from unittest.mock import Mock
    calls = []
    evaluator = Mock(wraps=setup.assertions._evaluator.evaluate)
    setup.assertions._evaluator.evaluate = evaluator
    class Store:
        def persist(self, *args):
            calls.append(args)
            return True
    definition = setup.failed
    baseline_id, baseline_digest = setup.readers.baseline.requirements_reference
    service = ReliabilityOrchestrator(setup.readers, assertions=setup.assertions, store=Store())
    assert service.durable_evaluate_case(setup.principal, setup.scope, baseline_id=baseline_id,
        baseline_digest=baseline_digest, case_id=definition.case.test_case_id,
        definition_digest=definition.digest, execution_id="another-run") is None
    assert calls == []
    assert evaluator.call_count == 0


@pytest.mark.parametrize("defect", [None, "principal_id", "workflow_id", "workflow_revision_id",
    "baseline_id", "baseline_digest", "case_id", "definition_digest", "input_digest",
    "execution_id", "outcomes", "missing", "boolean", "rejected", "exception", "untrusted", "unavailable"])
def test_durable_acknowledgment_binds_every_evidence_field(setup, defect):
    calls = []
    class Store:
        def persist(self, principal, context, execution_id, outcomes):
            calls.append(execution_id)
            ack = AssertionPersistenceAcknowledgment(principal.principal_id, context.workflow_id,
                context.workflow_revision_id, context.baseline_id, context.baseline_digest,
                context.case_id, context.definition_digest, context.input_digest, execution_id, outcomes, True)
            if defect == "exception": raise RuntimeError("store unavailable")
            if defect == "missing": return None
            if defect == "boolean": return True
            if defect == "rejected": return replace(ack, accepted=False)
            if defect == "outcomes": return replace(ack, outcomes=(("assertion-1", True),))
            if defect in {"principal_id", "workflow_id", "workflow_revision_id", "baseline_id", "baseline_digest",
                          "case_id", "definition_digest", "input_digest", "execution_id"}:
                return replace(ack, **{defect: "different"})
            return ack
    if defect == "untrusted":
        setup.readers.receipts["original-run"] = replace(setup.readers.receipts["original-run"], is_trusted=False)
    if defect == "unavailable":
        del setup.readers.receipts["original-run"]
    baseline_id, baseline_digest = setup.readers.baseline.requirements_reference
    result = ReliabilityOrchestrator(setup.readers, assertions=setup.assertions, store=Store()).durable_evaluate_case(
        setup.principal, setup.scope, baseline_id=baseline_id, baseline_digest=baseline_digest,
        case_id=setup.failed.case.test_case_id, definition_digest=setup.failed.digest, execution_id="original-run")
    assert result == (("assertion-1", False),) if defect is None else result is None
    if defect in {"untrusted", "unavailable"}: assert calls == []


def test_export_registered_scenarios_for_frontend(setup, client, monkeypatch):
    """Serialize the authorized route using the real registry and controlled baseline."""
    import os
    from pathlib import Path
    from app.main import app
    from tests.conftest import make_test_principal

    workflow = client.post('/api/v1/workflows', json={
        'name': 'Contract fixture', 'nodes': [{'id': 'input'}], 'edges': []
    }).json()
    setup.readers.baseline = replace(setup.readers.baseline, subject_id=make_test_principal().principal_id,
        baseline=setup.readers.baseline.baseline.model_copy(update={'workflow_id': workflow['id'],
            'workflow_revision_id': workflow['active_revision_id']}))
    from app.services.reliability.revision_scenarios import RevisionScenarioService
    class Baselines:
        def read_revision_baseline(self, principal, **kwargs):
            return setup.readers.baseline.requirements_reference
    class Definitions:
        def read_registered_definitions(self, principal, **kwargs):
            return setup.readers.baseline.definitions
    monkeypatch.setattr(app.state, 'revision_scenario_service',
                        RevisionScenarioService(Baselines(), Definitions()), raising=False)
    response = client.post(f"/api/v1/workflows/{workflow['id']}/reliability/scenarios",
        json={'workflow_revision_id': workflow['active_revision_id']})
    assert response.status_code == 200
    data = response.json()
    assert data['total_scenarios'] == 2
    items = [item for group in data['scenarios_by_category'].values() for item in group]
    assert len(items) == len({item['scenario_id'] for item in items}) == 2
    assert {item['scenario_id'] for item in items} == {'failed', 'regression'}
    assert all(item['case_id'] == item['scenario_id'] and item['status'] == 'NOT_RUN' for item in items)
    assert {item['definition_digest'] for item in items} == {setup.failed.digest, setup.regression.digest}
    assert all(item['input_digest'] == _input_digest(item['sample_input']) for item in items)
    output = os.environ.get('MEMBER5_SCENARIO_RESPONSE_FILE')
    if output:
        Path(output).write_bytes(response.content)


@pytest.mark.parametrize("defect", ["ordinary_unbound", "historical_unbound", "missing_case", "missing_definition", "wrong_case", "wrong_definition", "wrong_definition_revision", "missing_definition_revision"])
def test_registered_orchestration_rejects_unbound_or_wrong_receipt_before_store(setup, defect):
    from unittest.mock import Mock
    evaluator = Mock(wraps=setup.assertions._evaluator.evaluate)
    setup.assertions._evaluator.evaluate = evaluator
    calls = []
    class Store:
        def persist(self, *args):
            calls.append(args)
            return True
    receipt = setup.readers.receipts["original-run"]
    changes = {"ordinary_unbound": {"case_id": None, "definition_revision_id": None, "definition_digest": None},
               "historical_unbound": {"case_id": None, "definition_revision_id": None, "definition_digest": None},
               "missing_case": {"case_id": None}, "missing_definition": {"definition_digest": None},
               "wrong_case": {"case_id": "other"}, "wrong_definition": {"definition_digest": "0" * 64},
               "wrong_definition_revision": {"definition_revision_id": "revision-other"},
               "missing_definition_revision": {"definition_revision_id": None}}
    setup.readers.receipts["original-run"] = replace(receipt, **changes[defect])
    baseline_id, baseline_digest = setup.readers.baseline.requirements_reference
    service = ReliabilityOrchestrator(setup.readers, assertions=setup.assertions, store=Store())
    assert service.durable_evaluate_case(setup.principal, setup.scope, baseline_id=baseline_id,
        baseline_digest=baseline_digest, case_id=setup.failed.case.test_case_id,
        definition_digest=setup.failed.digest, execution_id="original-run") is None
    assert calls == []
    assert evaluator.call_count == 0



@pytest.mark.parametrize("bad", [None, "", "A" * 64, "a" * 63, "a" * 65, "g" * 64, "a" * 64 + "\n"])
@pytest.mark.parametrize("field", ["baseline_digest", "definition_digest", "input_digest"])
def test_registered_lookup_rejects_noncanonical_caller_digests(setup, field, bad):
    baseline_id, baseline_digest = setup.readers.baseline.requirements_reference
    kwargs = dict(baseline_id=baseline_id, baseline_digest=baseline_digest,
                  case_id=setup.failed.case.test_case_id, definition_digest=setup.failed.digest,
                  input_digest=_input_digest(setup.failed.case.sample_input))
    kwargs[field] = bad
    assert RegisteredTestCaseLookup(setup.readers).get_registered_case(setup.principal, setup.scope, **kwargs) is None


@pytest.mark.parametrize("bad", [None, "", "A" * 64, "a" * 63, "a" * 65, "g" * 64, "a" * 64 + "\n"])
@pytest.mark.parametrize("field", ["baseline", "definition"])
def test_registered_lookup_rejects_noncanonical_provider_digests(setup, field, bad):
    baseline_id, baseline_digest = setup.readers.baseline.requirements_reference
    supplied_definition = setup.failed.digest
    if field == "baseline":
        baseline_digest = bad
        setup.readers.baseline = replace(setup.readers.baseline, requirements_reference=(baseline_id, bad))
    else:
        supplied_definition = bad
        altered = replace(setup.failed, digest=bad)
        setup.readers.baseline = replace(setup.readers.baseline, definitions=(altered, setup.regression))
    assert RegisteredTestCaseLookup(setup.readers).resolve_registered_case(setup.principal, setup.scope,
        baseline_id=baseline_id, baseline_digest=baseline_digest, case_id=setup.failed.case.test_case_id,
        definition_digest=supplied_definition) is None


class _CountingFlippingReaders:
    """Return SUCCESS on the first read and a substituted FAILED receipt later."""

    def __init__(self, inner):
        self._inner = inner
        self.reads = {}

    def get_authorized_receipt(self, principal, execution_id):
        count = self.reads.get(execution_id, 0) + 1
        self.reads[execution_id] = count
        receipt = self._inner.get_authorized_receipt(principal, execution_id)
        if receipt is None:
            return None
        if execution_id == "candidate-run" and count > 1:
            return replace(
                receipt,
                status="FAILED",
                output_result={"text": "substituted", "format": "plain"},
            )
        return receipt

    def get_registered_case_provenance(self, principal, execution_id):
        return self._inner.get_registered_case_provenance(principal, execution_id)

    def get_baseline(self, principal, scope):
        return self._inner.get_baseline(principal, scope)

    def get_candidate_run(self, principal, scope, candidate_revision_id):
        return self._inner.get_candidate_run(principal, scope, candidate_revision_id)


def test_verification_uses_one_evidence_snapshot_for_status_and_assertions(setup):
    readers = _CountingFlippingReaders(setup.readers)
    assertions = TerminalReceiptAssertions(readers, evidence_source="injected_fixture")
    verifier = ReceiptBackedRecoveryVerification(
        setup.principal, readers, assertions,
        case_runs=SimpleNamespace(get_case_runs=lambda *_: setup.cases),
    )
    evidence = verifier.verify(setup.candidate, setup.baseline)
    assert evidence is not None
    assert evidence.result.status is VerificationStatus.PASSED
    # One read per execution; no second fetch can substitute a different receipt.
    assert readers.reads == {
        "original-run": 1,
        "candidate-run": 1,
        "original-regression": 1,
        "candidate-regression": 1,
    }


def test_verification_requires_case_run_associations(setup):
    verifier = ReceiptBackedRecoveryVerification(setup.principal, setup.readers, setup.assertions)
    assert verifier.verify(setup.candidate, setup.baseline) is None

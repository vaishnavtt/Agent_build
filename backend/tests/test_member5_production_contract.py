"""Controlled contract tests: no authoritative provider or production activation."""
from dataclasses import replace
from types import SimpleNamespace
import pytest

from tests.test_receipt_verification import setup
from app.services.reliability.revision_scenarios import RevisionScenarioService
from app.services.reliability.production_evidence import (
    ProductionAssertionAcknowledgment, ProductionCaseContext, confirm_durable_assertions,
    validate_candidate_coverage,
)
from app.services.testing.registered_case_registry import RegisteredTestCaseLookup


@pytest.mark.parametrize("defect", [None, "empty", "missing_baseline", "bad_baseline", "missing_definitions",
    "duplicate", "wrong_case", "wrong_digest", "bad_revision", "unauthenticated", "contradictory", "denied"])
def test_revision_scenario_provider_contract(setup, defect):
    pair = setup.readers.baseline.requirements_reference
    definition = setup.failed
    if defect == "wrong_case":
        definition = replace(definition, reference=definition.reference.model_copy(update={"test_id": "other"}))
    if defect == "wrong_digest": definition = replace(definition, digest="0" * 64)
    if defect == "bad_revision":
        definition = replace(definition, reference=definition.reference.model_copy(update={"definition_revision_id": " "}))
    class Baselines:
        def read_revision_baseline(self, principal, *, workflow_id, workflow_revision_id):
            assert (workflow_id, workflow_revision_id) == ("workflow", "original")
            return None if defect == "missing_baseline" else (pair[0], "bad") if defect == "bad_baseline" else pair
    class Definitions:
        def read_registered_definitions(self, principal, *, workflow_id, workflow_revision_id, baseline_id, baseline_digest):
            assert (baseline_id, baseline_digest) == pair
            if defect == "denied": raise PermissionError("not authorized")
            if defect == "contradictory": return None
            return None if defect == "missing_definitions" else () if defect == "empty" else (definition, definition) if defect == "duplicate" else (definition,)
    if defect == "unauthenticated": setup.principal.is_authenticated = False
    result = RevisionScenarioService(Baselines(), Definitions()).scenarios(setup.principal,
        workflow_id="workflow", workflow_revision_id="original")
    if defect is None: assert result.definitions == (definition,)
    elif defect == "empty": assert result.definitions == ()
    else: assert result is None


def _context(setup):
    baseline_id, baseline_digest = setup.readers.baseline.requirements_reference
    return RegisteredTestCaseLookup(setup.readers).resolve_registered_case(setup.principal, setup.scope,
        baseline_id=baseline_id, baseline_digest=baseline_digest, case_id=setup.failed.case.test_case_id,
        definition_digest=setup.failed.digest)


@pytest.mark.parametrize("defect", [None, "missing_provider", "missing_readback", "mismatch_readback",
    "missing_ack", "wrong_revision", "wrong_receipt_revision", "wrong_receipt_case", "untrusted",
    "wrong_scope", "wrong_input", "bad_outcomes", "uncommitted", "unauthenticated",
    "substituted_outcomes", "wrong_readback_revision", "boolean_ack"])
def test_production_assertion_requires_exact_committed_readback(setup, defect):
    context = _context(setup)
    original = setup.readers.receipts["original-run"]
    receipt = SimpleNamespace(**vars(original), metrics=original.metrics,
        definition_revision_id=setup.failed.reference.definition_revision_id)
    if defect == "wrong_receipt_revision": receipt.definition_revision_id = "other"
    if defect == "wrong_receipt_case": receipt.case_id = "other"
    if defect == "untrusted": receipt.is_trusted = False
    setup.readers.receipts["original-run"] = receipt
    if defect == "wrong_scope": context = replace(context, workflow_revision_id="other")
    if defect == "wrong_input": context = replace(context, input_digest="0" * 64)
    if defect == "unauthenticated": setup.principal.is_authenticated = False
    reference = setup.failed.reference
    if defect == "wrong_revision": reference = reference.model_copy(update={"definition_revision_id": "other"})
    class Store:
        ack = None
        def persist(self, principal, context, revision, execution_id, outcomes):
            self.ack = ProductionAssertionAcknowledgment(principal.principal_id, context.workflow_id,
                context.workflow_revision_id, context.baseline_id, context.baseline_digest, context.case_id,
                revision, context.definition_digest, context.input_digest, execution_id, outcomes, True)
            if defect == "missing_ack": return None
            if defect == "boolean_ack": return True
            if defect == "uncommitted": return replace(self.ack, committed=False)
            if defect == "bad_outcomes": return replace(self.ack, outcomes=(("assertion-1", 0),))
            return self.ack
        def read_assertion(self, principal, context, revision, execution_id):
            if defect == "missing_readback": return None
            if defect == "mismatch_readback": return replace(self.ack, execution_id="other")
            if defect == "wrong_readback_revision": return replace(self.ack, definition_revision_id="other")
            if defect == "substituted_outcomes": return replace(self.ack, outcomes=(("assertion-1", True),))
            return self.ack
    result = confirm_durable_assertions(setup.principal, setup.scope, context, setup.failed, setup.assertions,
        None if defect == "missing_provider" else Store(), case_context=ProductionCaseContext(context, reference))
    if defect is None: assert result is not None and result.definition_revision_id == reference.definition_revision_id
    else: assert result is None


def test_production_coverage_rejects_missing_provider_and_case_runs(setup):
    assert validate_candidate_coverage(setup.principal, setup.scope, setup.candidate,
        setup.readers, None, {}, setup.assertions, None) is None
    class CaseSource:
        def get_case_runs(self, *args): return {}
    assert validate_candidate_coverage(setup.principal, setup.scope, setup.candidate,
        setup.readers, CaseSource(), {}, setup.assertions, object()) is None


@pytest.mark.parametrize("defect", [None, "missing_failed", "missing_regression", "duplicate_run",
    "wrong_revision", "wrong_baseline", "unbound_original", "unbound_candidate",
    "missing_readback", "failed_candidate", "failed_original_regression", "unauthenticated"])
def test_candidate_coverage_requires_complete_bound_durable_evidence(setup, defect):
    definitions = (setup.failed, setup.regression)
    for ref in (d.reference for d in definitions):
        association = setup.cases[ref]
        for run_id in (association.run.original_scope.execution_run_id, association.run.execution.run_id):
            old = setup.readers.receipts[run_id]
            setup.readers.receipts[run_id] = SimpleNamespace(**vars(old), metrics=old.metrics,
                definition_revision_id=ref.definition_revision_id)
    contexts = {}
    for definition in definitions:
        baseline_id, baseline_digest = setup.readers.baseline.requirements_reference
        original = RegisteredTestCaseLookup(setup.readers).resolve_registered_case(setup.principal, setup.scope,
            baseline_id=baseline_id, baseline_digest=baseline_digest,
            case_id=definition.case.test_case_id, definition_digest=definition.digest)
        contexts[definition.reference] = (original, replace(original, workflow_revision_id="candidate"))
    cases = dict(setup.cases)
    failed, regression = setup.failed.reference, setup.regression.reference
    if defect == "missing_failed": del cases[failed]
    if defect == "missing_regression": del cases[regression]
    if defect == "duplicate_run": cases[regression] = replace(cases[regression], run=cases[failed].run)
    if defect == "wrong_revision":
        original, candidate = contexts[failed]
        contexts[failed] = (original, replace(candidate, workflow_revision_id="other"))
    if defect == "wrong_baseline":
        original, candidate = contexts[failed]
        contexts[failed] = (original, replace(candidate, baseline_digest="0" * 64))
    if defect == "unbound_original": setup.readers.receipts["original-run"].case_id = None
    if defect == "unbound_candidate": setup.readers.receipts["candidate-run"].definition_revision_id = None
    if defect == "failed_candidate": setup.readers.receipts["candidate-run"].status = "FAILED"
    if defect == "failed_original_regression": setup.readers.receipts["original-regression"].status = "FAILED"
    if defect == "unauthenticated": setup.principal.is_authenticated = False
    class CaseSource:
        def get_case_runs(self, *args): return cases
    class Store:
        records = {}
        def persist(self, principal, context, revision, execution_id, outcomes):
            ack = ProductionAssertionAcknowledgment(principal.principal_id, context.workflow_id,
                context.workflow_revision_id, context.baseline_id, context.baseline_digest, context.case_id,
                revision, context.definition_digest, context.input_digest, execution_id, outcomes, True)
            self.records[execution_id] = ack
            return ack
        def read_assertion(self, principal, context, revision, execution_id):
            return None if defect == "missing_readback" else self.records.get(execution_id)
    result = validate_candidate_coverage(setup.principal, setup.scope, setup.candidate, setup.readers,
        CaseSource(), contexts, setup.assertions, Store())
    if defect is None: assert len(result) == 2
    else: assert result is None


def test_no_production_scenario_or_assertion_provider_is_mounted():
    from app.main import create_app
    app = create_app()
    assert not hasattr(app.state, "revision_scenario_service")
    assert not hasattr(app.state, "repair_service")

@pytest.mark.parametrize("defect", ["case_id", "definition_digest", "input_digest", "input_payload",
    "typed_assertions", "workflow_id", "workflow_revision_id", "baseline_id", "baseline_digest", "owner", "definition_revision", "duplicate"])
def test_original_context_preflight_rejects_all_before_side_effects(setup, defect):
    from types import SimpleNamespace
    from app.services.testing.registered_case_registry import RegisteredTestCaseLookup
    contexts = {}
    for definition in (setup.failed, setup.regression):
        ref = definition.reference
        for rid in (setup.cases[ref].run.original_scope.execution_run_id, setup.cases[ref].run.execution.run_id):
            receipt = setup.readers.receipts[rid]
            setup.readers.receipts[rid] = SimpleNamespace(**vars(receipt), metrics=receipt.metrics,
                definition_revision_id=ref.definition_revision_id)
        baseline_id, baseline_digest = setup.readers.baseline.requirements_reference
        original = RegisteredTestCaseLookup(setup.readers).resolve_registered_case(setup.principal, setup.scope,
            baseline_id=baseline_id, baseline_digest=baseline_digest, case_id=ref.test_id,
            definition_digest=definition.digest)
        contexts[ref] = (original, replace(original, workflow_revision_id="candidate"))
    # Corrupt the second case so an implementation without preflight would already write the first.
    ref = setup.regression.reference
    original, candidate = contexts[ref]
    values = {"case_id": "other", "definition_digest": "0" * 64, "input_digest": "0" * 64,
        "input_payload": {"text": "substituted"}, "typed_assertions": (), "workflow_id": "other",
        "workflow_revision_id": "other", "baseline_id": "other", "baseline_digest": "0" * 64}
    if defect in values:
        contexts[ref] = (replace(original, **{defect: values[defect]}), candidate)
    elif defect == "owner":
        setup.readers.receipts["original-regression"].owner_id = "other"
    elif defect == "definition_revision":
        setup.readers.receipts["original-regression"].definition_revision_id = "other"
    else:
        contexts[ref] = contexts[setup.failed.reference]
    counts = {"evaluate": 0, "persist": 0}
    evaluate = setup.assertions._evaluate
    def counted(*args):
        counts["evaluate"] += 1
        return evaluate(*args)
    setup.assertions._evaluate = counted
    class Store:
        def persist(self, *args): counts["persist"] += 1
    result = validate_candidate_coverage(setup.principal, setup.scope, setup.candidate, setup.readers,
        SimpleNamespace(get_case_runs=lambda *_: setup.cases), contexts, setup.assertions, Store())
    assert result is None
    assert counts == {"evaluate": 0, "persist": 0}


@pytest.mark.parametrize("change", ["failed", "output", "trust", "identity", "scope", "nested", "stable", "initial_failed", "initial_untrusted", "initial_identity", "initial_scope"])
def test_candidate_uses_one_isolated_verified_receipt(setup, change):
    from copy import deepcopy
    contexts = {}
    for definition in (setup.failed, setup.regression):
        ref = definition.reference
        for rid in (setup.cases[ref].run.original_scope.execution_run_id, setup.cases[ref].run.execution.run_id):
            receipt = setup.readers.receipts[rid]
            setup.readers.receipts[rid] = SimpleNamespace(**vars(receipt), metrics=receipt.metrics,
                definition_revision_id=ref.definition_revision_id)
        baseline_id, baseline_digest = setup.readers.baseline.requirements_reference
        original = RegisteredTestCaseLookup(setup.readers).resolve_registered_case(setup.principal, setup.scope,
            baseline_id=baseline_id, baseline_digest=baseline_digest, case_id=ref.test_id,
            definition_digest=definition.digest)
        contexts[ref] = (original, replace(original, workflow_revision_id="candidate"))
    counts = {"reads": 0, "evaluate": 0, "persist": 0}
    old_read = setup.readers.get_authorized_receipt
    def read(principal, run_id):
        receipt = old_read(principal, run_id)
        if run_id == "candidate-run":
            counts["reads"] += 1
            if counts["reads"] == 1 and change.startswith("initial_"):
                receipt = deepcopy(receipt)
                if change == "initial_failed": receipt.status = "FAILED"
                if change == "initial_untrusted": receipt.is_trusted = False
                if change == "initial_identity": receipt.execution_id = "different"
                if change == "initial_scope": receipt.workflow_id = "different"
            if counts["reads"] > 1:
                receipt = deepcopy(receipt)
                if change == "failed": receipt.status = "FAILED"
                if change == "output": receipt.output_result = {"text": "changed"}
                if change == "trust": receipt.is_trusted = False
                if change == "identity": receipt.execution_id = "different"
                if change == "scope": receipt.workflow_id = "different"
        return receipt
    setup.readers.get_authorized_receipt = read
    old_evaluate = setup.assertions._evaluate
    def evaluate(scope, definition, receipt):
        counts["evaluate"] += 1
        if change == "nested" and scope.execution_run_id == "candidate-run":
            setup.readers.receipts["candidate-run"].output_result["text"] = "changed"
            setup.readers.receipts["candidate-run"].metrics["total_duration_ms"] = 999
        return old_evaluate(scope, definition, receipt)
    setup.assertions._evaluate = evaluate
    class Store:
        records = {}
        def persist(self, principal, context, revision, execution_id, outcomes):
            counts["persist"] += 1
            ack = ProductionAssertionAcknowledgment(principal.principal_id, context.workflow_id,
                context.workflow_revision_id, context.baseline_id, context.baseline_digest, context.case_id,
                revision, context.definition_digest, context.input_digest, execution_id, outcomes, True)
            self.records[execution_id] = ack
            return ack
        def read_assertion(self, principal, context, revision, execution_id): return self.records[execution_id]
    result = validate_candidate_coverage(setup.principal, setup.scope, setup.candidate, setup.readers,
        SimpleNamespace(get_case_runs=lambda *_: setup.cases), contexts, setup.assertions, Store())
    if change.startswith("initial_"):
        assert result is None
        assert counts == {"reads": 1, "evaluate": 0, "persist": 0}
    else:
        assert result is not None
        assert counts == {"reads": 1, "evaluate": 4, "persist": 2}

@pytest.mark.parametrize("defect", ["later_context", "status", "nested_dict", "nested_list", "nested_type", "scalar",
    "added", "removed", "context", "definition", "outcomes", "persist_context", "persist_outcomes",
    "bad_ack", "bad_readback", "provider_read_context", "stable"])
def test_protected_evidence_pipeline(setup, defect):
    from copy import deepcopy
    counts = {"original": 0, "candidate": 0, "evaluate": 0, "persist": 0}
    writes = []
    contexts = {}
    for definition in (setup.failed, setup.regression):
        ref = definition.reference
        association = setup.cases[ref]
        for rid in (association.run.original_scope.execution_run_id, association.run.execution.run_id):
            old = setup.readers.receipts[rid]
            output = deepcopy(old.output_result)
            output["nested"] = {"list": [1, {"value": "original"}]}
            setup.readers.receipts[rid] = SimpleNamespace(**{**vars(old), "output_result": output}, metrics=old.metrics,
                definition_revision_id=ref.definition_revision_id)
        baseline_id, baseline_digest = setup.readers.baseline.requirements_reference
        original = RegisteredTestCaseLookup(setup.readers).resolve_registered_case(setup.principal, setup.scope,
            baseline_id=baseline_id, baseline_digest=baseline_digest, case_id=ref.test_id,
            definition_digest=definition.digest)
        contexts[ref] = (original, replace(original, workflow_revision_id="candidate"))
    if defect == "later_context":
        a, b = contexts[setup.regression.reference]
        contexts[setup.regression.reference] = (replace(a, case_id="substituted"), b)
    read = setup.readers.get_authorized_receipt
    def counted_read(principal, run_id):
        counts["candidate" if run_id.startswith("candidate") else "original"] += 1
        if defect == "provider_read_context" and run_id == "candidate-run":
            contexts[setup.regression.reference][0].input_payload["text"] = "modified"
        return read(principal, run_id)
    setup.readers.get_authorized_receipt = counted_read
    evaluate = setup.assertions._evaluate
    def altered(scope, definition, receipt):
        counts["evaluate"] += 1
        if scope.execution_run_id == "candidate-run":
            if defect == "status": receipt.status = "FAILED"
            if defect == "nested_dict": receipt.output_result["nested"]["list"][1]["value"] = "modified"
            if defect == "nested_list": receipt.output_result["nested"]["list"].append(3)
            if defect == "nested_type": receipt.output_result["nested"]["list"][0] = True
            if defect == "scalar": receipt.output_result["text"] = "modified"
            if defect == "added": receipt.output_result["added"] = True
            if defect == "removed": receipt.output_result.pop("nested")
            if defect == "context": contexts[setup.failed.reference][1].input_payload["text"] = "modified"
            if defect == "definition": definition.case.typed_assertions[0].expected_value = "modified"
        result = evaluate(scope, definition, receipt)
        if defect == "outcomes" and scope.execution_run_id == "candidate-run":
            result = replace(result, assertions=(("assertion-1", False),))
        return result
    setup.assertions._evaluate = altered
    class Store:
        records = {}
        def persist(self, principal, context, revision, execution_id, outcomes):
            counts["persist"] += 1
            ack = ProductionAssertionAcknowledgment(principal.principal_id, context.workflow_id,
                context.workflow_revision_id, context.baseline_id, context.baseline_digest, context.case_id,
                revision, context.definition_digest, context.input_digest, execution_id, outcomes, True)
            writes.append((execution_id, outcomes))
            self.records[execution_id] = ack
            if defect == "persist_context": context.input_payload["text"] = "modified"
            if defect == "persist_outcomes": return replace(ack, outcomes=(("assertion-1", False),))
            if defect == "bad_ack": return replace(ack, execution_id="wrong")
            return ack
        def read_assertion(self, principal, context, revision, execution_id):
            ack = self.records[execution_id]
            return replace(ack, execution_id="wrong") if defect == "bad_readback" else ack
    result = validate_candidate_coverage(setup.principal, setup.scope, setup.candidate, setup.readers,
        SimpleNamespace(get_case_runs=lambda *_: setup.cases), contexts, setup.assertions, Store())
    if defect == "stable":
        assert result is not None
        assert counts == {"original": 2, "candidate": 2, "evaluate": 4, "persist": 2}
    else:
        assert result is None
        if defect == "later_context":
            assert counts == {"original": 1, "candidate": 0, "evaluate": 0, "persist": 0}
        elif defect == "provider_read_context":
            assert counts == {"original": 2, "candidate": 1, "evaluate": 0, "persist": 0}
        elif defect in ("persist_context", "persist_outcomes", "bad_ack", "bad_readback"):
            assert counts == {"original": 2, "candidate": 2, "evaluate": 4, "persist": 1}
            assert len(writes) == 1  # invocation in the controlled provider; no durability claim
        else:
            assert counts == {"original": 2, "candidate": 2, "evaluate": 2, "persist": 0}
            assert writes == []


@pytest.mark.parametrize("position", [0, 1, 2])
def test_all_originals_preflight_before_any_candidate_read(setup, position):
    from tests.test_receipt_verification import make_definition
    from app.services.repair.receipt_verification import RegisteredCaseExecution
    from app.schemas.repair import CandidateExecution
    third = make_definition("third", "format", "plain")
    baseline = setup.readers.baseline
    new_baseline = baseline.baseline.model_copy(update={"regression_tests": baseline.baseline.regression_tests + (third.reference,)})
    setup.readers.baseline = replace(baseline, baseline=new_baseline, definitions=baseline.definitions + (third,))
    template = setup.cases[setup.regression.reference]
    orig_scope = template.run.original_scope.model_copy(update={"execution_run_id": "original-third"})
    run = replace(template.run, original_scope=orig_scope,
        execution=CandidateExecution(run_id="candidate-third", status="passed"))
    setup.cases[third.reference] = replace(template, test=third.reference, definition_digest=third.digest, run=run)
    contexts = {}
    for definition in (setup.failed, setup.regression, third):
        ref = definition.reference
        if ref == third.reference:
            for name, source in (("original-third", "original-regression"), ("candidate-third", "candidate-regression")):
                old = setup.readers.receipts[source]
                setup.readers.receipts[name] = SimpleNamespace(**{**vars(old), "execution_id": name, "case_id": ref.test_id, "definition_digest": definition.digest})
        for rid in (setup.cases[ref].run.original_scope.execution_run_id, setup.cases[ref].run.execution.run_id):
            old = setup.readers.receipts[rid]
            setup.readers.receipts[rid] = SimpleNamespace(**{**vars(old), "metrics": old.metrics,
                "definition_revision_id": ref.definition_revision_id})
        baseline_id, baseline_digest = baseline.requirements_reference
        original = RegisteredTestCaseLookup(setup.readers).resolve_registered_case(setup.principal, setup.scope,
            baseline_id=baseline_id, baseline_digest=baseline_digest, case_id=ref.test_id, definition_digest=definition.digest)
        contexts[ref] = (original, replace(original, workflow_revision_id="candidate"))
    ref = (setup.failed.reference, setup.regression.reference, third.reference)[position]
    original, candidate = contexts[ref]
    contexts[ref] = (replace(original, case_id="wrong"), candidate)
    counts = {"original": 0, "candidate": 0, "evaluate": 0, "persist": 0}
    read = setup.readers.get_authorized_receipt
    def counted(principal, run_id):
        counts["candidate" if run_id.startswith("candidate") else "original"] += 1
        return read(principal, run_id)
    setup.readers.get_authorized_receipt = counted
    evaluate = setup.assertions._evaluate
    def counted_evaluate(*args):
        counts["evaluate"] += 1
        return evaluate(*args)
    setup.assertions._evaluate = counted_evaluate
    class Store:
        def persist(self, *args): counts["persist"] += 1
    result = validate_candidate_coverage(setup.principal, setup.scope, setup.candidate, setup.readers,
        SimpleNamespace(get_case_runs=lambda *_: setup.cases), contexts, setup.assertions, Store())
    assert result is None
    assert counts == {"original": position, "candidate": 0, "evaluate": 0, "persist": 0}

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

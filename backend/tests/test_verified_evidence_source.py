"""The validation layer uses controlled providers; it does not establish authority."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from app.services.reliability.verified_evidence_source import VerifiedEvidenceSource
from app.services.repair.recovery_contracts import BaselineTest
from app.services.testing.registered_case_registry import RegisteredTestCaseLookup
from tests.test_receipt_verification import setup


def test_unconfigured_and_unauthenticated_fail_closed(setup):
    source = VerifiedEvidenceSource()
    assert source.get_baseline(setup.principal, setup.scope) is None
    assert source.get_candidate_run(setup.principal, setup.scope, "candidate") is None
    source = VerifiedEvidenceSource(setup.readers)
    anonymous = SimpleNamespace(principal_id="owner", is_authenticated=False)
    assert source.get_baseline(anonymous, setup.scope) is None
    assert source.get_candidate_run(anonymous, setup.scope, "candidate") is None


def test_registered_definition_resolves_and_is_isolated(setup):
    source = VerifiedEvidenceSource(setup.readers)
    registered = source.get_baseline(setup.principal, setup.scope)
    definition = registered.definitions[0]
    context = RegisteredTestCaseLookup(source).resolve_registered_case(
        setup.principal, setup.scope, baseline_id=registered.requirements_reference[0],
        baseline_digest=registered.requirements_reference[1], case_id=definition.reference.test_id,
        definition_digest=definition.digest,
    )
    assert context.definition_revision_id == definition.reference.definition_revision_id
    definition.case.sample_input["text"] = "changed"
    assert source.get_baseline(setup.principal, setup.scope).definitions[0].case.sample_input["text"] == "echo"


def test_rejects_changed_definition_and_incomplete_coverage(setup):
    source = VerifiedEvidenceSource(setup.readers)
    baseline = setup.readers.baseline
    broken = baseline.definitions[0].case.model_copy(deep=True)
    broken.sample_input["text"] = "tampered"
    setup.readers.baseline = replace(baseline, definitions=(replace(baseline.definitions[0], case=broken), *baseline.definitions[1:]))
    assert source.get_baseline(setup.principal, setup.scope) is None
    setup.readers.baseline = replace(baseline, definitions=baseline.definitions[:1])
    assert source.get_baseline(setup.principal, setup.scope) is None


def test_candidate_must_match_owner_scope_and_requested_revision(setup):
    source = VerifiedEvidenceSource(setup.readers)
    assert source.get_candidate_run(setup.principal, setup.scope, "candidate") == setup.readers.candidate
    assert source.get_candidate_run(setup.principal, setup.scope, "different") is None
    setup.readers.candidate = replace(setup.readers.candidate, subject_id="other")
    assert source.get_candidate_run(setup.principal, setup.scope, "candidate") is None


def test_provider_error_fails_closed(setup):
    class Broken:
        def get_baseline(self, principal, scope):
            raise RuntimeError("provider unavailable")
        def get_candidate_run(self, principal, scope, candidate_revision_id):
            raise RuntimeError("provider unavailable")

    source = VerifiedEvidenceSource(Broken())
    assert source.get_baseline(setup.principal, setup.scope) is None
    assert source.get_candidate_run(setup.principal, setup.scope, "candidate") is None


@pytest.mark.parametrize("revision", [None, "", " padded ", "x" * 129, 7])
def test_malformed_reference_cannot_match_itself_in_coverage(setup, revision):
    registered = setup.readers.baseline
    definition = registered.definitions[0]
    reference = BaselineTest.model_construct(test_id=definition.reference.test_id, definition_revision_id=revision)
    setup.readers.baseline = replace(
        registered,
        baseline=registered.baseline.model_copy(update={"failed_tests": (reference,)}),
        definitions=(replace(definition, reference=reference), *registered.definitions[1:]),
    )
    assert VerifiedEvidenceSource(setup.readers).get_baseline(setup.principal, setup.scope) is None


def test_identifier_contract_permits_non_ascii_and_internal_space(setup):
    registered = setup.readers.baseline
    definition = registered.definitions[0]
    reference = BaselineTest(test_id=definition.reference.test_id, definition_revision_id="révision 17")
    setup.readers.baseline = replace(
        registered,
        baseline=registered.baseline.model_copy(update={"failed_tests": (reference,)}),
        definitions=(replace(definition, reference=reference), *registered.definitions[1:]),
    )
    assert VerifiedEvidenceSource(setup.readers).get_baseline(setup.principal, setup.scope) is not None

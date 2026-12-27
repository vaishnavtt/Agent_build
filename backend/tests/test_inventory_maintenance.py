"""Ordinary M5 registered-definition inventory and malformed-data checks."""

from dataclasses import replace

import pytest

from app.services.reliability.verified_evidence_source import VerifiedEvidenceSource
from app.services.testing.registered_case_registry import RegisteredTestCaseLookup
from tests.test_receipt_verification import setup


def _resolve(setup, source):
    record = setup.readers.baseline
    definition = record.definitions[0]
    return RegisteredTestCaseLookup(source).resolve_registered_case(
        setup.principal, setup.scope,
        baseline_id=record.requirements_reference[0], baseline_digest=record.requirements_reference[1],
        case_id=definition.reference.test_id, definition_digest=definition.digest,
    )


def test_valid_complete_inventory_supports_direct_and_wrapped_lookup(setup):
    assert _resolve(setup, setup.readers) is not None
    assert _resolve(setup, VerifiedEvidenceSource(setup.readers)) is not None


def test_regression_only_inventory_supports_ordinary_lookup_but_not_recovery(setup):
    original = setup.readers.baseline
    references = tuple(definition.reference for definition in original.definitions)
    baseline = original.baseline.model_copy(update={'failed_tests': (), 'regression_tests': references})
    setup.readers.baseline = replace(original, baseline=baseline)
    context = _resolve(setup, setup.readers)
    assert context is not None
    assert context.definition_revision_id == original.definitions[0].reference.definition_revision_id
    assert VerifiedEvidenceSource(setup.readers).get_baseline(setup.principal, setup.scope) is None


def test_unrelated_definition_digest_is_checked_for_direct_lookup(setup):
    baseline = setup.readers.baseline
    unrelated = replace(baseline.definitions[1], digest="0" * 64)
    setup.readers.baseline = replace(baseline, definitions=(baseline.definitions[0], unrelated))
    assert _resolve(setup, setup.readers) is None
    assert _resolve(setup, VerifiedEvidenceSource(setup.readers)) is None


@pytest.mark.parametrize("record", [{}, "invalid", None])
def test_malformed_baseline_record_is_not_an_exception(setup, record):
    original = setup.readers.baseline
    definition = original.definitions[0]
    setup.readers.baseline = record
    kwargs = dict(baseline_id=original.requirements_reference[0], baseline_digest=original.requirements_reference[1],
                  case_id=definition.reference.test_id, definition_digest=definition.digest)
    assert RegisteredTestCaseLookup(setup.readers).resolve_registered_case(setup.principal, setup.scope, **kwargs) is None


def test_non_tuple_inventory_is_not_an_exception(setup):
    original = setup.readers.baseline
    definition = original.definitions[0]
    setup.readers.baseline = replace(original, definitions=None)
    assert RegisteredTestCaseLookup(setup.readers).resolve_registered_case(
        setup.principal, setup.scope, baseline_id=original.requirements_reference[0],
        baseline_digest=original.requirements_reference[1], case_id=definition.reference.test_id,
        definition_digest=definition.digest,
    ) is None

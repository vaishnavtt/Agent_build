from dataclasses import FrozenInstanceError, replace
from inspect import signature
from types import SimpleNamespace

import pytest

from app.schemas.testing import TestCaseSchema as WorkflowTestCase, TypedOutputAssertion
from app.services.member4_execution_adapter import _input_digest
from app.services.repair.receipt_verification import ImmutableTestDefinition
from app.services.repair.recovery_contracts import BaselineTest, RecoveryScope, VerificationBaseline
from app.services.testing.definition_digest import compute_test_definition_digest
from app.services.testing.registered_case_registry import RegisteredTestCaseLookup


@pytest.fixture
def registered_case():
    case = WorkflowTestCase(
        test_case_id='case-1', name='Case', description='Controlled fixture', category='normal',
        sample_input={'text': 'hello'}, expected_behavior='Exact output',
        typed_assertions=[TypedOutputAssertion(assertion_type='exact_value', expected_value='hello')],
    )
    reference = BaselineTest(test_id='case-1', definition_revision_id='definition-revision-17')
    definition = ImmutableTestDefinition(reference, compute_test_definition_digest(case), case)
    principal = SimpleNamespace(principal_id='owner', is_authenticated=True)
    scope = RecoveryScope(workflow_id='workflow', workflow_revision_id='revision', execution_run_id='run')
    coverage = VerificationBaseline(**scope.model_dump(), failed_tests=(reference,), regression_tests=())
    baseline = SimpleNamespace(subject_id='owner', baseline=coverage,
                               requirements_reference=('baseline-1', 'a' * 64), definitions=(definition,))
    source = SimpleNamespace(get_baseline=lambda principal, scope: baseline)
    kwargs = dict(baseline_id='baseline-1', baseline_digest='a' * 64,
                  case_id='case-1', definition_digest=definition.digest)
    return SimpleNamespace(case=case, reference=reference, definition=definition, baseline=baseline,
                           source=source, principal=principal, scope=scope, kwargs=kwargs)


def test_exact_registered_revision_is_propagated_without_changing_other_evidence(registered_case):
    f = registered_case
    lookup = RegisteredTestCaseLookup(f.source)
    context = lookup.resolve_registered_case(f.principal, f.scope, **f.kwargs)
    assert context is not None
    assert context.definition_revision_id == f.definition.reference.definition_revision_id
    assert context.case_id == f.case.test_case_id
    assert (context.workflow_id, context.workflow_revision_id) == ('workflow', 'revision')
    assert (context.baseline_id, context.baseline_digest) == ('baseline-1', 'a' * 64)
    assert context.definition_digest == compute_test_definition_digest(f.case) == f.definition.digest
    assert context.input_digest == _input_digest(f.case.sample_input)
    assert context.input_payload == f.case.sample_input
    assert context.typed_assertions == tuple(f.case.typed_assertions)
    with pytest.raises(FrozenInstanceError):
        context.definition_revision_id = 'different'
    context.input_payload['other'] = 'fixture'
    assert 'other' not in f.case.sample_input


def test_legacy_lookup_signature_and_input_digest_remain_compatible(registered_case):
    f = registered_case
    lookup = RegisteredTestCaseLookup(f.source)
    for method in (lookup.resolve_registered_case, lookup.get_registered_case):
        assert 'definition_revision_id' not in signature(method).parameters
    context = lookup.get_registered_case(f.principal, f.scope, input_digest=_input_digest(f.case.sample_input), **f.kwargs)
    assert context is not None and context.definition_revision_id == f.reference.definition_revision_id
    assert lookup.get_registered_case(f.principal, f.scope, input_digest='0' * 64, **f.kwargs) is None


def test_revision_identity_is_not_part_of_canonical_definition_digest(registered_case):
    f = registered_case
    original_digest = compute_test_definition_digest(f.case)
    other_reference = BaselineTest(test_id=f.reference.test_id, definition_revision_id='another-authoritative-revision')
    f.baseline.definitions = (replace(f.definition, reference=other_reference),)
    f.baseline.baseline = f.baseline.baseline.model_copy(update={'failed_tests': (other_reference,)})
    context = RegisteredTestCaseLookup(f.source).resolve_registered_case(f.principal, f.scope, **f.kwargs)
    assert context is not None and context.definition_revision_id == other_reference.definition_revision_id
    assert context.definition_digest == original_digest == compute_test_definition_digest(f.case)


@pytest.mark.parametrize('revision', [None, '', ' ', ' padded ', 'x' * 129, 7])
def test_invalid_registered_revision_fails_closed(registered_case, revision):
    f = registered_case
    malformed = BaselineTest.model_construct(test_id='case-1', definition_revision_id=revision)
    f.baseline.definitions = (replace(f.definition, reference=malformed),)
    assert RegisteredTestCaseLookup(f.source).resolve_registered_case(f.principal, f.scope, **f.kwargs) is None


def test_missing_or_wrong_case_reference_fails_closed(registered_case):
    f = registered_case
    lookup = RegisteredTestCaseLookup(f.source)
    for reference in (None, BaselineTest(test_id='other-case', definition_revision_id='revision-1'), BaselineTest.model_construct(test_id='case-1'), BaselineTest.model_construct(definition_revision_id='revision-1')):
        f.baseline.definitions = (replace(f.definition, reference=reference),)
        assert lookup.resolve_registered_case(f.principal, f.scope, **f.kwargs) is None
    f.baseline.definitions = (SimpleNamespace(case=f.case, digest=f.definition.digest),)
    assert lookup.resolve_registered_case(f.principal, f.scope, **f.kwargs) is None


def test_ambiguous_registered_case_fails_closed(registered_case):
    f = registered_case
    alternate = BaselineTest(test_id='case-1', definition_revision_id='other-revision')
    f.baseline.definitions = (f.definition, replace(f.definition, reference=alternate))
    assert RegisteredTestCaseLookup(f.source).resolve_registered_case(f.principal, f.scope, **f.kwargs) is None


def test_wrong_owner_and_definition_digest_still_fail_closed(registered_case):
    f = registered_case
    lookup = RegisteredTestCaseLookup(f.source)
    assert lookup.resolve_registered_case(SimpleNamespace(principal_id='other'), f.scope, **f.kwargs) is None
    assert lookup.resolve_registered_case(f.principal, f.scope, **{**f.kwargs, 'definition_digest': '0' * 64}) is None



def test_existing_reliability_scenario_consumer_accepts_extended_context(registered_case):
    from app.services.reliability.orchestration import ReliabilityOrchestrator

    f = registered_case
    scenarios = ReliabilityOrchestrator(f.source).scenarios(f.principal, f.scope)
    assert scenarios is not None and len(scenarios) == 1
    assert scenarios[0].case_id == f.case.test_case_id
    assert scenarios[0].definition_digest == f.definition.digest
    assert scenarios[0].typed_assertions == tuple(f.case.typed_assertions)
    assert scenarios[0].status == 'NOT_RUN'


def test_nested_inputs_and_assertion_models_are_isolated(registered_case):
    f = registered_case
    f.case.sample_input['nested'] = {'items': ['original']}
    definition = replace(f.definition, digest=compute_test_definition_digest(f.case))
    f.baseline.definitions = (definition,)
    kwargs = {**f.kwargs, 'definition_digest': definition.digest}
    context = RegisteredTestCaseLookup(f.source).resolve_registered_case(f.principal, f.scope, **kwargs)
    assert context is not None
    context.input_payload['nested']['items'].append('changed')
    context.typed_assertions[0].required_fields.append('changed')
    assert f.case.sample_input['nested']['items'] == ['original']
    assert 'changed' not in f.case.typed_assertions[0].required_fields


def test_direct_lookup_rejects_wrong_scope_and_missing_case_coverage(registered_case):
    f = registered_case
    lookup = RegisteredTestCaseLookup(f.source)
    assert lookup.resolve_registered_case(f.principal, f.scope.model_copy(update={'execution_run_id': 'other'}), **f.kwargs) is None
    f.baseline.baseline = f.baseline.baseline.model_copy(update={'failed_tests': ()})
    assert lookup.resolve_registered_case(f.principal, f.scope, **f.kwargs) is None

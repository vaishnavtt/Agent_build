import pytest

from app.schemas.reliability import ScenarioResult
from app.schemas.testing import TestCaseSchema as GeneratedTestCase, TypedOutputAssertion
from app.services.testing import DefinitionDigestError, compute_test_definition_digest


def _case(**updates):
    base = GeneratedTestCase(
        test_case_id="tc-criterion-1",
        name="Criterion one",
        description="Bounded local fixture",
        category="normal",
        sample_input={"input": {"alpha": 1, "enabled": True}},
        expected_behavior="Return the approved result.",
        criterion_id="AC-1",
        requirement_id="REQ-1",
        expected_outcome="SUCCESS",
        typed_assertions=[
            TypedOutputAssertion(assertion_type="execution_status", expected_value="SUCCESS"),
            TypedOutputAssertion(assertion_type="exact_value", target_field="result", expected_value="approved"),
        ],
    )
    return base.model_copy(update=updates)


def test_definition_digest_is_deterministic_and_key_order_independent():
    first = _case(sample_input={"input": {"alpha": 1, "enabled": True}})
    reordered = _case(sample_input={"input": {"enabled": True, "alpha": 1}})

    assert compute_test_definition_digest(first) == compute_test_definition_digest(first)
    assert compute_test_definition_digest(first) == compute_test_definition_digest(reordered)


def test_definition_digest_changes_for_inputs_assertions_expected_behavior_and_status():
    baseline = _case()
    changed_input = _case(sample_input={"input": {"alpha": 2, "enabled": True}})
    changed_assertion = _case(
        typed_assertions=[
            TypedOutputAssertion(assertion_type="exact_value", target_field="result", expected_value="rejected")
        ]
    )
    changed_expected_output = _case(expected_behavior="Return a rejected result.")
    changed_status = _case(
        expected_outcome="SAFE_REJECTION",
        typed_assertions=[TypedOutputAssertion(assertion_type="safe_rejection", expected_value="SAFE_REJECTION")],
    )
    digest = compute_test_definition_digest(baseline)

    assert digest != compute_test_definition_digest(changed_input)
    assert digest != compute_test_definition_digest(changed_assertion)
    assert digest != compute_test_definition_digest(changed_expected_output)
    assert digest != compute_test_definition_digest(changed_status)


def test_definition_digest_preserves_distinct_typed_values_and_ignores_execution_observations():
    bool_value = _case(sample_input={"input": {"value": True}})
    integer_value = _case(sample_input={"input": {"value": 1}})
    digest = compute_test_definition_digest(bool_value)
    observation = ScenarioResult(
        scenario_id=bool_value.test_case_id,
        category="normal",
        stress_vector="FIXTURE",
        expected_handling="SUCCESS",
        status="PASSED",
        actual_output={"result": "approved"},
        execution_id="fixture-run-1",
        duration_ms=4.0,
        evidence_source="injected_fixture",
    )

    assert digest != compute_test_definition_digest(integer_value)
    assert observation.actual_output == {"result": "approved"}
    assert digest == compute_test_definition_digest(bool_value)


def test_definition_digest_refuses_unsupported_or_ambiguous_values():
    with pytest.raises(DefinitionDigestError, match="Unsupported"):
        compute_test_definition_digest(_case(sample_input={"input": {"bad": {1, 2}}}))
    with pytest.raises(DefinitionDigestError, match="NaN"):
        compute_test_definition_digest(_case(sample_input={"input": {"bad": float("nan")}}))

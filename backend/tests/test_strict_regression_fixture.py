from dataclasses import replace

import pytest

from app.schemas.testing import TypedOutputAssertion
from app.services.regression import (
    FixtureExecutionObservation,
    FixtureScenarioDefinition,
    StrictFixtureComparisonContext,
    StrictFixtureComparisonError,
    StrictFixtureRegressionComparator,
)
from app.services.reliability.execution_adapter import ExecutionResult
from app.services.testing import compute_definition_digest


WORKFLOW_ID = "fixture-workflow-stage4"
BASELINE_REVISION = "fixture-baseline-revision"
CANDIDATE_REVISION = "fixture-candidate-revision"


def _definition(scenario_id: str, *, expected_behavior: str = "accepted") -> FixtureScenarioDefinition:
    draft = FixtureScenarioDefinition(
        scenario_id=scenario_id,
        requirement_id=f"REQ-{scenario_id}",
        criterion_id=f"AC-{scenario_id}",
        category="normal",
        sample_input={"input": f"redacted-{scenario_id}"},
        expected_behavior=expected_behavior,
        expected_execution_status="COMPLETED",
        typed_assertions=(
            TypedOutputAssertion(assertion_type="exact_value", target_field="result", expected_value=expected_behavior),
        ),
        definition_digest="",
    )
    return replace(draft, definition_digest=compute_definition_digest(draft.projection()))


def _changed_definition(definition: FixtureScenarioDefinition, **changes) -> FixtureScenarioDefinition:
    changed = replace(definition, **changes, definition_digest="")
    return replace(changed, definition_digest=compute_definition_digest(changed.projection()))


def _observation(
    definition: FixtureScenarioDefinition,
    revision_id: str,
    execution_id: str,
    actual_result: str,
    **execution_changes,
) -> FixtureExecutionObservation:
    values = {
        "status": "COMPLETED",
        "output_data": {"result": actual_result},
        "execution_id": execution_id,
        "snapshot_id": revision_id,
        "duration_ms": 0.0,
        "case_id": definition.scenario_id,
        "definition_digest": definition.definition_digest,
        "evidence_source": "injected_fixture",
    }
    values.update(execution_changes)
    return FixtureExecutionObservation(
        workflow_id=WORKFLOW_ID,
        revision_id=revision_id,
        definition=definition,
        execution=ExecutionResult(**values),
    )


def _context(**changes) -> StrictFixtureComparisonContext:
    values = {
        "workflow_id": WORKFLOW_ID,
        "baseline_revision_id": BASELINE_REVISION,
        "candidate_revision_id": CANDIDATE_REVISION,
        "expected_candidate_revision_id": CANDIDATE_REVISION,
    }
    values.update(changes)
    return StrictFixtureComparisonContext(**values)


def _corrected_fixture():
    failed = _definition("failed-original")
    passing = _definition("passing-original")
    baseline = [
        _observation(failed, BASELINE_REVISION, "baseline-failed", "wrong"),
        _observation(passing, BASELINE_REVISION, "baseline-passing", "accepted"),
    ]
    candidate = [
        _observation(failed, CANDIDATE_REVISION, "candidate-fixed", "accepted"),
        _observation(passing, CANDIDATE_REVISION, "candidate-stable", "accepted"),
    ]
    return baseline, candidate


def test_complete_corrected_fixture_is_local_success_and_deterministic():
    comparator = StrictFixtureRegressionComparator()
    baseline, candidate = _corrected_fixture()

    first = comparator.compare(_context(), baseline, candidate)
    second = comparator.compare(_context(), baseline, candidate)

    assert first == second
    assert first.outcome == "LOCAL_FIXTURE_SUCCESS"
    assert first.fixture_only is True
    assert first.fixed_count == 1
    assert first.stable_count == 1
    assert first.regression_count == 0
    assert [transition.classification for transition in first.transitions] == ["FIXED", "STABLE"]


def test_original_failure_unresolved_and_new_regression_are_not_overridden_by_fix():
    comparator = StrictFixtureRegressionComparator()
    baseline, candidate = _corrected_fixture()
    candidate[0] = _observation(baseline[0].definition, CANDIDATE_REVISION, "candidate-unresolved", "wrong")
    unresolved = comparator.compare(_context(), baseline, candidate)
    assert unresolved.outcome == "LOCAL_FIXTURE_UNRESOLVED"
    assert unresolved.unresolved_count == 1

    baseline, candidate = _corrected_fixture()
    candidate[1] = _observation(baseline[1].definition, CANDIDATE_REVISION, "candidate-regressed", "wrong")
    regressed = comparator.compare(_context(), baseline, candidate)
    assert regressed.outcome == "LOCAL_FIXTURE_REGRESSION"
    assert regressed.fixed_count == 1
    assert regressed.regression_count == 1


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"sample_input": {"input": "altered"}}, "test input"),
        ({"typed_assertions": (TypedOutputAssertion(assertion_type="exact_value", target_field="result", expected_value="altered"),)}, "typed assertions"),
        ({"expected_behavior": "altered"}, "expected output"),
        ({"expected_execution_status": "SAFE_REJECTION"}, "expected execution status"),
    ],
)
def test_changed_candidate_definition_fields_fail_closed(change, message):
    comparator = StrictFixtureRegressionComparator()
    baseline, candidate = _corrected_fixture()
    changed = _changed_definition(candidate[0].definition, **change)
    # Keep the altered fixture internally self-consistent; strict comparison
    # must reject it for changing the original definition, not a stale digest.
    execution_changes = {"status": changed.expected_execution_status}
    candidate[0] = _observation(
        changed,
        CANDIDATE_REVISION,
        "candidate-altered",
        "accepted",
        **execution_changes,
    )

    with pytest.raises(StrictFixtureComparisonError, match=message):
        comparator.compare(_context(), baseline, candidate)


def test_invalid_digest_and_identity_or_revision_mismatches_fail_closed():
    comparator = StrictFixtureRegressionComparator()
    baseline, candidate = _corrected_fixture()
    bad_definition = replace(baseline[0].definition, definition_digest="not-a-real-digest")
    baseline[0] = _observation(bad_definition, BASELINE_REVISION, "baseline-bad-digest", "wrong")
    with pytest.raises(StrictFixtureComparisonError, match="invalid definition digest"):
        comparator.compare(_context(), baseline, candidate)

    baseline, candidate = _corrected_fixture()
    baseline[0] = replace(baseline[0], workflow_id="wrong-workflow")
    with pytest.raises(StrictFixtureComparisonError, match="workflow ID"):
        comparator.compare(_context(), baseline, candidate)

    baseline, candidate = _corrected_fixture()
    baseline[0] = replace(baseline[0], revision_id="wrong-baseline-revision")
    with pytest.raises(StrictFixtureComparisonError, match="revision ID"):
        comparator.compare(_context(), baseline, candidate)

    with pytest.raises(StrictFixtureComparisonError, match="controlled expected candidate identity"):
        comparator.compare(_context(expected_candidate_revision_id="stale-candidate-revision"), *_corrected_fixture())


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"execution_id": None}, "execution ID"),
        ({"snapshot_id": "stale-candidate-revision"}, "snapshot identity"),
        ({"status": "TIMEOUT", "error": "deadline", "error_code": "TIMEOUT"}, "unexpected execution status"),
    ],
)
def test_candidate_missing_or_incomplete_execution_evidence_fails_closed(changes, message):
    comparator = StrictFixtureRegressionComparator()
    baseline, candidate = _corrected_fixture()
    definition = candidate[0].definition
    execution_id = changes.get("execution_id", "candidate-incomplete")
    execution_changes = {key: value for key, value in changes.items() if key != "execution_id"}
    candidate[0] = _observation(definition, CANDIDATE_REVISION, execution_id, "accepted", **execution_changes)

    with pytest.raises(StrictFixtureComparisonError, match=message):
        comparator.compare(_context(), baseline, candidate)


def test_incomplete_baseline_evidence_fails_before_candidate_comparison():
    comparator = StrictFixtureRegressionComparator()
    baseline, candidate = _corrected_fixture()
    definition = baseline[0].definition
    baseline[0] = _observation(definition, BASELINE_REVISION, None, "wrong")

    with pytest.raises(StrictFixtureComparisonError, match="execution ID"):
        comparator.compare(_context(), baseline, candidate)


def test_reused_execution_ids_and_incomplete_duplicate_unexpected_coverage_fail_closed():
    comparator = StrictFixtureRegressionComparator()
    baseline, candidate = _corrected_fixture()
    candidate[0] = _observation(candidate[0].definition, CANDIDATE_REVISION, "baseline-failed", "accepted")
    with pytest.raises(StrictFixtureComparisonError, match="reuse execution ID"):
        comparator.compare(_context(), baseline, candidate)

    baseline, candidate = _corrected_fixture()
    with pytest.raises(StrictFixtureComparisonError, match="missing candidate"):
        comparator.compare(_context(), baseline, candidate[:1])

    baseline, candidate = _corrected_fixture()
    with pytest.raises(StrictFixtureComparisonError, match="Duplicate candidate scenario ID"):
        comparator.compare(_context(), baseline, candidate + [candidate[0]])

    baseline, candidate = _corrected_fixture()
    extra = _definition("unexpected")
    candidate.append(_observation(extra, CANDIDATE_REVISION, "candidate-unexpected", "accepted"))
    with pytest.raises(StrictFixtureComparisonError, match="unexpected candidate"):
        comparator.compare(_context(), baseline, candidate)


def test_fabricated_pass_label_cannot_bypass_actual_fixture_assertions():
    """Strict input has no caller-provided pass field; only actual output is evaluated."""
    comparator = StrictFixtureRegressionComparator()
    baseline, candidate = _corrected_fixture()
    candidate[0] = _observation(candidate[0].definition, CANDIDATE_REVISION, "candidate-fabricated-pass", "wrong")

    comparison = comparator.compare(_context(), baseline, candidate)

    assert comparison.outcome == "LOCAL_FIXTURE_UNRESOLVED"
    assert comparison.transitions[0].candidate_outcome == "FAILED"

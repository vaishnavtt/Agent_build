import pytest

from app.schemas.reliability import ReliabilityScenario, ScenarioResult
from app.schemas.testing import TypedOutputAssertion
from app.services.reliability import ReliabilityLabService
from app.services.reliability.execution_adapter import ExecutionResult, IWorkflowExecutor


SNAPSHOT_ID = "local-fixture-snapshot-stage3"


class BoundedFixtureExecutor(IWorkflowExecutor):
    """Local deterministic executor; never used as production evidence."""

    async def execute(self, workflow_id, input_payload, expectation=None):
        assert expectation is not None
        return ExecutionResult(
            status="COMPLETED",
            output_data={"result": "accepted"},
            execution_id=f"fixture-{expectation.case_id}",
            snapshot_id=SNAPSHOT_ID,
            duration_ms=0.0,
            case_id=expectation.case_id,
            definition_digest=expectation.definition_digest,
            evidence_source="injected_fixture",
        )


def _scenario(identifier: str, category: str = "normal") -> ReliabilityScenario:
    return ReliabilityScenario(
        scenario_id=identifier,
        name=f"Fixture {identifier}",
        description="Redacted bounded fixture",
        category=category,
        stress_vector="LOCAL_FIXTURE",
        sample_input={"input": "redacted"},
        expected_handling="SUCCESS",
        typed_assertions=[
            TypedOutputAssertion(assertion_type="exact_value", target_field="result", expected_value="accepted"),
        ],
    )


async def _observed(lab: ReliabilityLabService, scenario: ReliabilityScenario):
    return await lab.execute_scenario(
        scenario=scenario,
        workflow_id="wf-local-stage3",
        executor=BoundedFixtureExecutor(),
        timeout_seconds=1,
        expected_snapshot_id=SNAPSHOT_ID,
    )


@pytest.mark.asyncio
async def test_four_required_three_valid_passed_one_not_run_withholds_score():
    lab = ReliabilityLabService()
    scenarios = [_scenario(f"case-{index}") for index in range(1, 5)]
    observations = [await _observed(lab, scenario) for scenario in scenarios[:3]]

    report = lab.build_report("wf-local-stage3", "Local fixture", scenarios, observations)

    assert report.total_scenarios == 4
    assert report.executed_scenarios == 3
    assert report.passed_scenarios == 3
    assert report.failed_scenarios == 0
    assert report.not_run_scenarios == 1
    assert report.blocked_scenarios == 0
    assert report.score_breakdown.execution_coverage == 0.75
    assert report.reliability_score is None
    assert report.score_breakdown.is_complete is False
    assert "withheld" in (report.score_withheld_reason or "").lower()


@pytest.mark.asyncio
async def test_complete_valid_fixture_observations_score_deterministically():
    lab = ReliabilityLabService()
    scenarios = [_scenario("normal-1", "normal"), _scenario("robust-1", "robustness"), _scenario("edge-1", "edge")]
    observations = [await _observed(lab, scenario) for scenario in scenarios]

    first = lab.build_report("wf-local-stage3", "Local fixture", scenarios, observations)
    second = lab.build_report("wf-local-stage3", "Local fixture", scenarios, observations)

    assert first.reliability_score == 100.0
    assert first.score_breakdown.is_complete is True
    assert first.reliability_score == second.reliability_score
    assert first.executed_scenarios == 3


@pytest.mark.asyncio
async def test_complete_valid_failure_is_scored_but_not_withheld():
    lab = ReliabilityLabService()
    scenarios = [_scenario("normal-1", "normal"), _scenario("robust-1", "robustness")]
    observations = [await _observed(lab, scenario) for scenario in scenarios]
    observations[1] = observations[1].model_copy(update={"status": "FAILED", "passed": False})

    report = lab.build_report("wf-local-stage3", "Local fixture", scenarios, observations)

    assert report.executed_scenarios == 2
    assert report.passed_scenarios == 1
    assert report.failed_scenarios == 1
    assert report.reliability_score == 40.0
    assert report.score_breakdown.is_complete is True


def test_untrusted_duplicate_and_unexpected_observations_are_incomplete():
    lab = ReliabilityLabService()
    scenarios = [_scenario("case-1"), _scenario("case-2")]
    fabricated = ScenarioResult(
        scenario_id="case-1", category="normal", stress_vector="LOCAL_FIXTURE",
        expected_handling="SUCCESS", status="PASSED", passed=True,
    )
    unexpected = ScenarioResult(
        scenario_id="not-required", category="normal", stress_vector="LOCAL_FIXTURE",
        expected_handling="SUCCESS", status="PASSED", passed=True,
    )

    report = lab.build_report("wf-local-stage3", "Local fixture", scenarios, [fabricated, fabricated, unexpected])

    assert report.reliability_score is None
    assert report.executed_scenarios == 0
    assert report.blocked_scenarios == 1
    assert report.not_run_scenarios == 1
    assert "duplicate observation IDs" in (report.score_withheld_reason or "")
    assert "unexpected observation IDs" in (report.score_withheld_reason or "")


def test_generated_only_and_all_blocked_reports_never_score():
    lab = ReliabilityLabService()
    scenarios = [_scenario("case-1"), _scenario("case-2")]

    generated_only = lab.build_report("wf-local-stage3", "Local fixture", scenarios)
    blocked = lab.build_report(
        "wf-local-stage3",
        "Local fixture",
        scenarios,
        [
            ScenarioResult(
                scenario_id=scenario.scenario_id,
                category=scenario.category,
                stress_vector=scenario.stress_vector,
                expected_handling=scenario.expected_handling,
                status="BLOCKED",
                blocked_reason="Local fixture executor unavailable",
            )
            for scenario in scenarios
        ],
    )

    assert generated_only.executed_scenarios == 0
    assert generated_only.not_run_scenarios == 2
    assert generated_only.reliability_score is None
    assert blocked.executed_scenarios == 0
    assert blocked.blocked_scenarios == 2
    assert blocked.reliability_score is None


@pytest.mark.asyncio
async def test_mixed_valid_pass_failed_and_blocked_observations_withhold_score():
    lab = ReliabilityLabService()
    scenarios = [_scenario("case-1"), _scenario("case-2"), _scenario("case-3")]
    passed = await _observed(lab, scenarios[0])
    failed = (await _observed(lab, scenarios[1])).model_copy(update={"status": "FAILED", "passed": False})
    blocked = ScenarioResult(
        scenario_id=scenarios[2].scenario_id,
        category=scenarios[2].category,
        stress_vector=scenarios[2].stress_vector,
        expected_handling=scenarios[2].expected_handling,
        status="BLOCKED",
        blocked_reason="Fixture execution unavailable",
    )

    report = lab.build_report("wf-local-stage3", "Local fixture", scenarios, [passed, failed, blocked])

    assert report.executed_scenarios == 2
    assert report.passed_scenarios == 1
    assert report.failed_scenarios == 1
    assert report.blocked_scenarios == 1
    assert report.reliability_score is None
    assert report.score_breakdown.is_complete is False

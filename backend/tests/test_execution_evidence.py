import asyncio

import pytest

from app.schemas.reliability import ReliabilityScenario
from app.schemas.testing import TypedOutputAssertion
from app.services.reliability import ReliabilityLabService
from app.services.reliability.execution_adapter import ExecutionResult, FixtureExecutor, IWorkflowExecutor
from app.services.reliability.reliability_lab import compute_scenario_definition_digest


SNAPSHOT_ID = "fixture-snapshot-stage2"


def _scenario(assertion: TypedOutputAssertion | None = None, expected_handling: str = "SUCCESS") -> ReliabilityScenario:
    assertions = [assertion] if assertion else [
        TypedOutputAssertion(assertion_type="execution_status", expected_value="SUCCESS"),
        TypedOutputAssertion(assertion_type="exact_value", target_field="result", expected_value="ok"),
    ]
    return ReliabilityScenario(
        scenario_id="rel-evidence-1", name="Evidence fixture", description="Bounded local fixture",
        category="normal", stress_vector="FIXTURE", sample_input={"input": "redacted"},
        expected_handling=expected_handling, typed_assertions=assertions,
    )


def _evidence(scenario: ReliabilityScenario, **updates) -> ExecutionResult:
    values = {
        "status": "COMPLETED", "output_data": {"result": "ok"},
        "execution_id": "fixture-run-stage2", "snapshot_id": SNAPSHOT_ID,
        "case_id": scenario.scenario_id, "definition_digest": compute_scenario_definition_digest(scenario),
        "duration_ms": 0.0, "evidence_source": "injected_fixture",
    }
    values.update(updates)
    return ExecutionResult(**values)


async def _execute(scenario: ReliabilityScenario, result: ExecutionResult, snapshot_id: str | None = SNAPSHOT_ID):
    return await ReliabilityLabService().execute_scenario(
        scenario=scenario,
        workflow_id="wf-stage2",
        executor=FixtureExecutor({"wf-stage2": result}),
        timeout_seconds=1,
        expected_snapshot_id=snapshot_id,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("updates", "reason"),
    [
        ({"execution_id": None}, "execution ID"),
        ({"snapshot_id": "other-snapshot"}, "snapshot identity"),
        ({"case_id": "other-case"}, "selected test case"),
        ({"definition_digest": "not-the-definition"}, "definition digest"),
        ({"duration_ms": None}, "measured duration"),
        ({"duration_ms": -0.1}, "finite and non-negative"),
        ({"duration_ms": float("nan")}, "finite and non-negative"),
        ({"output_data": None}, "actual output"),
    ],
)
async def test_invalid_execution_evidence_blocks_before_assertion_evaluation(updates, reason):
    scenario = _scenario()
    result = await _execute(scenario, _evidence(scenario, **updates))

    assert result.status == "BLOCKED"
    assert reason in (result.blocked_reason or "")
    assert result.assertion_results == []


@pytest.mark.asyncio
async def test_valid_zero_duration_evidence_passes_and_wrong_output_fails():
    scenario = _scenario()
    passing = await _execute(scenario, _evidence(scenario, duration_ms=0.0))
    failing = await _execute(scenario, _evidence(scenario, output_data={"result": "wrong"}))

    assert passing.status == "PASSED"
    assert failing.status == "FAILED"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "result",
    [
        lambda scenario: _evidence(scenario, status="TIMEOUT", error="deadline", error_code="TIMEOUT"),
        lambda scenario: _evidence(scenario, status="FAILED", error="engine failed", error_code="ENGINE_INVOCATION_FAILED"),
        lambda scenario: _evidence(scenario, status="FAILED", error="interrupted", error_code="EXECUTION_INTERRUPTED"),
        lambda scenario: _evidence(scenario, status="FAILED", error="provider down", error_code="PROVIDER_FAILURE", is_provider_failure=True),
        lambda scenario: _evidence(scenario, status="HUMAN_APPROVAL_PAUSED", approval_paused=True),
    ],
)
async def test_infrastructure_and_incomplete_results_are_blocked(result):
    scenario = _scenario()
    observed = await _execute(scenario, result(scenario))

    assert observed.status == "BLOCKED"
    assert observed.passed is None


@pytest.mark.asyncio
async def test_legitimate_safe_rejection_requires_actual_error_evidence():
    scenario = _scenario(
        TypedOutputAssertion(assertion_type="safe_rejection", expected_value="SAFE_REJECTION"),
        expected_handling="SAFE_REJECTION",
    )
    valid = await _execute(
        scenario,
        _evidence(scenario, status="SAFE_REJECTION", output_data=None, error="Input rejected by workflow rule"),
    )
    missing_error = await _execute(
        scenario,
        _evidence(scenario, status="SAFE_REJECTION", output_data=None, error=None),
    )

    assert valid.status == "PASSED"
    assert missing_error.status == "BLOCKED"


@pytest.mark.asyncio
async def test_missing_expected_snapshot_identity_blocks_even_with_other_fixture_data():
    scenario = _scenario()
    observed = await _execute(scenario, _evidence(scenario), snapshot_id=None)

    assert observed.status == "BLOCKED"
    assert "Expected immutable workflow snapshot identity" in (observed.blocked_reason or "")


@pytest.mark.asyncio
async def test_raised_timeout_remains_blocked():
    class SlowFixture(IWorkflowExecutor):
        async def execute(self, workflow_id, input_payload, expectation=None):
            await asyncio.sleep(10)
            raise AssertionError("unreachable")

    scenario = _scenario()
    observed = await ReliabilityLabService().execute_scenario(
        scenario=scenario, workflow_id="wf-stage2", executor=SlowFixture(), timeout_seconds=0.01,
        expected_snapshot_id=SNAPSHOT_ID,
    )

    assert observed.status == "BLOCKED"
    assert "timed out" in (observed.blocked_reason or "").lower()

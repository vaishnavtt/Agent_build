"""Controlled execution of Member 5 generated test cases."""
from datetime import datetime, timezone
from typing import List, Optional

from app.schemas.reliability import ReliabilityScenario, ScenarioResult
from app.schemas.testing import TestCaseSchema
from app.schemas.testing_execution import GeneratedTestExecutionResult, GeneratedTestRunResponse
from app.services.reliability.execution_adapter import FixtureExecutor, IWorkflowExecutor, Member4EngineAdapter
from app.services.reliability.reliability_lab import ReliabilityLabService
from app.services.testing import compute_test_definition_digest


_CATEGORY_MAP = {
    "normal": "normal", "invalid": "robustness", "boundary": "edge",
    "conditional": "edge", "approval": "edge", "edge": "edge",
}


def _expected_handling(case: TestCaseSchema) -> str:
    if case.expected_outcome == "SUCCESS":
        return "SUCCESS"
    if case.expected_outcome == "SAFE_REJECTION":
        return "SAFE_REJECTION"
    return "GRACEFUL_HANDLING"


def _execution_mode(executor: IWorkflowExecutor) -> str:
    if isinstance(executor, FixtureExecutor):
        return "injected_fixture"
    if isinstance(executor, Member4EngineAdapter):
        return "member4_engine" if executor.is_available else "unavailable"
    return "member4_engine"


class GeneratedTestExecutionService:
    """Adapts generated tests to Reliability Lab's evidence-safe executor."""

    def __init__(self, lab: Optional[ReliabilityLabService] = None) -> None:
        self._lab = lab or ReliabilityLabService()

    @staticmethod
    def _scenario(case: TestCaseSchema) -> ReliabilityScenario:
        return ReliabilityScenario(
            scenario_id=case.test_case_id,
            name=case.name,
            description=case.description,
            category=_CATEGORY_MAP[case.category],
            stress_vector=f"GENERATED_TEST_{case.category.upper()}",
            sample_input=case.sample_input,
            expected_handling=_expected_handling(case),
            criterion_id=case.criterion_id,
            requirement_id=case.requirement_id,
            source_scenario_id=case.source_scenario_id,
            typed_assertions=case.typed_assertions,
            deterministic_verifiable=case.deterministic_verifiable,
            verification_limitation=case.verification_limitation,
            requirement_source=("caller_provided_structured" if case.generation_source == "structured_requirement" else "heuristic_fallback"),
        )

    @staticmethod
    def _result(case: TestCaseSchema, executed: ScenarioResult) -> GeneratedTestExecutionResult:
        return GeneratedTestExecutionResult(
            test_case_id=case.test_case_id,
            criterion_id=case.criterion_id,
            requirement_id=case.requirement_id,
            source_scenario_id=case.source_scenario_id,
            sample_input=case.sample_input,
            typed_assertions=case.typed_assertions,
            deterministic_verifiable=case.deterministic_verifiable,
            verification_limitation=case.verification_limitation,
            status=executed.status if executed.status != "NOT_RUN" else "BLOCKED",
            passed=executed.passed,
            assertion_results=executed.assertion_results,
            actual_output=executed.actual_output,
            actual_status=executed.actual_handling,
            execution_id=executed.execution_id,
            workflow_snapshot_id=executed.workflow_snapshot_id,
            duration_ms=executed.duration_ms,
            error_message=executed.error_message,
            error_code=executed.error_code,
            blocked_reason=executed.blocked_reason,
            evidence_source=executed.evidence_source,
        )

    async def run(
        self,
        workflow_id: str,
        workflow_name: str,
        cases: List[TestCaseSchema],
        executor: IWorkflowExecutor,
        timeout_seconds: float,
        expected_snapshot_id: Optional[str] = None,
    ) -> GeneratedTestRunResponse:
        results: List[GeneratedTestExecutionResult] = []
        for case in cases:
            if not case.deterministic_verifiable:
                results.append(GeneratedTestExecutionResult(
                    test_case_id=case.test_case_id,
                    criterion_id=case.criterion_id,
                    requirement_id=case.requirement_id,
                    source_scenario_id=case.source_scenario_id,
                    sample_input=case.sample_input,
                    typed_assertions=case.typed_assertions,
                    deterministic_verifiable=False,
                    verification_limitation=case.verification_limitation,
                    status="BLOCKED",
                    blocked_reason=case.verification_limitation or "Test has no deterministic typed assertion.",
                ))
                continue
            executed = await self._lab.execute_scenario(
                scenario=self._scenario(case), workflow_id=workflow_id,
                executor=executor, timeout_seconds=timeout_seconds,
                expected_snapshot_id=expected_snapshot_id,
                expected_definition_digest=compute_test_definition_digest(case),
            )
            results.append(self._result(case, executed))

        passed = sum(item.status == "PASSED" for item in results)
        failed = sum(item.status == "FAILED" for item in results)
        blocked = sum(item.status == "BLOCKED" for item in results)
        executed_count = passed + failed
        summary = (
            f"Executed {executed_count}/{len(results)} generated test(s): {passed} passed, "
            f"{failed} failed, {blocked} blocked."
        )
        if blocked:
            summary += " Blocked results are not execution successes."
        return GeneratedTestRunResponse(
            workflow_id=workflow_id, workflow_name=workflow_name,
            generated_at=datetime.now(timezone.utc), execution_mode=_execution_mode(executor),
            total_tests=len(results), executed_tests=executed_count, passed_tests=passed,
            failed_tests=failed, blocked_tests=blocked, test_cases=cases, results=results, summary=summary,
        )

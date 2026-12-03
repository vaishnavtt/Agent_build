import asyncio
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from app.schemas.reliability import (
    AssertionEvaluationResult,
    FailureDiagnosticPayload,
    FailureType,
    ReliabilityCategory,
    ReliabilityReport,
    ReliabilityScenario,
    ScenarioResult,
)
from app.schemas.testing import StructuredRequirementsInput
from app.services.reliability.assertion_evaluator import AssertionEvaluator
from app.services.reliability.execution_adapter import (
    ExecutionEvidenceExpectation,
    ExecutionResult,
    FixtureExecutor,
    IWorkflowExecutor,
    Member4EngineAdapter,
    validate_execution_evidence,
)
from app.services.reliability.reliability_scorer import ReliabilityScorer
from app.services.reliability.scenario_generator import ReliabilityScenarioGenerator
from app.services.testing import compute_definition_digest


def compute_scenario_definition_digest(scenario: ReliabilityScenario) -> str:
    """Bind a scenario's selected inputs/assertions without serialising observations."""
    return compute_definition_digest({
        "schema": "agentforge.member5.reliability-scenario.v1",
        "case_id": scenario.scenario_id,
        "requirement_id": scenario.requirement_id,
        "criterion_id": scenario.criterion_id,
        "source_scenario_id": scenario.source_scenario_id,
        "category": scenario.category,
        "stress_vector": scenario.stress_vector,
        "sample_input": scenario.sample_input,
        "expected_handling": scenario.expected_handling,
        "typed_assertions": [item.model_dump(exclude_none=False) for item in scenario.typed_assertions],
        "deterministic_verifiable": scenario.deterministic_verifiable,
        "verification_limitation": scenario.verification_limitation,
    })


def _map_failure_type(res: ScenarioResult) -> FailureType:
    if res.critical_defect == "UNHANDLED_CRASH":
        return "UNCAUGHT_EXCEPTION"
    if res.critical_defect == "TIMEOUT_VIOLATION":
        return "TIMEOUT"
    if res.critical_defect == "CORRUPTED_OUTPUT":
        return "CORRUPTED_OUTPUT"
    if res.category == "robustness":
        return "ROBUSTNESS_BREACH"
    return "EXECUTION_FAILURE"


def _resolve_execution_mode(
    executor: IWorkflowExecutor,
) -> str:
    if isinstance(executor, FixtureExecutor):
        return "injected_fixture"
    if isinstance(executor, Member4EngineAdapter):
        return "member4_engine" if executor.is_available else "unavailable"
    return "member4_engine"


def _has_validated_execution_observation(result: ScenarioResult) -> bool:
    """True only for a terminal result produced by the controlled execution path."""
    return (
        result.status in ("PASSED", "FAILED")
        and bool(getattr(result, "_controlled_execution_evidence", False))
    )


def _mark_validated_execution_observation(result: ScenarioResult) -> ScenarioResult:
    """Keep validated provenance internal rather than expanding public schemas."""
    result._controlled_execution_evidence = True
    return result


class ReliabilityLabService:
    """Coordinates reliability scenario generation, deterministic scoring, and report synthesis."""

    def __init__(self) -> None:
        self._scenario_generator = ReliabilityScenarioGenerator()
        self._scorer = ReliabilityScorer()
        self._evaluator = AssertionEvaluator()

    def generate_scenarios(
        self,
        nodes: List[Dict[str, Any]],
        edges: List[Dict[str, Any]],
        requirement: Optional[str] = None,
        workflow_name: str = "Workflow",
        structured_requirements: Optional[StructuredRequirementsInput] = None,
    ) -> Tuple[Dict[ReliabilityCategory, List[ReliabilityScenario]], str, bool]:
        return self._scenario_generator.generate(
            nodes=nodes,
            edges=edges,
            requirement=requirement,
            workflow_name=workflow_name,
            structured_requirements=structured_requirements,
        )

    async def run_scenarios(
        self,
        workflow_id: str,
        workflow_name: str,
        nodes: List[Dict[str, Any]],
        edges: List[Dict[str, Any]],
        executor: IWorkflowExecutor,
        requirement: Optional[str] = None,
        max_scenarios: int = 20,
        timeout_seconds: float = 10.0,
        structured_requirements: Optional[StructuredRequirementsInput] = None,
        expected_snapshot_id: Optional[str] = None,
    ) -> ReliabilityReport:
        """Execute reliability scenarios through the provided executor and return a full report.

        Design rules enforced here:
        - Score is withheld (reliability_score=None) if ANY scenario is BLOCKED or the
          engine is unavailable (Member4EngineAdapter always returns EXECUTOR_UNAVAILABLE).
        - Provider failures are classified as BLOCKED, not safe rejections.
        - Human approval pauses are NOT counted as successful execution.
        - All scenarios start as NOT_RUN; status changes only after real execution evidence.
        - FixtureExecutor results are labelled 'injected_fixture' in evidence_source.
        """
        grouped, input_type, input_required = self.generate_scenarios(
            nodes=nodes,
            edges=edges,
            requirement=requirement,
            workflow_name=workflow_name,
            structured_requirements=structured_requirements,
        )

        all_scenarios: List[ReliabilityScenario] = [
            s for cat in grouped.values() for s in cat
        ][:max_scenarios]

        execution_mode = _resolve_execution_mode(executor)
        now = datetime.now(timezone.utc)
        scenario_results: List[ScenarioResult] = []

        for scenario in all_scenarios:
            result = await self._execute_one(
                scenario=scenario,
                workflow_id=workflow_id,
                executor=executor,
                timeout_seconds=timeout_seconds,
                expected_snapshot_id=expected_snapshot_id,
            )
            scenario_results.append(result)

        # Withhold score unless every generated scenario has genuine terminal
        # evidence.  Partial execution must never look perfectly reliable.
        any_blocked = any(r.status == "BLOCKED" for r in scenario_results)
        any_not_run = any(r.status == "NOT_RUN" for r in scenario_results)
        engine_unavailable = isinstance(executor, Member4EngineAdapter) and not executor.is_available
        score_withheld = any_blocked or any_not_run or engine_unavailable

        # Build counts (BLOCKED does NOT count as executed)
        executed = sum(1 for r in scenario_results if _has_validated_execution_observation(r))
        not_run = sum(1 for r in scenario_results if r.status == "NOT_RUN")
        blocked_count = sum(1 for r in scenario_results if r.status == "BLOCKED")
        passed = sum(1 for r in scenario_results if r.status == "PASSED")
        failed = sum(1 for r in scenario_results if r.status == "FAILED")

        # Score computation — withheld when blocked
        if score_withheld:
            score_breakdown = self._scorer.score(scenario_results, require_validated_evidence=True)
            score_breakdown = score_breakdown.model_copy(update={"final_score": None})
            if engine_unavailable:
                withheld_reason = (
                    "Member 4 execution engine is not available on the local member-5 branch. "
                    "Reliability score cannot be published without real execution evidence."
                )
            elif any_blocked:
                withheld_reason = (
                    f"{blocked_count} scenario(s) BLOCKED (timeout/provider failure/unavailable). "
                    "Reliability score withheld — partial results do not represent full reliability."
                )
            else:
                withheld_reason = (
                    f"{not_run} scenario(s) NOT_RUN. Reliability score withheld until all generated "
                    "scenarios have genuine execution evidence."
                )
        else:
            score_breakdown = self._scorer.score(scenario_results, require_validated_evidence=True)
            withheld_reason = None

        # Build failure diagnostics for FAILED (not BLOCKED) scenarios
        scenario_by_id = {s.scenario_id: s for s in all_scenarios}
        failure_diagnostics: List[FailureDiagnosticPayload] = []
        for res in scenario_results:
            if res.status == "FAILED":
                scen = scenario_by_id.get(res.scenario_id)
                failure_diagnostics.append(
                    FailureDiagnosticPayload(
                        workflow_id=workflow_id,
                        scenario_id=res.scenario_id,
                        category=res.category,
                        stress_vector=res.stress_vector,
                        failure_type=_map_failure_type(res),
                        failing_node_id=res.failing_node_id,
                        failing_node_type=res.failing_node_type,
                        input_payload=scen.sample_input if scen else {},
                        expected_handling=res.expected_handling,
                        actual_handling=res.actual_handling,
                        actual_output=res.actual_output,
                        error_message=res.error_message,
                        stack_trace=res.stack_trace,
                        timestamp=now,
                    )
                )

        # Build summary string
        if engine_unavailable:
            summary = (
                f"Generated {len(all_scenarios)} reliability scenario(s); "
                "execution engine unavailable (member-5 branch). "
                "All scenarios BLOCKED. Reliability score withheld."
            )
        elif score_withheld:
            summary = (
                f"Executed {executed}/{len(all_scenarios)} scenarios: "
                f"{passed} passed, {failed} failed, {blocked_count} blocked. "
                "Reliability score withheld due to blocked scenarios."
            )
        elif executed == 0:
            summary = (
                f"Generated {len(all_scenarios)} reliability scenarios; "
                "0 executed. Reliability score cannot be calculated until execution."
            )
        else:
            summary = (
                f"Executed {executed}/{len(all_scenarios)} scenarios: "
                f"{passed} passed, {failed} failed. "
                f"Reliability score: {score_breakdown.final_score}."
            )

        return ReliabilityReport(
            workflow_id=workflow_id,
            workflow_name=workflow_name,
            execution_mode=execution_mode,
            generated_at=now,
            total_scenarios=len(all_scenarios),
            executed_scenarios=executed,
            not_run_scenarios=not_run,
            blocked_scenarios=blocked_count,
            passed_scenarios=passed,
            failed_scenarios=failed,
            reliability_score=None if score_withheld else score_breakdown.final_score,
            score_withheld_reason=withheld_reason,
            score_breakdown=score_breakdown,
            scenario_results=scenario_results,
            failure_diagnostics=failure_diagnostics,
            summary=summary,
        )

    async def _execute_one(
        self,
        scenario: ReliabilityScenario,
        workflow_id: str,
        executor: IWorkflowExecutor,
        timeout_seconds: float,
        expected_snapshot_id: Optional[str] = None,
        expected_definition_digest: Optional[str] = None,
    ) -> ScenarioResult:
        """Execute a single scenario; classify as BLOCKED on timeout or provider failure."""
        if not scenario.deterministic_verifiable:
            return ScenarioResult(
                scenario_id=scenario.scenario_id, category=scenario.category,
                stress_vector=scenario.stress_vector, expected_handling=scenario.expected_handling,
                criterion_id=scenario.criterion_id, requirement_id=scenario.requirement_id,
                sample_input=scenario.sample_input, typed_assertions=scenario.typed_assertions,
                status="BLOCKED",
                blocked_reason=scenario.verification_limitation or "Scenario has no deterministic typed assertion.",
                evidence_source="none",
            )
        definition_digest = expected_definition_digest or compute_scenario_definition_digest(scenario)
        try:
            exec_result: ExecutionResult = await asyncio.wait_for(
                executor.execute(
                    workflow_id,
                    scenario.sample_input,
                    expectation=ExecutionEvidenceExpectation(
                        case_id=scenario.scenario_id,
                        definition_digest=definition_digest,
                        expected_snapshot_id=expected_snapshot_id,
                        typed_assertions=scenario.typed_assertions,
                    ),
                ),
                timeout=timeout_seconds,
            )
        except asyncio.TimeoutError:
            return ScenarioResult(
                scenario_id=scenario.scenario_id,
                category=scenario.category,
                stress_vector=scenario.stress_vector,
                expected_handling=scenario.expected_handling,
                criterion_id=scenario.criterion_id,
                requirement_id=scenario.requirement_id,
                sample_input=scenario.sample_input,
                typed_assertions=scenario.typed_assertions,
                status="BLOCKED",
                blocked_reason="Execution timed out before returning a result.",
                evidence_source="none",
                critical_defect="TIMEOUT_VIOLATION",
            )
        except Exception as exc:  # noqa: BLE001
            return ScenarioResult(
                scenario_id=scenario.scenario_id,
                category=scenario.category,
                stress_vector=scenario.stress_vector,
                expected_handling=scenario.expected_handling,
                criterion_id=scenario.criterion_id,
                requirement_id=scenario.requirement_id,
                sample_input=scenario.sample_input,
                typed_assertions=scenario.typed_assertions,
                status="BLOCKED",
                blocked_reason=f"Executor raised an unexpected exception: {exc}",
                evidence_source="none",
            )

        # Engine unavailable, infrastructure failures, and incomplete terminal
        # states are BLOCKED rather than safe workflow rejections.
        if exec_result.error_code == "EXECUTOR_UNAVAILABLE":
            return ScenarioResult(
                scenario_id=scenario.scenario_id,
                category=scenario.category,
                stress_vector=scenario.stress_vector,
                expected_handling=scenario.expected_handling,
                criterion_id=scenario.criterion_id,
                requirement_id=scenario.requirement_id,
                sample_input=scenario.sample_input,
                typed_assertions=scenario.typed_assertions,
                status="BLOCKED",
                blocked_reason=exec_result.error or "Execution engine unavailable.",
                evidence_source="none",
            )

        if exec_result.status == "TIMEOUT" or exec_result.is_timeout:
            return ScenarioResult(
                scenario_id=scenario.scenario_id, category=scenario.category,
                stress_vector=scenario.stress_vector, expected_handling=scenario.expected_handling,
                criterion_id=scenario.criterion_id, requirement_id=scenario.requirement_id,
                sample_input=scenario.sample_input, typed_assertions=scenario.typed_assertions,
                status="BLOCKED", blocked_reason="Execution returned a timeout/incomplete terminal result.",
                error_code=exec_result.error_code, evidence_source=exec_result.evidence_source,
                critical_defect="TIMEOUT_VIOLATION",
            )

        if exec_result.error_code in ("ENGINE_INVOCATION_FAILED", "EXECUTION_INTERRUPTED", "NON_TERMINAL"):
            return ScenarioResult(
                scenario_id=scenario.scenario_id, category=scenario.category,
                stress_vector=scenario.stress_vector, expected_handling=scenario.expected_handling,
                criterion_id=scenario.criterion_id, requirement_id=scenario.requirement_id,
                sample_input=scenario.sample_input, typed_assertions=scenario.typed_assertions,
                status="BLOCKED", blocked_reason="Execution infrastructure did not produce a terminal workflow result.",
                error_code=exec_result.error_code, evidence_source=exec_result.evidence_source,
            )

        # Provider/credential failure → BLOCKED (not safe rejection)
        is_provider_failure = (
            exec_result.is_provider_failure
            or exec_result.error_code in ("PROVIDER_FAILURE", "CREDENTIAL_ERROR")
        )
        if exec_result.status in ("TIMEOUT", "FAILED") and is_provider_failure:
            return ScenarioResult(
                scenario_id=scenario.scenario_id,
                category=scenario.category,
                stress_vector=scenario.stress_vector,
                expected_handling=scenario.expected_handling,
                criterion_id=scenario.criterion_id,
                requirement_id=scenario.requirement_id,
                sample_input=scenario.sample_input,
                typed_assertions=scenario.typed_assertions,
                status="BLOCKED",
                blocked_reason=(
                    f"Provider/credential failure (error_code='{exec_result.error_code}'). "
                    "Cannot determine safe-rejection vs genuine failure."
                ),
                error_code=exec_result.error_code,
                evidence_source=exec_result.evidence_source,
            )

        # Human approval paused → BLOCKED (must NOT count as success)
        if exec_result.status == "HUMAN_APPROVAL_PAUSED" or exec_result.approval_paused:
            return ScenarioResult(
                scenario_id=scenario.scenario_id,
                category=scenario.category,
                stress_vector=scenario.stress_vector,
                expected_handling=scenario.expected_handling,
                criterion_id=scenario.criterion_id,
                requirement_id=scenario.requirement_id,
                sample_input=scenario.sample_input,
                typed_assertions=scenario.typed_assertions,
                status="BLOCKED",
                blocked_reason="Execution paused awaiting human approval — cannot evaluate outcome.",
                evidence_source=exec_result.evidence_source,
            )

        evidence_error = validate_execution_evidence(
            exec_result,
            ExecutionEvidenceExpectation(
                case_id=scenario.scenario_id,
                definition_digest=definition_digest,
                expected_snapshot_id=expected_snapshot_id,
                typed_assertions=scenario.typed_assertions,
            ),
        )
        if evidence_error:
            return ScenarioResult(
                scenario_id=scenario.scenario_id, category=scenario.category,
                stress_vector=scenario.stress_vector, expected_handling=scenario.expected_handling,
                criterion_id=scenario.criterion_id, requirement_id=scenario.requirement_id,
                sample_input=scenario.sample_input, typed_assertions=scenario.typed_assertions,
                status="BLOCKED", blocked_reason=evidence_error,
                error_message=exec_result.error, error_code=exec_result.error_code,
                execution_id=exec_result.execution_id, workflow_snapshot_id=exec_result.snapshot_id,
                duration_ms=exec_result.duration_ms, evidence_source=exec_result.evidence_source,
            )

        # ── Evaluate typed assertions ─────────────────────────────────────────
        assertion_results: List[AssertionEvaluationResult] = []
        for assertion in scenario.typed_assertions:
            ar = self._evaluator.evaluate(assertion, exec_result)
            assertion_results.append(ar)

        # Overall scenario pass/fail
        # Scenario passes if:
        #   - no typed assertions → evaluate against expected_handling
        #   - has typed assertions → ALL must pass
        if scenario.typed_assertions:
            all_assertions_passed = all(ar.passed for ar in assertion_results)
            scenario_passed = all_assertions_passed
        else:
            # Heuristic: compare actual execution outcome to expected_handling
            if scenario.expected_handling == "SUCCESS":
                scenario_passed = exec_result.status == "COMPLETED"
            elif scenario.expected_handling == "SAFE_REJECTION":
                scenario_passed = exec_result.status not in ("COMPLETED",) and not is_provider_failure
            else:  # GRACEFUL_HANDLING
                scenario_passed = exec_result.status not in ("TIMEOUT",) and not exec_result.is_timeout

        final_status: str = "PASSED" if scenario_passed else "FAILED"

        actual_handling: Optional[str] = exec_result.status

        return _mark_validated_execution_observation(ScenarioResult(
            scenario_id=scenario.scenario_id,
            category=scenario.category,
            stress_vector=scenario.stress_vector,
            expected_handling=scenario.expected_handling,
            actual_handling=actual_handling,
            status=final_status,
            passed=scenario_passed,
            actual_output=exec_result.output_data,
            error_message=exec_result.error,
            error_code=exec_result.error_code,
            execution_id=exec_result.execution_id,
            workflow_snapshot_id=exec_result.snapshot_id,
            duration_ms=exec_result.duration_ms,
            criterion_id=scenario.criterion_id,
            requirement_id=scenario.requirement_id,
            sample_input=scenario.sample_input,
            typed_assertions=scenario.typed_assertions,
            assertion_results=assertion_results,
            evidence_source=exec_result.evidence_source,
        ))

    async def execute_scenario(
        self,
        scenario: ReliabilityScenario,
        workflow_id: str,
        executor: IWorkflowExecutor,
        timeout_seconds: float,
        expected_snapshot_id: Optional[str] = None,
        expected_definition_digest: Optional[str] = None,
    ) -> ScenarioResult:
        """Execute a pre-built scenario through the shared controlled path.

        Generated-test execution uses this method so timeout handling, provider
        failure classification, approval blocking, evidence preservation, and
        typed assertion evaluation cannot drift from Reliability Lab behavior.
        """
        return await self._execute_one(
            scenario=scenario,
            workflow_id=workflow_id,
            executor=executor,
            timeout_seconds=timeout_seconds,
            expected_snapshot_id=expected_snapshot_id,
            expected_definition_digest=expected_definition_digest,
        )

    def build_report(
        self,
        workflow_id: str,
        workflow_name: str,
        scenarios: List[ReliabilityScenario],
        supplied_results: Optional[List[ScenarioResult]] = None,
    ) -> ReliabilityReport:
        """Assemble a report from prior controlled-path observations only.

        This helper is intentionally conservative: API callers cannot supply
        results here, and even in-process callers must pass objects that were
        marked by ``_execute_one`` after evidence validation.  Missing,
        duplicate, and unexpected observations withhold the score.
        """
        supplied = list(supplied_results or [])
        observation_counts: Dict[str, int] = {}
        for result in supplied:
            observation_counts[result.scenario_id] = observation_counts.get(result.scenario_id, 0) + 1
        duplicate_ids = {scenario_id for scenario_id, count in observation_counts.items() if count > 1}
        scenario_by_id: Dict[str, ReliabilityScenario] = {
            s.scenario_id: s for s in scenarios
        }
        expected_ids = set(scenario_by_id)
        unexpected_ids = sorted({result.scenario_id for result in supplied} - expected_ids)
        result_by_id: Dict[str, ScenarioResult] = {
            result.scenario_id: result
            for result in supplied
            if observation_counts[result.scenario_id] == 1 and result.scenario_id in expected_ids
        }

        aligned_results: List[ScenarioResult] = []
        for scenario in scenarios:
            if scenario.scenario_id in duplicate_ids:
                aligned_results.append(
                    ScenarioResult(
                        scenario_id=scenario.scenario_id,
                        category=scenario.category,
                        stress_vector=scenario.stress_vector,
                        expected_handling=scenario.expected_handling,
                        status="BLOCKED",
                        passed=None,
                        blocked_reason="Duplicate execution observations for this scenario.",
                    )
                )
            elif scenario.scenario_id in result_by_id:
                res = result_by_id[scenario.scenario_id]
                if not _has_validated_execution_observation(res):
                    res = res.model_copy(update={
                        "status": "BLOCKED",
                        "passed": None,
                        "blocked_reason": "Observation was not produced by the controlled evidence-validation path.",
                    })
                elif res.status == "PASSED":
                    res = res.model_copy(update={"passed": True})
                elif res.status == "FAILED":
                    res = res.model_copy(update={"passed": False})
                else:
                    res = res.model_copy(update={"passed": None})
                aligned_results.append(res)
            else:
                aligned_results.append(
                    ScenarioResult(
                        scenario_id=scenario.scenario_id,
                        category=scenario.category,
                        stress_vector=scenario.stress_vector,
                        expected_handling=scenario.expected_handling,
                        status="NOT_RUN",
                        passed=None,
                    )
                )

        score_breakdown = self._scorer.score(aligned_results, require_validated_evidence=True)

        # BLOCKED does NOT count as executed
        executed = sum(1 for r in aligned_results if _has_validated_execution_observation(r))
        not_run = sum(1 for r in aligned_results if r.status == "NOT_RUN")
        blocked_count = sum(1 for r in aligned_results if r.status == "BLOCKED")
        passed = sum(1 for r in aligned_results if r.status == "PASSED")
        failed = sum(1 for r in aligned_results if r.status == "FAILED")

        now = datetime.now(timezone.utc)
        failure_diagnostics: List[FailureDiagnosticPayload] = []
        for res in aligned_results:
            if res.status == "FAILED":
                scen = scenario_by_id.get(res.scenario_id)
                failure_diagnostics.append(
                    FailureDiagnosticPayload(
                        workflow_id=workflow_id,
                        scenario_id=res.scenario_id,
                        category=res.category,
                        stress_vector=res.stress_vector,
                        failure_type=_map_failure_type(res),
                        failing_node_id=res.failing_node_id,
                        failing_node_type=res.failing_node_type,
                        input_payload=scen.sample_input if scen else {},
                        expected_handling=res.expected_handling,
                        actual_handling=res.actual_handling,
                        actual_output=res.actual_output,
                        error_message=res.error_message,
                        stack_trace=res.stack_trace,
                        timestamp=now,
                    )
                )

        report_integrity_errors: List[str] = []
        if duplicate_ids:
            report_integrity_errors.append(f"duplicate observation IDs: {', '.join(sorted(duplicate_ids))}")
        if unexpected_ids:
            report_integrity_errors.append(f"unexpected observation IDs: {', '.join(unexpected_ids)}")
        score_withheld = not score_breakdown.is_complete or bool(report_integrity_errors)
        if score_withheld:
            score_breakdown = score_breakdown.model_copy(update={"final_score": None, "is_complete": False})
            detail = "; ".join(report_integrity_errors)
            score_withheld_reason = (
                "Reliability score withheld because the report does not contain complete genuine "
                "PASSED or FAILED evidence for every generated scenario."
                + (f" Observation integrity error: {detail}." if detail else "")
            )
        else:
            score_withheld_reason = None

        if executed == 0 and blocked_count == 0:
            summary = (
                f"Generated {len(aligned_results)} reliability scenarios; "
                "0 executed (status: NOT_RUN). Reliability score cannot be calculated until execution."
            )
        elif score_withheld:
            summary = (
                f"Executed {executed}/{len(aligned_results)} scenarios: "
                f"{passed} passed, {failed} failed, {blocked_count} blocked, {not_run} not run. "
                "Reliability score withheld due to incomplete execution coverage."
            )
        else:
            summary = (
                f"Executed {executed}/{len(aligned_results)} scenarios: "
                f"{passed} passed, {failed} failed. "
                f"Reliability score: {score_breakdown.final_score}."
            )

        return ReliabilityReport(
            workflow_id=workflow_id,
            workflow_name=workflow_name,
            generated_at=now,
            total_scenarios=len(aligned_results),
            executed_scenarios=executed,
            not_run_scenarios=not_run,
            blocked_scenarios=blocked_count,
            passed_scenarios=passed,
            failed_scenarios=failed,
            reliability_score=None if score_withheld else score_breakdown.final_score,
            score_withheld_reason=score_withheld_reason,
            score_breakdown=score_breakdown,
            scenario_results=aligned_results,
            failure_diagnostics=failure_diagnostics,
            summary=summary,
        )

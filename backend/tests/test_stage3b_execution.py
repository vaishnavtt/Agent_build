"""
Stage 3B tests — Real Workflow Execution Integration (Member 5)

Tests cover:
 1.  Successful execution with correct output → PASSED
 2.  Successful execution with incorrect output (exact_value mismatch) → FAILED
 3.  Exact value mismatch assertion → FAILED
 4.  Missing required output fields → FAILED
 5.  Numeric boundary failure → FAILED
 6.  Length boundary failure → FAILED
 7.  Valid safe rejection → PASSED
 8.  Provider failure NOT counted as safe rejection → BLOCKED
 9.  Executor unavailable → all BLOCKED, score withheld
10.  Execution timeout → BLOCKED
11.  Missing execution evidence → never PASSED
12.  BLOCKED status preserved correctly
13.  Human approval paused → BLOCKED (not success)
14.  Conditional branch mismatch → FAILED
15.  Semantic-only assertion → UNVERIFIABLE_SEMANTIC (not PASSED)
16.  Structured criterion IDs preserved on ScenarioResult
17.  Candidate execution mode flag propagated
18.  Caller-supplied fabricated status rejected (extra='forbid')
19.  Run endpoint returns ReliabilityReport with BLOCKED and withheld score
20.  All scenarios NOT_RUN before execution (pre-execution state)
21.  output_type assertion passes for dict output
22.  output_type assertion fails for wrong type
23.  numeric_range assertion passes for in-range value
24.  approval_state assertion correctly requires PAUSED for paused execution
25.  score_withheld_reason populated when score is None
"""
import asyncio
import pytest
from pydantic import ValidationError
from fastapi.testclient import TestClient

from app.main import app
from app.schemas.reliability import (
    AssertionEvaluationResult,
    ReliabilityScenario,
    ReliabilityRunRequest,
    ScenarioResult,
)
from app.schemas.testing import TypedOutputAssertion
from app.services.reliability import ReliabilityLabService
from app.services.reliability.reliability_lab import compute_scenario_definition_digest
from app.services.reliability.assertion_evaluator import AssertionEvaluator
from app.services.reliability.execution_adapter import (
    ExecutionResult,
    FixtureExecutor,
    IWorkflowExecutor,
    Member4EngineAdapter,
)

client = TestClient(app)


# ── Shared helpers ─────────────────────────────────────────────────────────────

def _create_workflow(
    input_type: str = "text",
    required: bool = True,
    description: str = "Analyze support request.",
    valid: bool = True,
) -> str:
    nodes = [
        {
            "id": "input-1",
            "type": "customWorkflow",
            "data": {
                "label": "Workflow Input",
                "componentType": "Input",
                "config": {"inputType": input_type, "required": required},
            },
        },
        {
            "id": "llm-1",
            "type": "customWorkflow",
            "data": {
                "label": "Gemini Model",
                "componentType": "LLM",
                "config": {
                    "model": "gemini-1.5-pro",
                    "systemPrompt": "Analyze carefully." if valid else "",
                },
            },
        },
        {
            "id": "output-1",
            "type": "customWorkflow",
            "data": {
                "label": "Workflow Output",
                "componentType": "Output",
                "config": {"outputFormat": "markdown"},
            },
        },
    ]
    edges = [
        {
            "id": "e1",
            "source": "input-1",
            "target": "llm-1",
            "sourceHandle": "output",
            "targetHandle": "prompt",
        },
        {
            "id": "e2",
            "source": "llm-1",
            "target": "output-1",
            "sourceHandle": "response",
            "targetHandle": "input",
        },
    ]
    res = client.post(
        "/api/v1/workflows",
        json={
            "name": f"3B Test ({input_type})",
            "description": description,
            "version": "1.0.0",
            "nodes": nodes,
            "edges": edges,
        },
    )
    assert res.status_code == 201
    return res.json()["id"]


_NODES = [
    {
        "id": "input-1",
        "type": "customWorkflow",
        "data": {
            "label": "Workflow Input",
            "componentType": "Input",
            "config": {"inputType": "text", "required": True},
        },
    },
    {
        "id": "llm-1",
        "type": "customWorkflow",
        "data": {
            "label": "Gemini Model",
            "componentType": "LLM",
            "config": {"model": "gemini-1.5-pro", "systemPrompt": "Be helpful."},
        },
    },
    {
        "id": "output-1",
        "type": "customWorkflow",
        "data": {
            "label": "Workflow Output",
            "componentType": "Output",
            "config": {"outputFormat": "markdown"},
        },
    },
]
_EDGES = [
    {"id": "e1", "source": "input-1", "target": "llm-1", "sourceHandle": "output", "targetHandle": "prompt"},
    {"id": "e2", "source": "llm-1", "target": "output-1", "sourceHandle": "response", "targetHandle": "input"},
]


def _run_sync(coro):
    """Run an async coroutine synchronously in a test context."""
    return asyncio.get_event_loop().run_until_complete(coro)


# ── AssertionEvaluator unit tests ──────────────────────────────────────────────

class TestAssertionEvaluator:

    def _ok_result(self, **kwargs) -> ExecutionResult:
        defaults = dict(
            status="COMPLETED",
            output_data={"result": "ok", "score": 85, "category": "A"},
            evidence_source="injected_fixture",
        )
        defaults.update(kwargs)
        return ExecutionResult(**defaults)

    # Test 1 — exact_value PASSED
    def test_exact_value_match_passes(self):
        evaluator = AssertionEvaluator()
        assertion = TypedOutputAssertion(assertion_type="exact_value", target_field="result", expected_value="ok")
        result = evaluator.evaluate(assertion, self._ok_result())
        assert result.passed is True
        assert result.assertion_type == "exact_value"

    # Test 2 — exact_value FAILED (mismatch)
    def test_exact_value_mismatch_fails(self):
        evaluator = AssertionEvaluator()
        assertion = TypedOutputAssertion(assertion_type="exact_value", target_field="result", expected_value="wrong")
        result = evaluator.evaluate(assertion, self._ok_result())
        assert result.passed is False
        assert "mismatch" in (result.reason or "").lower()

    # Test 3 — required_fields: missing field → FAILED
    def test_missing_required_output_fields_fails(self):
        evaluator = AssertionEvaluator()
        assertion = TypedOutputAssertion(
            assertion_type="required_fields",
            required_fields=["result", "score", "missing_field"],
        )
        result = evaluator.evaluate(assertion, self._ok_result())
        assert result.passed is False
        assert "missing_field" in str(result.reason)

    # Test 4 — required_fields: all present → PASSED
    def test_required_fields_all_present_passes(self):
        evaluator = AssertionEvaluator()
        assertion = TypedOutputAssertion(
            assertion_type="required_fields",
            required_fields=["result", "score"],
        )
        result = evaluator.evaluate(assertion, self._ok_result())
        assert result.passed is True

    # Test 5 — numeric_range: boundary failure
    def test_numeric_range_below_min_fails(self):
        evaluator = AssertionEvaluator()
        assertion = TypedOutputAssertion(
            assertion_type="numeric_range",
            target_field="score",
            min_value=90.0,
            max_value=100.0,
        )
        result = evaluator.evaluate(assertion, self._ok_result())  # score=85
        assert result.passed is False
        assert "< min" in (result.reason or "")

    # Test 6 — numeric_range: in-range passes
    def test_numeric_range_in_range_passes(self):
        evaluator = AssertionEvaluator()
        assertion = TypedOutputAssertion(
            assertion_type="numeric_range",
            target_field="score",
            min_value=80.0,
            max_value=100.0,
        )
        result = evaluator.evaluate(assertion, self._ok_result())
        assert result.passed is True

    # Test 7 — length_range: failure
    def test_length_range_failure(self):
        evaluator = AssertionEvaluator()
        result_data = ExecutionResult(
            status="COMPLETED",
            output_data={"items": [1, 2, 3]},
            evidence_source="injected_fixture",
        )
        assertion = TypedOutputAssertion(
            assertion_type="length_range",
            target_field="items",
            min_value=5.0,
            max_value=100.0,
        )
        result = evaluator.evaluate(assertion, result_data)
        assert result.passed is False
        assert "< min" in (result.reason or "")

    # Test 8 — safe_rejection: valid PASSED (status!=COMPLETED, no provider failure)
    def test_valid_safe_rejection_passes(self):
        evaluator = AssertionEvaluator()
        exec_result = ExecutionResult(
            status="SAFE_REJECTION",
            error="Invalid input format",
            evidence_source="injected_fixture",
        )
        assertion = TypedOutputAssertion(assertion_type="safe_rejection")
        result = evaluator.evaluate(assertion, exec_result)
        assert result.passed is True

    # Test 9 — provider failure NOT counted as safe rejection
    def test_provider_failure_not_counted_as_safe_rejection(self):
        evaluator = AssertionEvaluator()
        exec_result = ExecutionResult(
            status="FAILED",
            error="API provider down",
            error_code="PROVIDER_FAILURE",
            is_provider_failure=True,
            evidence_source="injected_fixture",
        )
        assertion = TypedOutputAssertion(assertion_type="safe_rejection")
        result = evaluator.evaluate(assertion, exec_result)
        assert result.passed is False
        assert "provider" in (result.reason or "").lower()

    # Test 10 — semantic assertions are not representable as deterministic assertions
    def test_semantic_only_assertion_is_rejected_by_schema(self):
        with pytest.raises(ValidationError):
            TypedOutputAssertion(assertion_type="semantic_quality", expected_value="Accurate response")

    # Test 11 — no evidence → never PASSED
    def test_missing_evidence_never_passes(self):
        evaluator = AssertionEvaluator()
        exec_result = ExecutionResult(
            status="COMPLETED",
            output_data={"result": "ok"},
            evidence_source="none",  # No real evidence
        )
        assertions = (
            TypedOutputAssertion(assertion_type="exact_value", target_field="result", expected_value="ok"),
            TypedOutputAssertion(assertion_type="required_fields", required_fields=["result"]),
            TypedOutputAssertion(assertion_type="execution_status", expected_value="COMPLETED"),
        )
        for assertion in assertions:
            result = evaluator.evaluate(assertion, exec_result)
            assert result.passed is False, f"Should not pass with evidence_source='none', atype={assertion.assertion_type}"
            assert "evidence" in (result.reason or "").lower()

    # Test 12 — execution_status passes when status matches
    def test_execution_status_match_passes(self):
        evaluator = AssertionEvaluator()
        assertion = TypedOutputAssertion(assertion_type="execution_status", expected_value="COMPLETED")
        result = evaluator.evaluate(assertion, self._ok_result())
        assert result.passed is True

    # Test 13 — execution_status FAILED when status mismatch
    def test_execution_status_mismatch_fails(self):
        evaluator = AssertionEvaluator()
        assertion = TypedOutputAssertion(assertion_type="execution_status", expected_value="SAFE_REJECTION")
        result = evaluator.evaluate(assertion, self._ok_result())
        assert result.passed is False

    # Test 14 — approval_state PAUSED correctly detected
    def test_approval_state_paused_detected(self):
        evaluator = AssertionEvaluator()
        exec_result = ExecutionResult(
            status="HUMAN_APPROVAL_PAUSED",
            approval_paused=True,
            evidence_source="injected_fixture",
        )
        assertion = TypedOutputAssertion(
            assertion_type="approval_state", expected_approval_state="WAITING_FOR_APPROVAL"
        )
        result = evaluator.evaluate(assertion, exec_result)
        assert result.passed is True

    # Test 15 — approval_state: human approval paused is NOT counted as success
    def test_approval_paused_not_counted_as_success(self):
        evaluator = AssertionEvaluator()
        exec_result = ExecutionResult(
            status="HUMAN_APPROVAL_PAUSED",
            approval_paused=True,
            evidence_source="injected_fixture",
        )
        assertion = TypedOutputAssertion(
            assertion_type="approval_state", expected_approval_state="APPROVED"
        )
        result = evaluator.evaluate(assertion, exec_result)
        assert result.passed is False

    # Test 16 — output_type dict passes
    def test_output_type_dict_passes(self):
        evaluator = AssertionEvaluator()
        exec_result = ExecutionResult(
            status="COMPLETED",
            output_data={"nested": {"key": "value"}},
            evidence_source="injected_fixture",
        )
        assertion = TypedOutputAssertion(
            assertion_type="output_type",
            target_field="nested",
            expected_type="dict",
        )
        result = evaluator.evaluate(assertion, exec_result)
        assert result.passed is True

    # Test 17 — output_type wrong type fails
    def test_output_type_wrong_type_fails(self):
        evaluator = AssertionEvaluator()
        exec_result = ExecutionResult(
            status="COMPLETED",
            output_data={"score": 85},
            evidence_source="injected_fixture",
        )
        assertion = TypedOutputAssertion(
            assertion_type="output_type",
            target_field="score",
            expected_type="string",  # score is int
        )
        result = evaluator.evaluate(assertion, exec_result)
        assert result.passed is False

    # Test 18 — conditional_branch mismatch
    def test_conditional_branch_mismatch_fails(self):
        evaluator = AssertionEvaluator()
        exec_result = ExecutionResult(
            status="COMPLETED",
            output_data={},
            execution_trace=[{"branch_taken": "branch_b"}],
            evidence_source="injected_fixture",
        )
        assertion = TypedOutputAssertion(assertion_type="conditional_branch", expected_branch="branch_a")
        result = evaluator.evaluate(assertion, exec_result)
        assert result.passed is False
        assert "branch_b" in str(result.actual)

    # Test 19 — conditional_branch missing trace
    def test_conditional_branch_no_trace_fails(self):
        evaluator = AssertionEvaluator()
        exec_result = ExecutionResult(
            status="COMPLETED",
            output_data={},
            execution_trace=[],
            evidence_source="injected_fixture",
        )
        assertion = TypedOutputAssertion(assertion_type="conditional_branch", expected_branch="branch_a")
        result = evaluator.evaluate(assertion, exec_result)
        assert result.passed is False
        assert "No branch evidence" in (result.reason or "")


# ── ReliabilityLabService.run_scenarios integration tests ──────────────────────

class TestRunScenarios:

    def _make_lab(self):
        return ReliabilityLabService()

    # Test 20 — Executor unavailable → all BLOCKED, score withheld
    @pytest.mark.asyncio
    async def test_executor_unavailable_all_blocked_score_withheld(self):
        lab = self._make_lab()
        executor = Member4EngineAdapter()
        report = await lab.run_scenarios(
            workflow_id="wf-test",
            workflow_name="Test WF",
            nodes=_NODES,
            edges=_EDGES,
            executor=executor,
            requirement="Process text",
        )
        assert report.reliability_score is None
        assert report.score_withheld_reason is not None
        assert "engine" in report.score_withheld_reason.lower() or "unavailable" in report.score_withheld_reason.lower()
        assert report.blocked_scenarios > 0
        assert report.executed_scenarios == 0
        assert report.execution_mode == "unavailable"
        # All results must be BLOCKED (never PASSED without evidence)
        for r in report.scenario_results:
            assert r.status == "BLOCKED", f"Expected BLOCKED, got {r.status} for {r.scenario_id}"
            assert r.evidence_source == "none"

    # Test 21 — Successful execution with correct output → PASSED
    @pytest.mark.asyncio
    async def test_successful_execution_with_correct_output(self):
        lab = self._make_lab()
        wf_id = "wf-pass"
        snapshot_id = "fixture-snapshot-pass"
        scenario = ReliabilityScenario(
            scenario_id="rel-fixture-pass", name="Typed fixture pass", description="Local only",
            category="normal", stress_vector="FIXTURE", sample_input={"input": "safe"},
            expected_handling="SUCCESS",
            typed_assertions=[
                TypedOutputAssertion(assertion_type="execution_status", expected_value="SUCCESS"),
                TypedOutputAssertion(assertion_type="exact_value", target_field="result", expected_value="Analysis complete"),
            ],
        )
        fixed_result = ExecutionResult(
            status="COMPLETED",
            output_data={"result": "Analysis complete"},
            execution_id="fixture-run-pass", snapshot_id=snapshot_id,
            case_id=scenario.scenario_id, definition_digest=compute_scenario_definition_digest(scenario),
            duration_ms=0.0,
            evidence_source="injected_fixture",
        )
        executor = FixtureExecutor({wf_id: fixed_result})
        result = await lab.execute_scenario(
            scenario=scenario, workflow_id=wf_id, executor=executor, timeout_seconds=1,
            expected_snapshot_id=snapshot_id,
        )
        assert result.status == "PASSED"
        assert result.evidence_source == "injected_fixture"

    # Test 22 — Execution timeout → BLOCKED
    @pytest.mark.asyncio
    async def test_execution_timeout_blocked(self):
        import asyncio as _asyncio

        class SlowExecutor(IWorkflowExecutor):
            async def execute(self, workflow_id, input_payload, expectation=None):
                await _asyncio.sleep(100)  # Way too long
                return ExecutionResult(status="COMPLETED", evidence_source="injected_fixture")

        lab = self._make_lab()
        scenario = ReliabilityScenario(
            scenario_id="rel-timeout", name="Timeout fixture", description="Local only",
            category="normal", stress_vector="FIXTURE", sample_input={"input": "safe"},
            expected_handling="SUCCESS",
            typed_assertions=[TypedOutputAssertion(assertion_type="execution_status", expected_value="SUCCESS")],
        )
        result = await lab.execute_scenario(
            scenario=scenario, workflow_id="wf-slow", executor=SlowExecutor(), timeout_seconds=0.2,
            expected_snapshot_id="fixture-timeout-snapshot",
        )
        assert result.status == "BLOCKED"
        assert "timed out" in (result.blocked_reason or "").lower()

    # Test 23 — Provider failure not classified as safe rejection
    @pytest.mark.asyncio
    async def test_provider_failure_not_safe_rejection(self):
        lab = self._make_lab()
        wf_id = "wf-provider-fail"
        pf_result = ExecutionResult(
            status="FAILED",
            error="Provider API unavailable",
            error_code="PROVIDER_FAILURE",
            is_provider_failure=True,
            evidence_source="injected_fixture",
        )
        executor = FixtureExecutor({wf_id: pf_result})
        report = await lab.run_scenarios(
            workflow_id=wf_id,
            workflow_name="Provider Fail WF",
            nodes=_NODES,
            edges=_EDGES,
            executor=executor,
            requirement="Test provider failure",
        )
        # Provider failures should be BLOCKED, not PASSED
        passed = [r for r in report.scenario_results if r.status == "PASSED"]
        assert len(passed) == 0, "Provider failures must NOT produce PASSED results"
        # Score should be withheld
        assert report.reliability_score is None

    # Test 24 — Human approval paused → BLOCKED (not success)
    @pytest.mark.asyncio
    async def test_waiting_for_human_approval_not_success(self):
        lab = self._make_lab()
        wf_id = "wf-approval"
        approval_result = ExecutionResult(
            status="HUMAN_APPROVAL_PAUSED",
            approval_paused=True,
            evidence_source="injected_fixture",
        )
        executor = FixtureExecutor({wf_id: approval_result})
        report = await lab.run_scenarios(
            workflow_id=wf_id,
            workflow_name="Approval WF",
            nodes=_NODES,
            edges=_EDGES,
            executor=executor,
            requirement="Test approval gate",
        )
        # Human approval paused must NOT be PASSED
        passed = [r for r in report.scenario_results if r.status == "PASSED"]
        assert len(passed) == 0, "HUMAN_APPROVAL_PAUSED must not count as PASSED"
        blocked = [r for r in report.scenario_results if r.status == "BLOCKED"]
        assert len(blocked) > 0

    # Test 25 — Structured criterion IDs preserved on ScenarioResult
    @pytest.mark.asyncio
    async def test_structured_criterion_ids_preserved(self):
        from app.schemas.testing import StructuredAcceptanceCriterionInput, StructuredRequirementsInput

        criteria = [
            StructuredAcceptanceCriterionInput(
                id="crit-1",
                requirement_id="req-1",
                criteria="Normal text processing succeeds",
            )
        ]
        structured = StructuredRequirementsInput(acceptance_criteria=criteria)
        lab = self._make_lab()
        wf_id = "wf-crit"
        fixed = ExecutionResult(
            status="COMPLETED",
            output_data={"result": "Analysis complete"},
            evidence_source="injected_fixture",
        )
        executor = FixtureExecutor({wf_id: fixed})
        report = await lab.run_scenarios(
            workflow_id=wf_id,
            workflow_name="Criterion WF",
            nodes=_NODES,
            edges=_EDGES,
            executor=executor,
            requirement="Structured requirements test",
            structured_requirements=structured,
        )
        # At least some results should carry criterion_id from structured requirements
        criterion_ids = [r.criterion_id for r in report.scenario_results if r.criterion_id]
        assert len(criterion_ids) >= 1

    # Test 26 — Score withheld reason populated when score is None
    @pytest.mark.asyncio
    async def test_score_withheld_reason_populated(self):
        lab = self._make_lab()
        executor = Member4EngineAdapter()
        report = await lab.run_scenarios(
            workflow_id="wf-sw",
            workflow_name="Score Withheld WF",
            nodes=_NODES,
            edges=_EDGES,
            executor=executor,
        )
        assert report.reliability_score is None
        assert report.score_withheld_reason is not None
        assert len(report.score_withheld_reason) > 10

    # Test 27 — All scenarios are NOT_RUN before any execution
    def test_all_statuses_not_run_before_execution(self):
        lab = self._make_lab()
        grouped, _, _ = lab.generate_scenarios(
            nodes=_NODES,
            edges=_EDGES,
            requirement="Pre-execution state test",
        )
        for cat, scenarios in grouped.items():
            for s in scenarios:
                assert s.status == "NOT_RUN", f"Expected NOT_RUN, got {s.status} for {s.scenario_id}"

    # Test 28 — FixtureExecutor stamps injected_fixture evidence_source
    @pytest.mark.asyncio
    async def test_fixture_executor_evidence_source_stamped(self):
        fixed = ExecutionResult(status="COMPLETED", evidence_source="none")
        executor = FixtureExecutor({"wf-x": fixed})
        result = await executor.execute("wf-x", {})
        assert result.evidence_source == "injected_fixture"

    # Test 29 — Member4EngineAdapter always returns EXECUTOR_UNAVAILABLE
    @pytest.mark.asyncio
    async def test_member4_engine_adapter_returns_unavailable(self):
        adapter = Member4EngineAdapter()
        result = await adapter.execute("any-wf", {"input": "test"})
        assert result.error_code == "EXECUTOR_UNAVAILABLE"
        assert result.status == "FAILED"
        assert result.evidence_source == "none"


# ── API endpoint tests ─────────────────────────────────────────────────────────

class TestRunEndpoint:

    # Test 30 — Run endpoint returns ReliabilityReport with blocked/withheld score
    def test_run_endpoint_returns_blocked_report(self):
        wf_id = _create_workflow()
        try:
            res = client.post(f"/api/v1/workflows/{wf_id}/reliability/run")
            assert res.status_code == 200
            body = res.json()
            # Schema fields present
            assert "workflow_id" in body
            assert "execution_mode" in body
            assert "blocked_scenarios" in body
            assert "score_withheld_reason" in body
            assert "scenario_results" in body
            # Engine unavailable → score withheld
            assert body["reliability_score"] is None
            assert body["execution_mode"] == "unavailable"
            assert body["blocked_scenarios"] > 0
            assert body["score_withheld_reason"] is not None
        finally:
            client.delete(f"/api/v1/workflows/{wf_id}")

    # Test 31 — Run endpoint 404 on missing workflow
    def test_run_endpoint_404_for_missing_workflow(self):
        res = client.post("/api/v1/workflows/nonexistent-wf-123/reliability/run")
        assert res.status_code == 404

    # Test 32 — Run endpoint 400 on invalid workflow
    def test_run_endpoint_400_for_invalid_workflow(self):
        invalid_wf_id = _create_workflow(valid=False)
        try:
            res = client.post(f"/api/v1/workflows/{invalid_wf_id}/reliability/run")
            assert res.status_code == 400
            assert "validation_errors" in res.json()["detail"]
        finally:
            client.delete(f"/api/v1/workflows/{invalid_wf_id}")

    # Test 33 — Caller-supplied fabricated status rejected (extra='forbid')
    def test_caller_fabricated_status_rejected(self):
        # ReliabilityRunRequest with extra='forbid' should reject unknown fields
        import json as _json
        from pydantic import ValidationError
        with pytest.raises(ValidationError):
            ReliabilityRunRequest(**{
                "max_scenarios": 5,
                "injected_status": "PASSED",   # Fabricated field → rejected
                "scenario_results": [{"status": "PASSED"}],  # Fabricated
            })

    # Test 34 — Run endpoint accepts valid ReliabilityRunRequest body
    def test_run_endpoint_accepts_valid_request_body(self):
        wf_id = _create_workflow()
        try:
            res = client.post(
                f"/api/v1/workflows/{wf_id}/reliability/run",
                json={"max_scenarios": 5, "timeout_seconds": 5.0},
            )
            assert res.status_code == 200
            body = res.json()
            assert body["total_scenarios"] <= 5
        finally:
            client.delete(f"/api/v1/workflows/{wf_id}")

    # Test 35 — Scenarios endpoint (pre-existing) still returns NOT_RUN
    def test_scenarios_endpoint_still_returns_not_run(self):
        wf_id = _create_workflow()
        try:
            res = client.post(f"/api/v1/workflows/{wf_id}/reliability/scenarios")
            assert res.status_code == 200
            body = res.json()
            for cat_scenarios in body["scenarios_by_category"].values():
                for s in cat_scenarios:
                    assert s["status"] == "NOT_RUN"
        finally:
            client.delete(f"/api/v1/workflows/{wf_id}")

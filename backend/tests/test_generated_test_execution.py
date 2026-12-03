import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.main import app
from app.schemas.testing import TestCaseSchema as GeneratedCase, TypedOutputAssertion
from app.schemas.testing_execution import GeneratedTestRunRequest
from app.services.reliability.execution_adapter import ExecutionResult, FixtureExecutor, Member4EngineAdapter
from app.services.testing import compute_test_definition_digest
from app.services.testing.test_execution_service import GeneratedTestExecutionService


client = TestClient(app)


def _case(expected: str = "expected") -> GeneratedCase:
    return GeneratedCase(
        test_case_id="tc-exact-output",
        name="Exact output test",
        description="Checks the exact result value.",
        category="normal",
        sample_input={"input": "safe fixture input"},
        expected_behavior="Return the expected result.",
        expected_outcome="SUCCESS",
        typed_assertions=[
            TypedOutputAssertion(assertion_type="execution_status", expected_value="SUCCESS"),
            TypedOutputAssertion(assertion_type="exact_value", target_field="result", expected_value=expected),
        ],
    )


@pytest.mark.asyncio
async def test_generated_test_execution_preserves_identity_and_fails_wrong_output():
    service = GeneratedTestExecutionService()
    case = _case()
    snapshot_id = "fixture-snapshot-generated"
    executor = FixtureExecutor({
        "wf-generated": ExecutionResult(
            status="COMPLETED", output_data={"result": "wrong"},
            execution_id="fixture-run-wrong-output", snapshot_id=snapshot_id,
            case_id=case.test_case_id, definition_digest=compute_test_definition_digest(case), duration_ms=0.0,
        ),
    })

    report = await service.run(
        "wf-generated", "Generated", [case], executor, timeout_seconds=1,
        expected_snapshot_id=snapshot_id,
    )

    assert report.execution_mode == "injected_fixture"
    assert report.total_tests == 1
    assert report.failed_tests == 1
    result = report.results[0]
    assert result.test_case_id == "tc-exact-output"
    assert result.sample_input == {"input": "safe fixture input"}
    assert result.status == "FAILED"
    assert result.passed is False
    assert any(not assertion.passed for assertion in result.assertion_results)


@pytest.mark.asyncio
async def test_generated_test_execution_blocks_unavailable_engine_without_success():
    report = await GeneratedTestExecutionService().run(
        "wf-generated", "Generated", [_case()], Member4EngineAdapter(), timeout_seconds=1,
    )

    assert report.execution_mode == "unavailable"
    assert report.executed_tests == 0
    assert report.passed_tests == 0
    assert report.blocked_tests == 1
    assert report.results[0].status == "BLOCKED"
    assert report.results[0].evidence_source == "none"


def _create_workflow(source_handle: str = "output") -> str:
    nodes = [
        {"id": "input", "type": "customWorkflow", "data": {"label": "Input", "componentType": "Input", "config": {"inputType": "text", "required": True}}},
        {"id": "llm", "type": "customWorkflow", "data": {"label": "LLM", "componentType": "LLM", "config": {"model": "gemini-1.5-pro", "systemPrompt": "Analyze."}}},
        {"id": "output", "type": "customWorkflow", "data": {"label": "Output", "componentType": "Output", "config": {"outputFormat": "markdown"}}},
    ]
    edges = [
        {"id": "e1", "source": "input", "target": "llm", "sourceHandle": source_handle, "targetHandle": "prompt"},
        {"id": "e2", "source": "llm", "target": "output", "sourceHandle": "response", "targetHandle": "input"},
    ]
    response = client.post("/api/v1/workflows", json={
        "name": "Generated test execution", "description": "Process text", "version": "1.0.0", "nodes": nodes, "edges": edges,
    })
    assert response.status_code == 201
    return response.json()["id"]


def test_generated_test_run_endpoint_returns_blocked_evidence_not_fabricated_success():
    workflow_id = _create_workflow()
    try:
        response = client.post(f"/api/v1/workflows/{workflow_id}/tests/run", json={"max_tests": 5})
        assert response.status_code == 200
        body = response.json()
        assert body["execution_mode"] == "unavailable"
        assert body["passed_tests"] == 0
        assert body["blocked_tests"] == body["total_tests"]
        assert all(item["status"] == "BLOCKED" for item in body["results"])
    finally:
        client.delete(f"/api/v1/workflows/{workflow_id}")


def test_generated_test_run_endpoint_rejects_invalid_named_source_handle_before_execution(monkeypatch):
    workflow_id = _create_workflow(source_handle="invalid_output_port")

    def unexpected_execution(*args, **kwargs):
        raise AssertionError("generated test execution must not start after failed pre-flight validation")

    monkeypatch.setattr(GeneratedTestExecutionService, "run", unexpected_execution)
    try:
        response = client.post(f"/api/v1/workflows/{workflow_id}/tests/run", json={})

        assert response.status_code == 400
        validation_errors = response.json()["detail"]["validation_errors"]
        assert any(
            error["issue_type"] == "INVALID_SOURCE_HANDLE"
            and error["affected_connection_id"] == "e1"
            and "invalid_output_port" in error["message"]
            for error in validation_errors
        )
    finally:
        client.delete(f"/api/v1/workflows/{workflow_id}")


def test_generated_test_run_request_rejects_caller_statuses():
    with pytest.raises(ValidationError):
        GeneratedTestRunRequest(max_tests=1, status="PASSED")

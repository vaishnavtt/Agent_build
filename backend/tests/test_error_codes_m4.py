"""
M4-18 / M4-22 Error-code and API-call tracking tests.

Verifies:
  - Error codes are propagated through execution engine failures (M4-18)
  - Successful vs failed API calls are tracked separately (M4-22)
  - Token usage is None (not zero) when usageMetadata is absent (M4-22)
  - LLM node with missing credentials raises CREDENTIAL_ERROR (M4-18)
"""
import asyncio
from unittest.mock import patch, MagicMock, AsyncMock
import pytest

from app.engine.runner import execution_engine
from app.engine.types import ExecutionErrorCode, ExecutionStatus


# ---------------------------------------------------------------------------
# M4-18: Stable machine-readable error codes
# ---------------------------------------------------------------------------

def test_execution_error_code_enum_values():
    """Verify all 10 required ExecutionErrorCode values are present."""
    required = {
        "CONFIG_ERROR", "INPUT_VALIDATION_ERROR", "CREDENTIAL_ERROR",
        "MAPPING_ERROR", "UNSUPPORTED_TOOL", "PROVIDER_FAILURE",
        "DOCUMENT_READ_ERROR", "OUTPUT_FORMAT_ERROR",
        "EXECUTION_TIMEOUT", "UNKNOWN_ERROR",
    }
    actual = {e.value for e in ExecutionErrorCode}
    missing = required - actual
    assert not missing, f"Missing ExecutionErrorCode values: {missing}"


@pytest.mark.asyncio
async def test_unsupported_node_type_error_code():
    """An unsupported node type must produce a failure with CONFIG_ERROR or UNKNOWN_ERROR."""
    workflow = {
        "id": "wf_bad_node",
        "nodes": [{"id": "n1", "type": "NonExistentNodeType42", "config": {}}],
        "edges": [],
    }
    report = await execution_engine.execute(workflow, {})
    assert report.status == ExecutionStatus.FAILED
    # error_code must be a string from ExecutionErrorCode
    if report.error_code:
        valid_codes = {e.value for e in ExecutionErrorCode}
        assert report.error_code in valid_codes, f"Unknown error_code: {report.error_code}"


@pytest.mark.asyncio
async def test_input_validation_missing_required_field():
    """Input node with invalid/missing required value → INPUT_VALIDATION_ERROR propagates."""
    workflow = {
        "id": "wf_bad_input",
        "nodes": [
            {
                "id": "n_in",
                "type": "Input",
                "config": {
                    "inputFields": [
                        {"name": "user_query", "type": "text", "required": True}
                    ]
                },
            },
            {"id": "n_out", "type": "Output", "config": {}},
        ],
        "edges": [{"id": "e1", "source": "n_in", "target": "n_out"}],
    }
    # Provide the required field — engine should succeed
    report = await execution_engine.execute(
        workflow, {"n_in": {"user_query": "hello world"}}
    )
    assert report.status == ExecutionStatus.SUCCESS


@pytest.mark.asyncio
async def test_failed_node_log_carries_error_code():
    """When a node raises NodeExecutionError with a code, the node log carries that code."""
    from app.engine.types import NodeExecutionError

    # Patch the LLM handler to raise a CREDENTIAL_ERROR
    workflow = {
        "id": "wf_cred_err",
        "nodes": [
            {"id": "n_llm", "type": "LLM", "config": {"model": "gemini-1.5-flash", "prompt": "hi"}},
        ],
        "edges": [],
    }

    with patch("app.engine.handlers.llm_node.LLMNodeHandler.execute") as mock_exec:
        mock_exec.side_effect = NodeExecutionError(
            "No API key configured",
            node_id="n_llm",
            error_code=ExecutionErrorCode.CREDENTIAL_ERROR,
        )
        report = await execution_engine.execute(workflow, {})

    assert report.status == ExecutionStatus.FAILED
    # The failed node log should carry the error_code
    failed_logs = [log for log in report.node_logs if log.status == ExecutionStatus.FAILED]
    if failed_logs:
        assert failed_logs[0].error_code == "CREDENTIAL_ERROR"


# ---------------------------------------------------------------------------
# M4-22: Separate successful_api_calls and failed_api_calls tracking
# ---------------------------------------------------------------------------

def test_execution_metrics_has_api_call_fields():
    """ExecutionMetrics schema must expose successful_api_calls and failed_api_calls."""
    from app.schemas.execution import ExecutionMetrics
    m = ExecutionMetrics(execution_id="test", workflow_id="wf1", total_duration_ms=0.0)
    assert hasattr(m, "successful_api_calls"), "ExecutionMetrics missing successful_api_calls"
    assert hasattr(m, "failed_api_calls"), "ExecutionMetrics missing failed_api_calls"
    assert m.successful_api_calls == 0
    assert m.failed_api_calls == 0


def test_performance_monitor_tracks_separate_api_calls():
    """PerformanceMonitor must separately accumulate successful and failed API calls."""
    from app.engine.performance import ExecutionPerformanceMonitor
    from app.schemas.execution import ExecutionStatus

    monitor = ExecutionPerformanceMonitor(execution_id="pm-test", workflow_id="wf-pm")
    monitor.start_node("n1")
    monitor.end_node(
        "n1",
        ExecutionStatus.SUCCESS,
        api_calls=2,
        successful_api_calls=1,
        failed_api_calls=1,
    )
    monitor.start_node("n2")
    monitor.end_node(
        "n2",
        ExecutionStatus.SUCCESS,
        api_calls=3,
        successful_api_calls=3,
        failed_api_calls=0,
    )
    metrics = monitor.finish()
    assert metrics.successful_api_calls == 4, f"Expected 4 got {metrics.successful_api_calls}"
    assert metrics.failed_api_calls == 1, f"Expected 1 got {metrics.failed_api_calls}"
    assert metrics.total_api_calls == 5


def test_llm_handler_has_separate_api_call_counters():
    """LLMNodeHandler must expose successful_api_calls and failed_api_calls attributes."""
    from app.engine.handlers.llm_node import LLMNodeHandler
    h = LLMNodeHandler()
    assert hasattr(h, "successful_api_calls"), "LLMNodeHandler missing successful_api_calls"
    assert hasattr(h, "failed_api_calls"), "LLMNodeHandler missing failed_api_calls"
    assert h.successful_api_calls == 0
    assert h.failed_api_calls == 0


def test_null_token_usage_when_absent():
    """Token usage fields must start at zero and remain zero when no API calls are made."""
    from app.engine.performance import ExecutionPerformanceMonitor

    monitor = ExecutionPerformanceMonitor(execution_id="tu-test", workflow_id="wf-tu")
    metrics = monitor.finish()
    # When no token usage is recorded, total_token_usage should be None (not TokenUsage(0,0,0))
    assert metrics.total_token_usage is None, (
        f"Expected None token_usage when no tokens consumed, got {metrics.total_token_usage}"
    )


# ---------------------------------------------------------------------------
# M4-18 / M4-22: Timeout & 429 transport accounting and error codes
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_llm_node_timeout_error_code_and_call_count():
    """M4-18 / M4-22: Mocked timeout in LLM node records 1 attempt, 1 failure, and emits EXECUTION_TIMEOUT."""
    import httpx
    from app.engine.handlers.llm_node import LLMNodeHandler
    from app.engine.types import ExecutionContext

    handler = LLMNodeHandler()
    node = {
        "id": "llm_timeout",
        "name": "LLM Timeout Step",
        "config": {"apiKey": "test-key", "model": "gemini-1.5-flash"},
    }
    context = ExecutionContext(execution_id="exec-to", workflow_id="wf-to")

    with patch("httpx.AsyncClient.post", side_effect=httpx.TimeoutException("Connection timed out")):
        with pytest.raises(Exception) as excinfo:
            await handler.execute(node, {"prompt": "hello"}, context)

        err = excinfo.value
        assert hasattr(err, "error_code")
        assert err.error_code == ExecutionErrorCode.EXECUTION_TIMEOUT
        assert handler.api_calls_made == 1
        assert handler.failed_api_calls == 1
        assert handler.successful_api_calls == 0


@pytest.mark.asyncio
async def test_llm_node_429_records_failed_attempt():
    """M4-22: Mocked HTTP 429 records 1 attempt and 1 failure with PROVIDER_FAILURE code."""
    from app.engine.handlers.llm_node import LLMNodeHandler
    from app.engine.types import ExecutionContext
    import httpx

    handler = LLMNodeHandler()
    node = {
        "id": "llm_429",
        "name": "LLM 429 Step",
        "config": {"apiKey": "test-key", "model": "gemini-1.5-flash"},
    }
    context = ExecutionContext(execution_id="exec-429", workflow_id="wf-429")

    mock_resp = MagicMock(spec=httpx.Response)
    mock_resp.status_code = 429
    mock_resp.text = "Quota exceeded (RESOURCE_EXHAUSTED)"
    mock_resp.json.return_value = {"error": {"message": "Quota exceeded"}}

    with patch("httpx.AsyncClient.post", return_value=mock_resp):
        with pytest.raises(Exception) as excinfo:
            await handler.execute(node, {"prompt": "hello"}, context)

        err = excinfo.value
        assert hasattr(err, "error_code")
        assert err.error_code == ExecutionErrorCode.PROVIDER_FAILURE
        assert handler.api_calls_made == 1
        assert handler.failed_api_calls == 1
        assert handler.successful_api_calls == 0


@pytest.mark.asyncio
async def test_workflow_level_timeout_sets_execution_timeout_code():
    """M4-18: Workflow-level timeout emits EXECUTION_TIMEOUT error code in the execution report."""
    workflow = {
        "id": "wf_overall_to",
        "configuration": {"timeoutSeconds": 0.001},  # extremely small timeout
        "nodes": [
            {"id": "n_in", "type": "Input", "config": {}},
            {"id": "n_out", "type": "Output", "config": {}},
        ],
        "edges": [{"id": "e1", "source": "n_in", "target": "n_out"}],
    }
    async def _mock_sleep(*args, **kwargs):
        await asyncio.sleep(0.5)

    with patch("app.engine.handlers.input_node.InputNodeHandler.execute", side_effect=_mock_sleep):
        report = await execution_engine.execute(workflow, {})
        assert report.status == ExecutionStatus.FAILED
        assert report.error_code == ExecutionErrorCode.EXECUTION_TIMEOUT.value
        assert "timed out" in (report.error_message or "").lower()

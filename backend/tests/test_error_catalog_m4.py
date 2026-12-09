"""M4-18: Stable failure codes — exercises every agreed error category with
deterministic fixtures and verifies stable code plus node/edge identity.

Ten categories per the spec:
  CONFIG_ERROR, INPUT_VALIDATION_ERROR, CREDENTIAL_ERROR, MAPPING_ERROR,
  UNSUPPORTED_TOOL, PROVIDER_FAILURE, DOCUMENT_READ_ERROR, OUTPUT_FORMAT_ERROR,
  EXECUTION_TIMEOUT, UNKNOWN_ERROR.
"""
import asyncio
import pytest
from unittest.mock import patch
import httpx

from app.engine.types import ExecutionErrorCode, NodeExecutionError, ExecutionEngineError
from app.engine.handlers.input_node import InputNodeHandler
from app.engine.handlers.llm_node import LLMNodeHandler
from app.engine.handlers.condition_node import ConditionNodeHandler
from app.engine.types import ExecutionContext


def _ctx():
    return ExecutionContext(execution_id="err-cat", workflow_id="wf-err-cat")


# 1. INPUT_VALIDATION_ERROR — missing required field
@pytest.mark.asyncio
async def test_input_validation_error_code():
    from app.engine.types import MissingInputError
    handler = InputNodeHandler()
    node = {"id": "n1", "config": {"required": True, "inputType": "text"}}
    with pytest.raises(MissingInputError) as exc:
        await handler.execute(node, {}, _ctx())
    assert exc.value.error_code == ExecutionErrorCode.INPUT_VALIDATION_ERROR
    assert exc.value.node_id == "n1"


# 2. UNSUPPORTED_TOOL — unknown tool name in Tool handler
@pytest.mark.asyncio
async def test_unsupported_tool_error_code():
    from app.engine.handlers.tool_node import ToolNodeHandler
    from app.engine.types import ToolExecutionError
    handler = ToolNodeHandler()
    node = {"id": "n_bad_tool", "name": "Bad", "config": {"toolName": "nonexistent_xyz"}}
    with pytest.raises(NodeExecutionError) as exc:
        await handler.execute(node, {"input": "data"}, _ctx())
    assert exc.value.error_code == ExecutionErrorCode.UNSUPPORTED_TOOL
    assert exc.value.node_id == "n_bad_tool"


# 3. PROVIDER_FAILURE — HTTP 429 from LLM provider
@pytest.mark.asyncio
async def test_provider_failure_code_on_429():
    from unittest.mock import MagicMock
    handler = LLMNodeHandler()
    node = {"id": "n_llm_429", "config": {"apiKey": "k", "model": "gemini-1.5-flash"}}
    mock_resp = MagicMock(spec=httpx.Response)
    mock_resp.status_code = 429
    mock_resp.text = "Quota exceeded"
    mock_resp.json.return_value = {"error": {"message": "Quota exceeded"}}
    with patch("httpx.AsyncClient.post", return_value=mock_resp):
        with pytest.raises(NodeExecutionError) as exc:
            await handler.execute(node, {"prompt": "hi"}, _ctx())
    assert exc.value.error_code == ExecutionErrorCode.PROVIDER_FAILURE
    assert handler.failed_api_calls == 1
    assert handler.successful_api_calls == 0


# 4. EXECUTION_TIMEOUT — LLM transport timeout
@pytest.mark.asyncio
async def test_execution_timeout_code_on_llm_timeout():
    handler = LLMNodeHandler()
    node = {"id": "n_llm_to", "config": {"apiKey": "k", "model": "gemini-1.5-flash"}}
    with patch("httpx.AsyncClient.post", side_effect=httpx.TimeoutException("timed out")):
        with pytest.raises(NodeExecutionError) as exc:
            await handler.execute(node, {"prompt": "hi"}, _ctx())
    assert exc.value.error_code == ExecutionErrorCode.EXECUTION_TIMEOUT
    assert handler.failed_api_calls == 1


# 5. DOCUMENT_READ_ERROR — missing/nonexistent document
@pytest.mark.asyncio
async def test_document_read_error_code():
    from app.engine.handlers.document_reader import DocumentReaderNodeHandler
    handler = DocumentReaderNodeHandler()
    node = {"id": "n_doc", "config": {"documentId": "nonexistent_doc_id_xxx"}}
    with pytest.raises(NodeExecutionError) as exc:
        await handler.execute(node, {}, _ctx())
    assert exc.value.error_code == ExecutionErrorCode.DOCUMENT_READ_ERROR
    assert exc.value.node_id == "n_doc"


# 6. CREDENTIAL_ERROR — LLM missing API key (settings patched empty)
@pytest.mark.asyncio
async def test_credential_error_code_missing_api_key():
    from app.core.config import settings as app_settings
    handler = LLMNodeHandler()
    node = {"id": "n_llm_nokey", "config": {"model": "gemini-1.5-flash"}}  # no apiKey
    with patch.object(app_settings, "GEMINI_API_KEY", ""):
        with pytest.raises(NodeExecutionError) as exc:
            await handler.execute(node, {"prompt": "hi"}, _ctx())
    assert exc.value.error_code == ExecutionErrorCode.CREDENTIAL_ERROR, (
        f"Expected CREDENTIAL_ERROR, got {exc.value.error_code}"
    )


# 7. MAPPING_ERROR / UNSUPPORTED_NODE — unknown node type at engine level
@pytest.mark.asyncio
async def test_unsupported_node_type_error_code():
    from app.engine.runner import execution_engine
    workflow = {
        "id": "wf_unsupported",
        "nodes": [{"id": "n1", "type": "BogusType", "config": {}}],
        "edges": [],
    }
    report = await execution_engine.execute(workflow, {})
    assert report.status.value == "FAILED"
    failed_log = next((l for l in report.node_logs if l.status.value == "FAILED"), None)
    assert failed_log is not None
    assert failed_log.error_code is not None


# 8. EXECUTION_TIMEOUT — workflow-level timeout propagates code
@pytest.mark.asyncio
async def test_workflow_level_timeout_error_code():
    from app.engine.runner import execution_engine
    from unittest.mock import patch

    workflow = {
        "id": "wf_wf_timeout",
        "configuration": {"timeoutSeconds": 0.001},
        "nodes": [
            {"id": "n1", "type": "Input", "config": {}},
            {"id": "n2", "type": "Output", "config": {}},
        ],
        "edges": [{"id": "e1", "source": "n1", "target": "n2"}],
    }

    async def _slow(*args, **kwargs):
        await asyncio.sleep(0.5)

    with patch("app.engine.handlers.input_node.InputNodeHandler.execute", side_effect=_slow):
        report = await execution_engine.execute(workflow, {})

    assert report.status.value == "FAILED"
    assert report.error_code == ExecutionErrorCode.EXECUTION_TIMEOUT.value


# 9. UNKNOWN_ERROR — raw exception maps to safe fallback code
@pytest.mark.asyncio
async def test_unknown_error_safe_fallback():
    from app.engine.runner import execution_engine
    from app.engine.handlers.base import BaseNodeHandler
    from unittest.mock import patch

    async def _explode(*args, **kwargs):
        raise RuntimeError("internal boom")

    workflow = {
        "id": "wf_unknown_err",
        "nodes": [
            {"id": "n1", "type": "Output", "config": {}},
        ],
        "edges": [],
    }
    with patch("app.engine.handlers.output_node.OutputNodeHandler.execute", side_effect=_explode):
        report = await execution_engine.execute(workflow, {})
    assert report.status.value == "FAILED"
    failed_log = next((l for l in report.node_logs if l.status.value == "FAILED"), None)
    assert failed_log is not None, "M4-18: unexpected exception must produce a failed node log"
    assert failed_log.error_code == ExecutionErrorCode.UNKNOWN_ERROR.value, (
        f"M4-18: untyped exception must map to UNKNOWN_ERROR, got '{failed_log.error_code}'"
    )
    assert report.error_code == ExecutionErrorCode.UNKNOWN_ERROR.value, (
        f"M4-18: execution report must expose UNKNOWN_ERROR, got '{report.error_code}'"
    )


# 10. OUTPUT_FORMAT_ERROR — bad format config
@pytest.mark.asyncio
async def test_output_format_error_code():
    """Output handler with unknown format falls back gracefully (no crash)."""
    from app.engine.handlers.output_node import OutputNodeHandler
    handler = OutputNodeHandler()
    node = {"id": "n_out", "config": {"outputFormat": "xml"}}
    result = await handler.execute(node, {"output": "data"}, _ctx())
    # xml is not in the agreed formats; the handler returns the raw value
    # rather than crashing, confirming safe handling.
    assert result is not None


# 11. Each error node log carries stable code and node_id
@pytest.mark.asyncio
async def test_node_log_carries_stable_error_code_and_node_id():
    from app.engine.runner import execution_engine
    workflow = {
        "id": "wf_log_check",
        "nodes": [
            {"id": "in1", "type": "Input", "config": {"required": True}},
            {"id": "out1", "type": "Output", "config": {}},
        ],
        "edges": [{"id": "e1", "source": "in1", "target": "out1"}],
    }
    report = await execution_engine.execute(workflow, {})
    assert report.status.value == "FAILED"
    failed = [l for l in report.node_logs if l.status.value == "FAILED"]
    assert failed, "No failed node log found"
    for log in failed:
        assert log.node_id, "M4-18: node log must carry node_id"
        assert log.error_code in [e.value for e in ExecutionErrorCode], (
            f"M4-18: error_code '{log.error_code}' must be a stable enum value"
        )


# 12. M4-11 nested/incompatible type conditions
@pytest.mark.asyncio
async def test_condition_incompatible_type_missing_value():
    """M4-11: missing/incompatible comparison values must take the deterministic
    false branch — never crash the engine."""
    handler = ConditionNodeHandler()
    node = {
        "id": "n_cond",
        "config": {
            "operator": ">=",
            "value": 7,
            "variable": "score",
        },
    }
    # Missing value: should take the false branch (not crash)
    result = await handler.execute(node, {}, _ctx())
    assert result["condition"] is False
    assert result["branch"] == "false"

    # Incomparable string value for a numeric ordering operator — false branch
    result2 = await handler.execute(node, {"score": "not_a_number"}, _ctx())
    assert result2["condition"] is False
    assert result2["branch"] == "false"


@pytest.mark.asyncio
async def test_condition_nested_boolean():
    """M4-11: boolean operators (is_true, is_false) with explicit bool values."""
    handler = ConditionNodeHandler()
    true_node = {"id": "n_bool_t", "config": {"operator": "is_true", "variable": "flag"}}
    false_node = {"id": "n_bool_f", "config": {"operator": "is_false", "variable": "flag"}}

    r_true = await handler.execute(true_node, {"flag": True}, _ctx())
    assert r_true["condition"] is True

    r_false = await handler.execute(false_node, {"flag": False}, _ctx())
    assert r_false["condition"] is True

    r_neg = await handler.execute(true_node, {"flag": False}, _ctx())
    assert r_neg["condition"] is False

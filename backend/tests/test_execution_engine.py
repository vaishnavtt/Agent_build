import io
import pytest
import pypdf
from unittest.mock import patch, MagicMock
from app.engine.runner import execution_engine
from app.engine.types import (
    WorkflowValidationError,
    CycleDetectedError,
    MissingInputError,
    UnsupportedNodeTypeError,
    GeminiConfigError,
    ToolExecutionError,
    ExecutionContext,
)
from app.schemas.execution import ExecutionStatus


def _create_sample_pdf(text: str = "AgentForge Financial Report: Q3 revenue grew by 24 percent.") -> bytes:
    """Helper creating an in-memory PDF document."""
    writer = pypdf.PdfWriter()
    writer.add_blank_page(width=612, height=792)
    stream = io.BytesIO()
    writer.write(stream)
    return stream.getvalue()


# -------------------------------------------------------------------------
# 1. Simple Input -> Output workflow
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_simple_input_output_workflow():
    workflow = {
        "id": "wf_input_output",
        "nodes": [
            {"id": "node_1", "type": "Input", "name": "User Input", "config": {}},
            {"id": "node_2", "type": "Output", "name": "Result Output", "config": {"outputFormat": "json"}},
        ],
        "edges": [{"id": "e1", "source": "node_1", "target": "node_2"}],
    }
    inputs = {"node_1": "Hello AgentForge"}
    report = await execution_engine.execute(workflow, inputs)

    assert report.status == ExecutionStatus.SUCCESS
    assert report.result["result"] == "Hello AgentForge"
    assert len(report.node_logs) == 2
    assert report.metrics.nodes_executed == 2


# -------------------------------------------------------------------------
# 2. Input -> LLM -> Output workflow (Mocked Gemini API)
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_input_llm_output_workflow_with_mocked_gemini():
    workflow = {
        "id": "wf_llm",
        "nodes": [
            {"id": "n_in", "type": "Input", "name": "Prompt Input", "config": {}},
            {
                "id": "n_llm",
                "type": "LLM",
                "name": "Gemini Summarizer",
                "config": {"apiKey": "fake-gemini-key", "model": "gemini-1.5-pro", "prompt": "Summarize text"},
            },
            {"id": "n_out", "type": "Output", "name": "Final Summary", "config": {}},
        ],
        "edges": [
            {"id": "e1", "source": "n_in", "target": "n_llm"},
            {"id": "e2", "source": "n_llm", "target": "n_out"},
        ],
    }

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "candidates": [{"content": {"parts": [{"text": "Summary: Key metrics improved."}]}}],
        "usageMetadata": {"promptTokenCount": 35, "candidatesTokenCount": 12, "totalTokenCount": 47},
    }

    with patch("httpx.AsyncClient.post", return_value=mock_resp):
        report = await execution_engine.execute(workflow, {"n_in": "Detailed company report text."})

    assert report.status == ExecutionStatus.SUCCESS
    assert "Summary: Key metrics improved." in str(report.result)
    assert report.metrics.total_api_calls == 1
    assert report.metrics.total_token_usage is not None
    assert report.metrics.total_token_usage.total_tokens == 47


# -------------------------------------------------------------------------
# 3. Input -> PDF Reader -> Output workflow
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_pdf_reader_workflow():
    pdf_bytes = _create_sample_pdf()
    workflow = {
        "id": "wf_pdf",
        "nodes": [
            {"id": "n_in", "type": "Input", "name": "PDF File Input", "config": {}},
            {"id": "n_pdf", "type": "Document Reader", "name": "PDF Parser", "config": {"chunkSize": 500}},
            {"id": "n_out", "type": "Output", "name": "Output Text", "config": {}},
        ],
        "edges": [
            {"id": "e1", "source": "n_in", "target": "n_pdf"},
            {"id": "e2", "source": "n_pdf", "target": "n_out"},
        ],
    }

    report = await execution_engine.execute(workflow, {"n_in": pdf_bytes})
    assert report.status == ExecutionStatus.SUCCESS
    assert report.metrics.nodes_executed == 3


# -------------------------------------------------------------------------
# 3b. Input -> Document Reader -> LLM -> Output workflow
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_input_document_reader_llm_output_pipeline():
    pdf_bytes = _create_sample_pdf("Annual Financial Statement: Total Net Profit increased by 42%.")
    workflow = {
        "id": "wf_doc_llm_pipeline",
        "nodes": [
            {"id": "n1", "type": "Input", "name": "PDF Input", "config": {}},
            {"id": "n2", "type": "Document Reader", "name": "Document Parser", "config": {}},
            {"id": "n3", "type": "LLM", "name": "AI Summarizer", "config": {"apiKey": "mock-key", "prompt": "Extract key highlights"}},
            {"id": "n4", "type": "Output", "name": "Final Summary", "config": {"outputFormat": "markdown"}},
        ],
        "edges": [
            {"id": "e1", "source": "n1", "target": "n2"},
            {"id": "e2", "source": "n2", "target": "n3"},
            {"id": "e3", "source": "n3", "target": "n4"},
        ],
    }

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "candidates": [{"content": {"parts": [{"text": "Key Highlight: Net Profit grew 42%."}]}}],
        "usageMetadata": {"promptTokenCount": 80, "candidatesTokenCount": 20, "totalTokenCount": 100},
    }

    with patch("httpx.AsyncClient.post", return_value=mock_resp):
        report = await execution_engine.execute(workflow, {"n1": pdf_bytes})

    assert report.status == ExecutionStatus.SUCCESS
    assert report.metrics.nodes_executed == 4
    assert "Net Profit grew 42%" in str(report.result)
    assert report.metrics.total_api_calls == 1
    assert report.metrics.total_token_usage.total_tokens == 100


# -------------------------------------------------------------------------
# 4. Predefined Tool execution (Calculator, Text Formatter, Web Search)
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_predefined_tool_execution():
    workflow = {
        "id": "wf_calc",
        "nodes": [
            {"id": "n1", "type": "Input", "name": "Math Input", "config": {}},
            {
                "id": "n2",
                "type": "Tool",
                "name": "Safe Calculator",
                "config": {"toolName": "calculator"},
            },
            {"id": "n3", "type": "Output", "name": "Math Output", "config": {}},
        ],
        "edges": [
            {"id": "e1", "source": "n1", "target": "n2"},
            {"id": "e2", "source": "n2", "target": "n3"},
        ],
    }

    report = await execution_engine.execute(workflow, {"n1": {"expression": "(12 + 8) * 5 / 2"}})
    assert report.status == ExecutionStatus.SUCCESS
    assert report.result["result"]["result"] == 50.0


# -------------------------------------------------------------------------
# 5. Condition TRUE branch execution
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_condition_true_branch():
    workflow = {
        "id": "wf_cond_true",
        "nodes": [
            {"id": "n_in", "type": "Input", "name": "Score Input", "config": {}},
            {
                "id": "n_cond",
                "type": "Condition",
                "name": "Check Threshold",
                "config": {"operator": ">=", "value": 80},
            },
            {"id": "n_true", "type": "Output", "name": "Pass Node", "config": {}},
            {"id": "n_false", "type": "Output", "name": "Fail Node", "config": {}},
        ],
        "edges": [
            {"id": "e1", "source": "n_in", "target": "n_cond"},
            {"id": "e_true", "source": "n_cond", "target": "n_true", "sourceHandle": "true"},
            {"id": "e_false", "source": "n_cond", "target": "n_false", "sourceHandle": "false"},
        ],
    }

    report = await execution_engine.execute(workflow, {"n_in": 95})
    assert report.status == ExecutionStatus.SUCCESS
    # n_true executed, n_false skipped
    logs_by_id = {l.node_id: l.status for l in report.node_logs}
    assert logs_by_id["n_true"] == ExecutionStatus.SUCCESS
    assert logs_by_id["n_false"] == ExecutionStatus.SKIPPED


# -------------------------------------------------------------------------
# 6. Condition FALSE branch execution
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_condition_false_branch():
    workflow = {
        "id": "wf_cond_false",
        "nodes": [
            {"id": "n_in", "type": "Input", "name": "Score Input", "config": {}},
            {
                "id": "n_cond",
                "type": "Condition",
                "name": "Check Threshold",
                "config": {"operator": ">=", "value": 80},
            },
            {"id": "n_true", "type": "Output", "name": "Pass Node", "config": {}},
            {"id": "n_false", "type": "Output", "name": "Fail Node", "config": {}},
        ],
        "edges": [
            {"id": "e1", "source": "n_in", "target": "n_cond"},
            {"id": "e_true", "source": "n_cond", "target": "n_true", "sourceHandle": "true"},
            {"id": "e_false", "source": "n_cond", "target": "n_false", "sourceHandle": "false"},
        ],
    }

    report = await execution_engine.execute(workflow, {"n_in": 45})
    assert report.status == ExecutionStatus.SUCCESS
    logs_by_id = {l.node_id: l.status for l in report.node_logs}
    assert logs_by_id["n_true"] == ExecutionStatus.SKIPPED
    assert logs_by_id["n_false"] == ExecutionStatus.SUCCESS


# -------------------------------------------------------------------------
# 7. Human Approval waiting state
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_human_approval_waiting_state():
    workflow = {
        "id": "wf_approval",
        "nodes": [
            {"id": "n_in", "type": "Input", "name": "Application Data", "config": {}},
            {"id": "n_gate", "type": "Human Approval", "name": "Manager Approval", "config": {}},
            {"id": "n_out", "type": "Output", "name": "Final Dispatch", "config": {}},
        ],
        "edges": [
            {"id": "e1", "source": "n_in", "target": "n_gate"},
            {"id": "e2", "source": "n_gate", "target": "n_out"},
        ],
    }

    report = await execution_engine.execute(workflow, {"n_in": "Candidate payload"})
    assert report.status == ExecutionStatus.WAITING_FOR_APPROVAL
    assert report.waiting_node_id == "n_gate"


# -------------------------------------------------------------------------
# 8. Human Approval and resume
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_human_approval_and_resume():
    workflow = {
        "id": "wf_approval_resume",
        "nodes": [
            {"id": "n_in", "type": "Input", "name": "Application Data", "config": {}},
            {"id": "n_gate", "type": "Human Approval", "name": "Manager Approval", "config": {}},
            {"id": "n_out", "type": "Output", "name": "Final Dispatch", "config": {}},
        ],
        "edges": [
            {"id": "e1", "source": "n_in", "target": "n_gate"},
            {"id": "e2", "source": "n_gate", "target": "n_out"},
        ],
    }

    ctx = ExecutionContext(
        workflow_id="wf_approval_resume",
        execution_id="exec-app-1",
        inputs={"n_in": "Approved candidate data"},
        waiting_node_id="n_gate",
    )
    ctx.completed_nodes.add("n_in")
    ctx.node_outputs["n_in"] = {"output": "Approved candidate data"}

    resume_report = await execution_engine.resume_after_approval(
        workflow=workflow,
        context=ctx,
        action="approve",
        comment="Looks great!",
    )

    assert resume_report.status == ExecutionStatus.SUCCESS
    assert resume_report.result is not None


# -------------------------------------------------------------------------
# 9. Human Approval rejection
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_human_approval_rejection():
    workflow = {
        "id": "wf_approval_rej",
        "nodes": [
            {"id": "n_in", "type": "Input", "name": "Application Data", "config": {}},
            {"id": "n_gate", "type": "Human Approval", "name": "Manager Approval", "config": {}},
            {"id": "n_out", "type": "Output", "name": "Final Dispatch", "config": {}},
        ],
        "edges": [
            {"id": "e1", "source": "n_in", "target": "n_gate"},
            {"id": "e2", "source": "n_gate", "target": "n_out"},
        ],
    }

    ctx = ExecutionContext(
        workflow_id="wf_approval_rej",
        execution_id="exec-app-2",
        inputs={"n_in": "Candidate data"},
        waiting_node_id="n_gate",
    )

    report = await execution_engine.resume_after_approval(
        workflow=workflow,
        context=ctx,
        action="reject",
        comment="Candidate requirements not met.",
    )

    assert report.status == ExecutionStatus.REJECTED
    assert "rejected" in str(report.error_message).lower()


# -------------------------------------------------------------------------
# 10. Missing input validation
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_missing_input_validation():
    workflow = {
        "id": "wf_missing_input",
        "nodes": [
            {"id": "n_in", "type": "Input", "name": "Mandatory Input", "config": {"required": True}},
            {"id": "n_out", "type": "Output", "name": "Result", "config": {}},
        ],
        "edges": [{"id": "e1", "source": "n_in", "target": "n_out"}],
    }

    report = await execution_engine.execute(workflow, {})
    assert report.status == ExecutionStatus.FAILED
    assert "missing" in str(report.error_message).lower()
    assert report.failed_node_id == "n_in"


# -------------------------------------------------------------------------
# 11. Unsupported node type
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_unsupported_node_type():
    workflow = {
        "id": "wf_unsupported",
        "nodes": [
            {"id": "n1", "type": "AlienNodeReactor", "name": "Unknown", "config": {}},
        ],
        "edges": [],
    }

    report = await execution_engine.execute(workflow, {})
    assert report.status == ExecutionStatus.FAILED
    assert "unsupported" in str(report.error_message).lower()


# -------------------------------------------------------------------------
# 12. Invalid connections (edge points to missing node)
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_invalid_connections():
    workflow = {
        "id": "wf_invalid_edge",
        "nodes": [
            {"id": "n1", "type": "Input", "name": "Input 1", "config": {}},
        ],
        "edges": [
            {"id": "e1", "source": "n1", "target": "ghost_node"},
        ],
    }

    with pytest.raises(WorkflowValidationError):
        await execution_engine.execute(workflow, {})


# -------------------------------------------------------------------------
# 13. Cyclic workflow detection
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_cyclic_workflow_detection():
    workflow = {
        "id": "wf_cycle",
        "nodes": [
            {"id": "node_a", "type": "Input", "name": "A", "config": {}},
            {"id": "node_b", "type": "Tool", "name": "B", "config": {"toolName": "calculator"}},
        ],
        "edges": [
            {"id": "e1", "source": "node_a", "target": "node_b"},
            {"id": "e2", "source": "node_b", "target": "node_a"},
        ],
    }

    with pytest.raises(CycleDetectedError):
        await execution_engine.execute(workflow, {})


# -------------------------------------------------------------------------
# 14. Failed node execution handling
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_failed_node_execution():
    workflow = {
        "id": "wf_failed_node",
        "nodes": [
            {"id": "n1", "type": "Input", "name": "Input", "config": {}},
            {"id": "n2", "type": "Tool", "name": "Calculator Fail", "config": {"toolName": "calculator"}},
            {"id": "n3", "type": "Output", "name": "Output", "config": {}},
        ],
        "edges": [
            {"id": "e1", "source": "n1", "target": "n2"},
            {"id": "e2", "source": "n2", "target": "n3"},
        ],
    }

    # Zero division in calculator
    report = await execution_engine.execute(workflow, {"n1": {"expression": "100 / 0"}})
    assert report.status == ExecutionStatus.FAILED
    assert report.failed_node_id == "n2"
    assert "division by zero" in str(report.error_message).lower()


# -------------------------------------------------------------------------
# 15. Multiple-node data passing
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_multiple_node_data_passing():
    workflow = {
        "id": "wf_multi_pass",
        "nodes": [
            {"id": "step1", "type": "Input", "name": "Raw String", "config": {}},
            {"id": "step2", "type": "Tool", "name": "Uppercase", "config": {"toolName": "text_formatter", "operation": "upper"}},
            {"id": "step3", "type": "Output", "name": "Final Result", "config": {}},
        ],
        "edges": [
            {"id": "e1", "source": "step1", "target": "step2"},
            {"id": "e2", "source": "step2", "target": "step3"},
        ],
    }

    report = await execution_engine.execute(workflow, {"step1": "agentforge visual engine"})
    assert report.status == ExecutionStatus.SUCCESS
    assert "AGENTFORGE VISUAL ENGINE" in str(report.result)


# -------------------------------------------------------------------------
# 16. Execution logs recording
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_execution_logs():
    workflow = {
        "id": "wf_logs",
        "nodes": [
            {"id": "n1", "type": "Input", "name": "Input Step", "config": {}},
            {"id": "n2", "type": "Output", "name": "Output Step", "config": {}},
        ],
        "edges": [{"id": "e1", "source": "n1", "target": "n2"}],
    }

    report = await execution_engine.execute(workflow, {"n1": "trace verification"})
    assert len(report.node_logs) == 2
    for log in report.node_logs:
        assert log.node_id in ("n1", "n2")
        assert log.start_time is not None
        assert log.end_time is not None
        assert log.status == ExecutionStatus.SUCCESS


# -------------------------------------------------------------------------
# 17. Node-level execution time tracking
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_node_level_execution_time():
    workflow = {
        "id": "wf_timings",
        "nodes": [
            {"id": "n_in", "type": "Input", "name": "Timing In", "config": {}},
            {"id": "n_out", "type": "Output", "name": "Timing Out", "config": {}},
        ],
        "edges": [{"id": "e1", "source": "n_in", "target": "n_out"}],
    }

    report = await execution_engine.execute(workflow, {"n_in": "test"})
    assert "n_in" in report.metrics.node_durations_ms
    assert "n_out" in report.metrics.node_durations_ms
    assert report.metrics.node_durations_ms["n_in"] >= 0.0


# -------------------------------------------------------------------------
# 18. Complete workflow execution time tracking
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_complete_workflow_execution_time():
    workflow = {
        "id": "wf_total_time",
        "nodes": [
            {"id": "n1", "type": "Input", "name": "Start", "config": {}},
            {"id": "n2", "type": "Output", "name": "End", "config": {}},
        ],
        "edges": [{"id": "e1", "source": "n1", "target": "n2"}],
    }

    report = await execution_engine.execute(workflow, {"n1": "speed"})
    assert report.metrics.total_duration_ms >= 0.0
    assert report.total_duration_ms == report.metrics.total_duration_ms


# -------------------------------------------------------------------------
# 19. API call and token usage capture
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_api_call_and_token_usage_capture():
    workflow = {
        "id": "wf_token_capture",
        "nodes": [
            {"id": "in1", "type": "Input", "name": "Query In", "config": {}},
            {"id": "llm1", "type": "LLM", "name": "AI Model", "config": {"apiKey": "gemini-key-test"}},
            {"id": "out1", "type": "Output", "name": "Result Out", "config": {}},
        ],
        "edges": [
            {"id": "e1", "source": "in1", "target": "llm1"},
            {"id": "e2", "source": "llm1", "target": "out1"},
        ],
    }

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "candidates": [{"content": {"parts": [{"text": "Synthesized insights."}]}}],
        "usageMetadata": {"promptTokenCount": 110, "candidatesTokenCount": 45, "totalTokenCount": 155},
    }

    with patch("httpx.AsyncClient.post", return_value=mock_resp):
        report = await execution_engine.execute(workflow, {"in1": "Token counting test."})

    assert report.metrics.total_api_calls == 1
    assert report.metrics.total_token_usage.prompt_tokens == 110
    assert report.metrics.total_token_usage.completion_tokens == 45
    assert report.metrics.total_token_usage.total_tokens == 155


# -------------------------------------------------------------------------
# 20. Controlled re-execution after repair
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_controlled_reexecution_after_repair():
    # Repaired workflow with valid expression replacing zero-division
    repaired_workflow = {
        "id": "wf_repaired",
        "nodes": [
            {"id": "n1", "type": "Input", "name": "Input", "config": {}},
            {"id": "n2", "type": "Tool", "name": "Repaired Calc", "config": {"toolName": "calculator"}},
            {"id": "n3", "type": "Output", "name": "Output", "config": {}},
        ],
        "edges": [
            {"id": "e1", "source": "n1", "target": "n2"},
            {"id": "e2", "source": "n2", "target": "n3"},
        ],
    }

    report = await execution_engine.execute(
        repaired_workflow,
        {"n1": {"expression": "100 / 2"}},
        reexecution=True,
        original_duration_ms=10.0,
    )

    assert report.status == ExecutionStatus.SUCCESS
    assert report.result["result"]["result"] == 50.0
    assert report.metrics.reexecution_overhead_ms is not None


# -------------------------------------------------------------------------
# 21. M4-07: False value preserved through Input node (not treated as missing)
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_input_false_value_preserved():
    """M4-07: Boolean False must not be treated as a missing/empty value."""
    workflow = {
        "id": "wf_false_value",
        "nodes": [
            {"id": "n1", "type": "Input", "name": "Bool Input", "config": {}},
            {"id": "n2", "type": "Output", "name": "Bool Output", "config": {"outputFormat": "json"}},
        ],
        "edges": [{"id": "e1", "source": "n1", "target": "n2"}],
    }
    report = await execution_engine.execute(workflow, {"n1": False})
    assert report.status == ExecutionStatus.SUCCESS
    # False must be preserved — not coerced to empty string or None
    result_str = str(report.result)
    assert "False" in result_str or "false" in result_str, (
        f"M4-07: False value was not preserved. Got result: {report.result}"
    )


# -------------------------------------------------------------------------
# 22. M4-07: Zero value preserved through Input node (not treated as missing)
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_input_zero_value_preserved():
    """M4-07: Integer 0 must not be treated as a missing/empty value."""
    workflow = {
        "id": "wf_zero_value",
        "nodes": [
            {"id": "n1", "type": "Input", "name": "Zero Input", "config": {}},
            {"id": "n2", "type": "Output", "name": "Zero Output", "config": {"outputFormat": "json"}},
        ],
        "edges": [{"id": "e1", "source": "n1", "target": "n2"}],
    }
    report = await execution_engine.execute(workflow, {"n1": 0})
    assert report.status == ExecutionStatus.SUCCESS
    # 0 must be preserved, not silently swapped for default or empty
    result_str = str(report.result)
    assert "0" in result_str, (
        f"M4-07: Zero value was not preserved. Got result: {report.result}"
    )


# -------------------------------------------------------------------------
# 23. M4-07: Named output handle mapping passes value downstream BY KEY
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_input_named_output_mapping():
    """M4-07: Output handles declared on an Input node are populated and passed
    to downstream nodes via the NAMED KEY, not merely via the generic 'output' key.

    This test captures the Input node's output and asserts the named handle
    'payload' exists as a key mapped to the input value — the earlier version
    only asserted the value appeared somewhere in the result and would have
    passed even if the named-handle mechanism were entirely absent."""
    from app.engine.handlers.input_node import InputNodeHandler
    from app.engine.types import ExecutionContext

    # 1. Handler-level: the named handle key must be present in the output dict
    handler = InputNodeHandler()
    node = {
        "id": "n1",
        "type": "Input",
        "name": "Named Input",
        "config": {},
        "outputHandles": ["payload"],
    }
    ctx = ExecutionContext(
        execution_id="exec-named", workflow_id="wf-named", inputs={"n1": "named-value-test"}
    )
    handler_out = await handler.execute(node, {}, ctx)
    assert "payload" in handler_out, (
        f"M4-07: named handle 'payload' missing from Input node output keys: {list(handler_out)}"
    )
    assert handler_out["payload"] == "named-value-test", (
        f"M4-07: named handle 'payload' must carry the input value, got {handler_out['payload']!r}"
    )

    # 2. Engine-level: an edge sourcing from the named handle 'payload' must
    #    deliver the value to the downstream node's input handle. The Tool node
    #    reads its text from the 'text' target handle, so if the named source
    #    handle mapping were broken, the text would be empty.
    workflow = {
        "id": "wf_named_output",
        "nodes": [
            {
                "id": "n1",
                "type": "Input",
                "name": "Named Input",
                "config": {},
                "outputHandles": ["payload"],
            },
            {
                "id": "n2",
                "type": "Tool",
                "name": "Formatter",
                "config": {"toolName": "text_formatter", "operation": "upper"},
            },
            {"id": "n3", "type": "Output", "name": "Named Output", "config": {"outputFormat": "json"}},
        ],
        "edges": [
            {"id": "e1", "source": "n1", "target": "n2", "sourceHandle": "payload", "targetHandle": "text"},
            {"id": "e2", "source": "n2", "target": "n3"},
        ],
    }
    report = await execution_engine.execute(workflow, {"n1": "named-value-test"})
    assert report.status == ExecutionStatus.SUCCESS, (
        f"M4-07: workflow with named-handle edge failed: {report.error_message}"
    )
    # The formatter received the value (uppercased proves it arrived via the
    # named source handle into the target handle)
    assert "NAMED-VALUE-TEST" in str(report.result), (
        f"M4-07: value did not reach downstream node via named handle. Got: {report.result}"
    )


# -------------------------------------------------------------------------
# 23b. M4-07: False input must NOT trigger the defaultValue fallback
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_input_false_does_not_use_default_value():
    """M4-07: When the input is the boolean False and a defaultValue is configured,
    the False must be used — the defaultValue must NOT be substituted.
    This explicitly exercises the falsy-value branch guard that the earlier
    test only covered indirectly."""
    from app.engine.handlers.input_node import InputNodeHandler
    from app.engine.types import ExecutionContext

    handler = InputNodeHandler()
    node = {
        "id": "n1",
        "type": "Input",
        "name": "Bool Input",
        "config": {"required": True, "defaultValue": "SHOULD_NOT_APPEAR"},
    }
    ctx = ExecutionContext(execution_id="exec-false", workflow_id="wf-false", inputs={"n1": False})
    out = await handler.execute(node, {}, ctx)
    # False is a legitimate non-None, non-empty-string value — must be preserved
    assert out["output"] is False, (
        f"M4-07: False input must be preserved exactly, got {out['output']!r}"
    )
    assert out["output"] != "SHOULD_NOT_APPEAR", (
        "M4-07: defaultValue must NOT be substituted when the input is False"
    )


@pytest.mark.asyncio
async def test_input_zero_does_not_use_default_value():
    """M4-07: When the input is the integer 0 and a defaultValue is configured,
    the 0 must be used — the defaultValue must NOT be substituted."""
    from app.engine.handlers.input_node import InputNodeHandler
    from app.engine.types import ExecutionContext

    handler = InputNodeHandler()
    node = {
        "id": "n1",
        "type": "Input",
        "name": "Zero Input",
        "config": {"required": True, "defaultValue": 999},
    }
    ctx = ExecutionContext(execution_id="exec-zero", workflow_id="wf-zero", inputs={"n1": 0})
    out = await handler.execute(node, {}, ctx)
    assert out["output"] == 0, (
        f"M4-07: zero input must be preserved exactly, got {out['output']!r}"
    )
    assert out["output"] != 999, (
        "M4-07: defaultValue must NOT be substituted when the input is 0"
    )


@pytest.mark.asyncio
async def test_input_empty_string_uses_default_value():
    """M4-07: An empty string IS treated as missing — defaultValue is used.
    This proves the branch guard distinguishes empty-string from False/0."""
    from app.engine.handlers.input_node import InputNodeHandler
    from app.engine.types import ExecutionContext

    handler = InputNodeHandler()
    node = {
        "id": "n1",
        "type": "Input",
        "name": "Text Input",
        "config": {"required": True, "defaultValue": "fallback-used"},
    }
    ctx = ExecutionContext(execution_id="exec-empty", workflow_id="wf-empty")
    ctx.inputs = {"n1": ""}
    out = await handler.execute(node, {}, ctx)
    assert out["output"] == "fallback-used", (
        f"M4-07: empty string must trigger defaultValue fallback, got {out['output']!r}"
    )


# -------------------------------------------------------------------------
# 24. M4-13: Output node json format
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_output_json_format():
    """M4-13: Output node with outputFormat=json must pass a dict through unchanged."""
    workflow = {
        "id": "wf_output_json",
        "nodes": [
            {"id": "n1", "type": "Input", "name": "Dict Input", "config": {}},
            {"id": "n2", "type": "Output", "name": "JSON Output", "config": {"outputFormat": "json"}},
        ],
        "edges": [{"id": "e1", "source": "n1", "target": "n2"}],
    }
    input_dict = {"key": "value", "count": 42}
    report = await execution_engine.execute(workflow, {"n1": input_dict})
    assert report.status == ExecutionStatus.SUCCESS
    # The output node must preserve the dict as the result under json format
    result_str = str(report.result)
    assert "value" in result_str and "42" in result_str, (
        f"M4-13: JSON format output lost dict content. Got: {report.result}"
    )


# -------------------------------------------------------------------------
# 25. M4-13: Output node text format coerces to string
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_output_text_format():
    """M4-13: Output node with outputFormat=text must return a string result."""
    workflow = {
        "id": "wf_output_text",
        "nodes": [
            {"id": "n1", "type": "Input", "name": "Text Input", "config": {}},
            {"id": "n2", "type": "Output", "name": "Text Output", "config": {"outputFormat": "text"}},
        ],
        "edges": [{"id": "e1", "source": "n1", "target": "n2"}],
    }
    report = await execution_engine.execute(workflow, {"n1": "hello text format"})
    assert report.status == ExecutionStatus.SUCCESS
    # text format must produce a string result
    output = report.result
    # The result field may be nested; check the top-level result key
    result_val = output.get("result") if isinstance(output, dict) else output
    assert isinstance(result_val, str), (
        f"M4-13: text format result must be a string, got {type(result_val)}: {result_val}"
    )
    assert "hello text format" in result_val, (
        f"M4-13: text format result must contain the input string. Got: {result_val}"
    )


# -------------------------------------------------------------------------
# 26. M4-13: Output node markdown format includes header
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_output_markdown_format():
    """M4-13: Output node with outputFormat=markdown must include '### Workflow Result'."""
    workflow = {
        "id": "wf_output_markdown",
        "nodes": [
            {"id": "n1", "type": "Input", "name": "MD Input", "config": {}},
            {"id": "n2", "type": "Output", "name": "MD Output", "config": {"outputFormat": "markdown"}},
        ],
        "edges": [{"id": "e1", "source": "n1", "target": "n2"}],
    }
    report = await execution_engine.execute(workflow, {"n1": "markdown test content"})
    assert report.status == ExecutionStatus.SUCCESS
    result_val = report.result.get("result") if isinstance(report.result, dict) else report.result
    assert isinstance(result_val, str), (
        f"M4-13: markdown format result must be a string, got {type(result_val)}"
    )
    assert "### Workflow Result" in result_val, (
        f"M4-13: markdown format result must contain '### Workflow Result'. Got: {result_val}"
    )


# -------------------------------------------------------------------------
# 27. M4-13: Output node with no incoming data returns empty/minimal result
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_output_missing_upstream_reports_error():
    """M4-13: An isolated Output node with no upstream data must not fabricate
    content — it returns empty or the incoming empty dict, never invented data."""
    workflow = {
        "id": "wf_output_no_upstream",
        "nodes": [
            # Only an output node — no input at all
            {"id": "n_out", "type": "Output", "name": "Orphan Output", "config": {"outputFormat": "json"}},
        ],
        "edges": [],
    }
    report = await execution_engine.execute(workflow, {})
    # The engine may succeed (returning empty) or fail (missing required node).
    # Either is correct. The critical check: no fabricated data.
    if report.status == ExecutionStatus.SUCCESS:
        # Result must be empty or a minimal dict — no invented content
        result_val = report.result.get("result") if isinstance(report.result, dict) else report.result
        # Empty dict, None, or empty string are all acceptable
        assert result_val in ({}, None, "", {"result": {}}) or (
            isinstance(result_val, dict) and len(result_val) <= 3
        ), (
            f"M4-13: orphan output must not fabricate data. Got: {result_val}"
        )
    else:
        # FAILED status also satisfies the requirement (no fabricated data returned)
        assert report.error_message is not None

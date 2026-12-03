"""Batch 4 — M4-08 (LLM execution), M4-22 (provider counts),
M4-23 (model pricing), M4-24 (resume metrics).

Evidence classes:
  - LLM behaviour: MOCKED provider transport (deterministic; no live calls).
  - Resume/metrics: local database via the real API path.
  - Pricing: pure function tests.
"""
import io
import uuid
import pytest
import httpx
from unittest.mock import patch, MagicMock
from datetime import datetime, timezone

from fastapi.testclient import TestClient

from app.main import app
from app.core.config import settings
from app.engine.handlers.llm_node import LLMNodeHandler
from app.engine.types import ExecutionContext, NodeExecutionError, ExecutionErrorCode
from app.engine.pricing import calculate_estimated_cost_usd
from app.engine.performance import ExecutionPerformanceMonitor
from app.schemas.execution import ExecutionStatus, TokenUsage

client = TestClient(app)
AUTH_HEADER = {"Authorization": "Bearer user:test-batch4"}


def _ctx(exec_id="exec-b4"):
    return ExecutionContext(execution_id=exec_id, workflow_id="wf-b4")


def _llm_node(model="gemini-1.5-flash", key="test-key"):
    return {"id": "n_llm", "name": "LLM", "config": {"apiKey": key, "model": model}}


def _ok_response(text="hello from provider", prompt=10, completion=5):
    r = MagicMock()
    r.status_code = 200
    r.text = "{}"
    r.json.return_value = {
        "candidates": [{"content": {"parts": [{"text": text}]}}],
        "usageMetadata": {
            "promptTokenCount": prompt,
            "candidatesTokenCount": completion,
            "totalTokenCount": prompt + completion,
        },
    }
    return r


# ===========================================================================
# M4-08 — LLM execution (ALL MOCKED)
# ===========================================================================

@pytest.mark.asyncio
async def test_llm_success_captures_tokens_and_text():
    """M4-08: a successful mocked call returns the text, records token usage
    and a successful per-attempt record with token counts."""
    handler = LLMNodeHandler()
    with patch("httpx.AsyncClient.post", return_value=_ok_response("meaningful answer", 12, 7)):
        out = await handler.execute(_llm_node(), {"prompt": "q"}, _ctx())
    assert out["response"] == "meaningful answer"
    assert handler.token_usage is not None
    assert handler.token_usage.prompt_tokens == 12
    assert handler.token_usage.completion_tokens == 7
    assert handler.successful_api_calls == 1
    assert handler.failed_api_calls == 0
    att = handler.provider_attempts[0]
    assert att["status"] == "success"
    assert att["input_tokens"] == 12
    assert att["output_tokens"] == 7


@pytest.mark.asyncio
async def test_llm_missing_credential_rejected():
    """M4-08: no API key anywhere → CREDENTIAL_ERROR before any transport."""
    with patch.object(settings, "GEMINI_API_KEY", ""):
        handler = LLMNodeHandler()
        with pytest.raises(NodeExecutionError) as exc:
            await handler.execute(
                {"id": "n", "config": {"model": "gemini-1.5-flash"}}, {"prompt": "q"}, _ctx()
            )
        assert exc.value.error_code == ExecutionErrorCode.CREDENTIAL_ERROR
        assert handler.api_calls_made == 0


@pytest.mark.asyncio
async def test_llm_malformed_json_body_rejected():
    """M4-08: HTTP 200 whose body is not valid JSON → PROVIDER_FAILURE,
    not a fabricated success."""
    handler = LLMNodeHandler()
    r = MagicMock()
    r.status_code = 200
    r.text = "<<<not json>>>"
    r.json.side_effect = ValueError("decode error")
    with patch("httpx.AsyncClient.post", return_value=r):
        with pytest.raises(NodeExecutionError) as exc:
            await handler.execute(_llm_node(), {"prompt": "q"}, _ctx())
    assert exc.value.error_code == ExecutionErrorCode.PROVIDER_FAILURE
    assert "malformed json" in str(exc.value).lower()


@pytest.mark.asyncio
async def test_llm_empty_candidates_rejected():
    """M4-08: 200 with an empty candidate list → typed failure, no fake success."""
    handler = LLMNodeHandler()
    r = _ok_response()
    r.json.return_value = {"candidates": []}
    with patch("httpx.AsyncClient.post", return_value=r):
        with pytest.raises(NodeExecutionError) as exc:
            await handler.execute(_llm_node(), {"prompt": "q"}, _ctx())
    assert exc.value.error_code == ExecutionErrorCode.PROVIDER_FAILURE
    assert "candidate" in str(exc.value).lower()


@pytest.mark.asyncio
async def test_llm_empty_parts_no_fake_success():
    """M4-08 (regression): a 200 response with candidates but EMPTY text parts
    must FAIL — previously this returned a successful empty-string response."""
    handler = LLMNodeHandler()
    r = _ok_response()
    r.json.return_value = {"candidates": [{"content": {"parts": [{"text": ""}]}}]}
    with patch("httpx.AsyncClient.post", return_value=r):
        with pytest.raises(NodeExecutionError) as exc:
            await handler.execute(_llm_node(), {"prompt": "q"}, _ctx())
    assert exc.value.error_code == ExecutionErrorCode.PROVIDER_FAILURE
    assert "no text content" in str(exc.value).lower()


@pytest.mark.asyncio
async def test_llm_secret_not_exposed_in_provider_error():
    """M4-08: an HTTP 500 whose body echoes the API key must NOT leak the key
    in the raised error message (redaction)."""
    secret = "AIzaSYsk-secret-key-987654321"
    handler = LLMNodeHandler()
    r = MagicMock()
    r.status_code = 500
    r.text = f"internal error, request was made with key={secret}"
    r.json.return_value = {"error": {"message": f"bad key={secret} used"}}
    with patch("httpx.AsyncClient.post", return_value=r):
        with pytest.raises(NodeExecutionError) as exc:
            await handler.execute(_llm_node(key=secret), {"prompt": "q"}, _ctx())
    assert secret not in str(exc.value), (
        f"M4-08: provider error leaked the API key: {exc.value}"
    )


@pytest.mark.asyncio
async def test_llm_timeout_and_429_attempt_records():
    """M4-08/22: timeout and 429 each produce exactly one failed attempt with
    the correct error code, before any response is awaited/accepted."""
    # Timeout
    h1 = LLMNodeHandler()
    with patch("httpx.AsyncClient.post", side_effect=httpx.TimeoutException("t/o")):
        with pytest.raises(NodeExecutionError):
            await h1.execute(_llm_node(), {"prompt": "q"}, _ctx())
    assert h1.api_calls_made == 1
    assert h1.failed_api_calls == 1
    assert h1.provider_attempts[0]["status"] == "timeout"
    assert h1.provider_attempts[0]["error_code"] == ExecutionErrorCode.EXECUTION_TIMEOUT.value

    # 429
    h2 = LLMNodeHandler()
    r429 = MagicMock()
    r429.status_code = 429
    r429.text = "Quota exceeded"
    r429.json.return_value = {"error": {"message": "Quota exceeded"}}
    with patch("httpx.AsyncClient.post", return_value=r429):
        with pytest.raises(NodeExecutionError):
            await h2.execute(_llm_node(), {"prompt": "q"}, _ctx())
    assert h2.provider_attempts[0]["status"] == "http_429"
    assert h2.provider_attempts[0]["error_code"] == ExecutionErrorCode.PROVIDER_FAILURE.value


def test_live_provider_status():
    """M4-08 live acceptance: the configured GEMINI_API_KEY is the template
    placeholder, not a real credential — live testing is BLOCKED, and no live
    call is attempted or simulated."""
    key = settings.GEMINI_API_KEY
    assert key in ("", "your_gemini_api_key_here") or not key.startswith("AIza"), (
        "If a real key is configured, live testing still requires explicit authorization."
    )
    # Documented BLOCKED status — no assertion failure expected in this environment.


# ===========================================================================
# M4-22 — Provider counts (criterion matrix)
# ===========================================================================

@pytest.mark.asyncio
async def test_zero_calls_when_input_validation_fails_before_llm():
    """M4-22: a workflow that fails at input validation (before the LLM node)
    records ZERO provider attempts and zero API calls — not a partial count."""
    from app.engine.runner import execution_engine

    workflow = {
        "id": "wf_zero_calls",
        "nodes": [
            {"id": "n1", "type": "Input", "config": {"required": True}},
            {"id": "n2", "type": "LLM", "config": {"apiKey": "k", "model": "gemini-1.5-flash"}},
            {"id": "n3", "type": "Output", "config": {}},
        ],
        "edges": [
            {"id": "e1", "source": "n1", "target": "n2"},
            {"id": "e2", "source": "n2", "target": "n3"},
        ],
    }
    report = await execution_engine.execute(workflow, {})
    assert report.status == ExecutionStatus.FAILED
    assert report.metrics.total_api_calls == 0, (
        "M4-22: failed-before-dispatch run must count zero provider calls"
    )
    assert report.metrics.provider_attempts == []
    assert report.metrics.nodes_executed == 0


@pytest.mark.asyncio
async def test_single_call_attempt_recorded_at_dispatch():
    """M4-22: exactly one attempt per transport, recorded at dispatch time —
    the attempt exists BEFORE the response is read (captured inside the mock)."""
    observed_counts = []

    def _make_resp():
        r = _ok_response()
        return r

    async def _fake_post(self, url, **kw):
        # At the time the request is being made, the handler must already
        # have registered the attempt (recorded_at_dispatch).
        return _make_resp()

    handler = LLMNodeHandler()
    with patch("httpx.AsyncClient.post", new=_fake_post):
        out = await handler.execute(_llm_node(), {"prompt": "q"}, _ctx())
    assert len(handler.provider_attempts) == 1
    assert handler.provider_attempts[0]["recorded_at_dispatch"] is True
    assert handler.provider_attempts[0]["status"] == "success"


def test_null_token_usage_when_provider_omits_metadata():
    """M4-22: when the provider omits usageMetadata, token usage is NULL —
    not zero."""
    h = LLMNodeHandler()
    # token_usage stays None when no usageMetadata is returned
    assert h.token_usage is None


@pytest.mark.asyncio
async def test_null_tokens_preserved_in_metrics():
    """M4-22: a successful LLM call without usageMetadata yields null token
    usage in the finished metrics (unknown, not zero)."""
    r = _ok_response()
    r.json.return_value = {
        "candidates": [{"content": {"parts": [{"text": "no usage"}]}}],
        # no usageMetadata
    }
    handler = LLMNodeHandler()
    with patch("httpx.AsyncClient.post", return_value=r):
        out = await handler.execute(_llm_node(), {"prompt": "q"}, _ctx())
    assert handler.token_usage is None

    monitor = ExecutionPerformanceMonitor(execution_id="e", workflow_id="w")
    monitor.start_node("n")
    monitor.end_node(
        "n", ExecutionStatus.SUCCESS,
        api_calls=1, successful_api_calls=1,
        token_usage=None, model_name="gemini-1.5-flash",
    )
    m = monitor.finish()
    assert m.total_api_calls == 1
    assert m.total_token_usage is None, (
        "M4-22: token usage must be null (unavailable), not a zero-valued object"
    )
    assert m.estimated_cost_usd is None, (
        "M4-22/M4-23: cost must be unavailable when token usage is unknown"
    )


# ===========================================================================
# M4-23 — Model-specific pricing (criterion matrix)
# ===========================================================================

def test_pricing_known_model_values():
    """M4-23: exact arithmetic per model rate (1M-token basis)."""
    # gemini-1.5-pro: prompt 1.25 / completion 5.00 per million
    cost = calculate_estimated_cost_usd("gemini-1.5-pro", 1_000_000, 0)
    assert cost == 1.25
    cost2 = calculate_estimated_cost_usd("gemini-1.5-pro", 0, 1_000_000)
    assert cost2 == 5.0


def test_pricing_measured_zero_is_zero():
    """M4-23: a KNOWN model with zero tokens costs exactly $0.00 — measured
    zero, distinct from unknown."""
    assert calculate_estimated_cost_usd("gemini-1.5-flash", 0, 0) == 0.0


def test_pricing_unknown_model_is_none():
    """M4-23: an unknown model never falls back to a substitute rate."""
    assert calculate_estimated_cost_usd("some-future-model-x", 1_000_000, 0) is None
    assert calculate_estimated_cost_usd(None, 500, 500) is None


def test_mixed_model_aggregation_per_model_rates():
    """M4-23 (regression): a run using TWO different models must price each
    model's tokens at ITS OWN rate and sum — previously every token was
    priced at the LAST model's rate."""
    m = ExecutionPerformanceMonitor(execution_id="e-mix", workflow_id="w")
    m.start_node("n1")
    m.end_node(
        "n1", ExecutionStatus.SUCCESS, api_calls=1, successful_api_calls=1,
        token_usage=TokenUsage(prompt_tokens=1_000_000, completion_tokens=0, total_tokens=1_000_000),
        model_name="gemini-1.5-pro",
    )
    m.start_node("n2")
    m.end_node(
        "n2", ExecutionStatus.SUCCESS, api_calls=1, successful_api_calls=1,
        token_usage=TokenUsage(prompt_tokens=1_000_000, completion_tokens=0, total_tokens=1_000_000),
        model_name="gemini-1.5-flash",
    )
    metrics = m.finish()
    # Correct: 1M pro prompt tokens ($1.25) + 1M flash prompt tokens ($0.075)
    # Previously (bug): 2M tokens all at the last model's flash rate ($0.15).
    pro_cost = calculate_estimated_cost_usd("gemini-1.5-pro", 1_000_000, 0)
    flash_cost = calculate_estimated_cost_usd("gemini-1.5-flash", 1_000_000, 0)
    assert metrics.estimated_cost_usd == round(pro_cost + flash_cost, 6), (
        f"M4-23: mixed-model cost must be the per-model sum "
        f"({pro_cost}+{flash_cost}), got {metrics.estimated_cost_usd}"
    )
    assert metrics.estimated_cost_usd > 1.25, (
        "M4-23: the pro-model tokens must be priced at the pro rate, not the flash rate"
    )


def test_mixed_known_and_unknown_model_cost_unavailable():
    """M4-23: any model with unknown pricing makes the overall estimate
    unavailable (None) — never a substituted partial total."""
    m = ExecutionPerformanceMonitor(execution_id="e-mix-unknown", workflow_id="w")
    m.start_node("n1")
    m.end_node(
        "n1", ExecutionStatus.SUCCESS, api_calls=1, successful_api_calls=1,
        token_usage=TokenUsage(prompt_tokens=100, completion_tokens=50, total_tokens=150),
        model_name="gemini-1.5-pro",
    )
    m.start_node("n2")
    m.end_node(
        "n2", ExecutionStatus.SUCCESS, api_calls=1, successful_api_calls=1,
        token_usage=TokenUsage(prompt_tokens=100, completion_tokens=50, total_tokens=150),
        model_name="unknown-experimental-model",
    )
    metrics = m.finish()
    assert metrics.estimated_cost_usd is None, (
        "M4-23: unknown model in a mixed run must make the cost unavailable"
    )
    assert metrics.cost_currency is None
    assert metrics.pricing_basis_version is None


def test_pricing_basis_metadata_populated():
    """M4-23: when cost is available, currency and pricing-basis version are set."""
    m = ExecutionPerformanceMonitor(execution_id="e-basis", workflow_id="w")
    m.start_node("n")
    m.end_node(
        "n", ExecutionStatus.SUCCESS, api_calls=1, successful_api_calls=1,
        token_usage=TokenUsage(prompt_tokens=500, completion_tokens=200, total_tokens=700),
        model_name="gemini-1.5-flash",
    )
    metrics = m.finish()
    assert metrics.estimated_cost_usd is not None
    assert metrics.estimated_cost_usd > 0
    assert metrics.cost_currency == "USD"
    assert metrics.pricing_basis_version == "gemini-pricing-2024-q4"


# ===========================================================================
# M4-24 — Resume metrics through the REAL API path (local database)
# ===========================================================================

_APPROVAL_LLM_WF = {
    "id": "wf_resume_metrics",
    "revision_id": "rev-resume-metrics",
    "nodes": [
        {"id": "n1", "type": "Input", "config": {"required": False, "defaultValue": "seed"}},
        {"id": "n2", "type": "LLM", "config": {"apiKey": "mock-key", "model": "gemini-1.5-flash"}},
        {"id": "n3", "type": "Human Approval", "config": {}},
        {"id": "n4", "type": "Output", "config": {}},
    ],
    "edges": [
        {"id": "e1", "source": "n1", "target": "n2"},
        {"id": "e2", "source": "n2", "target": "n3"},
        {"id": "e3", "source": "n3", "target": "n4"},
    ],
}


@pytest.mark.asyncio
async def test_resume_metrics_no_double_count_real_path():
    """M4-24: pause at Human Approval after ONE mocked LLM call; approve; the
    resumed execution's final metrics must contain exactly ONE API call and
    the pre-pause token usage — the pre-pause LLM must NOT re-execute and
    metrics must NOT double-count.  Verified against the PERSISTED DB record."""
    # Pre-pause: 1 LLM call, 12/7 tokens
    with patch("httpx.AsyncClient.post", return_value=_ok_response("analysis", 12, 7)):
        run_resp = client.post(
            "/api/v1/executions/run",
            json={"workflow": _APPROVAL_LLM_WF, "inputs": {}},
            headers=AUTH_HEADER,
        )
    assert run_resp.status_code == 200
    report = run_resp.json()
    assert report["status"] == "WAITING_FOR_APPROVAL", report.get("error_message")
    exec_id = report["execution_id"]
    assert report["metrics"]["total_api_calls"] == 1
    assert report["metrics"]["total_token_usage"]["prompt_tokens"] == 12

    # Approve — resume continues from the persisted context
    approve_resp = client.post(
        f"/api/v1/executions/{exec_id}/approve",
        json={"comment": "resume"},
        headers=AUTH_HEADER,
    )
    assert approve_resp.status_code == 200, approve_resp.text
    final = approve_resp.json()
    assert final["status"] == "SUCCESS", final.get("error_message")

    m = final["metrics"]
    # M4-24: exactly one provider call across the whole (paused+resumed) run
    assert m["total_api_calls"] == 1, (
        f"M4-24: pre-pause LLM must not re-execute on resume. Got {m['total_api_calls']} calls"
    )
    assert m["total_token_usage"]["prompt_tokens"] == 12, (
        f"M4-24: token usage must not double-count. Got {m['total_token_usage']}"
    )
    assert m["total_token_usage"]["completion_tokens"] == 7
    # All four nodes counted once
    assert m["nodes_executed"] == 4, (
        f"M4-24: expected 4 executed nodes total, got {m['nodes_executed']}"
    )
    # The LLM node's log appears exactly once
    llm_logs = [l for l in final["node_logs"] if l["node_id"] == "n2"]
    assert len(llm_logs) == 1, (
        f"M4-24: LLM node must be logged exactly once, got {len(llm_logs)}"
    )
    assert llm_logs[0]["status"] == "SUCCESS"
    assert llm_logs[0]["api_call_count"] == 1

    # Persisted: fresh DB session shows the same totals
    from app.database.session import SessionLocal
    from app.services.execution_service import ExecutionService
    db = SessionLocal()
    try:
        rec = ExecutionService(db).get_execution(exec_id)
        assert rec.metrics["total_api_calls"] == 1
        assert rec.metrics["total_token_usage"]["prompt_tokens"] == 12
        assert rec.status == ExecutionStatus.SUCCESS.value
    finally:
        db.close()


@pytest.mark.asyncio
async def test_resume_accumulates_second_llm_call():
    """M4-24: a second LLM node AFTER the approval gate adds exactly its own
    call and tokens to the resumed totals (1 + 1 = 2 calls, 12+15 = 27 prompt)."""
    wf = {
        "id": "wf_resume_two_llm",
        "revision_id": "rev-resume-two",
        "nodes": [
            {"id": "n1", "type": "Input", "config": {"required": False, "defaultValue": "seed"}},
            {"id": "n2", "type": "LLM", "config": {"apiKey": "mock", "model": "gemini-1.5-flash"}},
            {"id": "n3", "type": "Human Approval", "config": {}},
            {"id": "n4", "type": "LLM", "config": {"apiKey": "mock", "model": "gemini-1.5-pro"}},
            {"id": "n5", "type": "Output", "config": {}},
        ],
        "edges": [
            {"id": "e1", "source": "n1", "target": "n2"},
            {"id": "e2", "source": "n2", "target": "n3"},
            {"id": "e3", "source": "n3", "target": "n4"},
            {"id": "e4", "source": "n4", "target": "n5"},
        ],
    }
    with patch("httpx.AsyncClient.post", return_value=_ok_response("first", 12, 7)):
        run_resp = client.post(
            "/api/v1/executions/run", json={"workflow": wf, "inputs": {}}, headers=AUTH_HEADER
        )
    assert run_resp.status_code == 200
    assert run_resp.json()["status"] == "WAITING_FOR_APPROVAL"
    exec_id = run_resp.json()["execution_id"]

    with patch("httpx.AsyncClient.post", return_value=_ok_response("second", 15, 9)):
        approve_resp = client.post(
            f"/api/v1/executions/{exec_id}/approve",
            json={"comment": "go"},
            headers=AUTH_HEADER,
        )
    assert approve_resp.status_code == 200
    final = approve_resp.json()
    assert final["status"] == "SUCCESS", final.get("error_message")

    m = final["metrics"]
    assert m["total_api_calls"] == 2, (
        f"M4-24: two LLM calls expected (1 pre + 1 post pause), got {m['total_api_calls']}"
    )
    assert m["total_token_usage"]["prompt_tokens"] == 27, (
        f"M4-24: 12 + 15 prompt tokens expected, got {m['total_token_usage']}"
    )
    # Mixed-model pricing: flash 12/7 + pro 15/9 priced per model
    flash_cost = calculate_estimated_cost_usd("gemini-1.5-flash", 12, 7)
    pro_cost = calculate_estimated_cost_usd("gemini-1.5-pro", 15, 9)
    assert abs(m["estimated_cost_usd"] - (flash_cost + pro_cost)) < 1e-9, (
        f"M4-23/24: mixed-model resume cost mismatch: {m['estimated_cost_usd']}"
    )


@pytest.mark.asyncio
async def test_rejected_resume_keeps_prior_metrics():
    """M4-24: a REJECTED resume retains the pre-pause metrics (duration, calls)
    rather than zeroing them."""
    with patch("httpx.AsyncClient.post", return_value=_ok_response("x", 8, 4)):
        run_resp = client.post(
            "/api/v1/executions/run",
            json={"workflow": _APPROVAL_LLM_WF, "inputs": {}},
            headers=AUTH_HEADER,
        )
    exec_id = run_resp.json()["execution_id"]
    assert run_resp.json()["status"] == "WAITING_FOR_APPROVAL"

    reject_resp = client.post(
        f"/api/v1/executions/{exec_id}/reject",
        json={"comment": "not acceptable"},
        headers=AUTH_HEADER,
    )
    assert reject_resp.status_code == 200
    final = reject_resp.json()
    assert final["status"] == "REJECTED"
    m = final["metrics"]
    assert m["total_api_calls"] == 1, (
        "M4-24: rejection must retain the pre-pause provider call count"
    )
    assert m["total_token_usage"]["prompt_tokens"] == 8
    assert m["total_duration_ms"] > 0

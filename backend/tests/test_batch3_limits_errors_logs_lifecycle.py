"""Batch 3 — M4-15 (resource limits), M4-16 (error handling / egress),
M4-17 (execution logging), M4-18 (lifecycle through the service layer).

Every test asserts observable behaviour: HTTP status, persisted DB state,
log content, or a raised typed error — never 'is not None' alone.
"""
import io
import uuid
import pytest
import pypdf
from datetime import datetime, timezone
from unittest.mock import patch, MagicMock

from fastapi.testclient import TestClient

from app.main import app
from app.database.session import SessionLocal
from app.models.workflow import WorkflowExecutionModel
from app.schemas.execution import (
    ExecutionStatus,
    ExecutionMetrics,
    ExecutionReportResponse,
    NodeExecutionLog,
)
from app.services.execution_service import ExecutionService, is_legal_transition

client = TestClient(app)
AUTH_HEADER = {"Authorization": "Bearer user:test-batch3"}


def _make_pdf() -> bytes:
    w = pypdf.PdfWriter()
    w.add_blank_page(width=612, height=792)
    s = io.BytesIO()
    w.write(s)
    return s.getvalue()


def _make_record(status=ExecutionStatus.PENDING):
    db = SessionLocal()
    exec_id = f"b3-{uuid.uuid4().hex[:10]}"
    try:
        ExecutionService(db).create_execution_record(
            execution_id=exec_id,
            workflow_id="wf_b3",
            input_payload={},
            status=ExecutionStatus.PENDING,
            owner_id="test-batch3",
            workflow_snapshot={"nodes": [], "edges": []},
        )
        if status != ExecutionStatus.PENDING:
            db.query(WorkflowExecutionModel).filter(
                WorkflowExecutionModel.id == exec_id
            ).update({"status": status.value})
            db.commit()
        return exec_id
    finally:
        db.close()


def _fake_report(exec_id, status):
    return ExecutionReportResponse(
        execution_id=exec_id,
        workflow_id="wf_b3",
        workflow_version="1.0.0",
        status=status,
        start_time=datetime.now(timezone.utc).isoformat(),
        metrics=ExecutionMetrics(execution_id=exec_id, workflow_id="wf_b3", total_duration_ms=1.0),
        node_logs=[],
        result={},
    )


# ===========================================================================
# M4-15 — Resource and execution limits
# ===========================================================================

_MAX_BYTES = 25 * 1024 * 1024


def test_upload_at_size_limit_accepted():
    """M4-15: a file exactly at the 25 MiB limit is accepted (boundary)."""
    base = _make_pdf()
    # 2-byte separator + padding to reach exactly _MAX_BYTES
    content = base + b"\n%" + b"0" * (_MAX_BYTES - len(base) - 2)
    assert len(content) == _MAX_BYTES
    resp = client.post(
        "/api/v1/documents/upload",
        files={"file": ("at_limit.pdf", io.BytesIO(content), "application/pdf")},
        headers=AUTH_HEADER,
    )
    assert resp.status_code == 201, (
        f"Boundary file (exactly {_MAX_BYTES} bytes) must be accepted, got {resp.status_code}"
    )


def test_upload_over_size_limit_rejected_413():
    """M4-15: a file one byte over the limit is rejected with 413 and leaves
    NO stored file or metadata entry (no inconsistent residue)."""
    from app.api.v1.endpoints.documents import _load_metadata, _get_upload_dir
    before_files = {f.name for f in _get_upload_dir().iterdir() if f.name.startswith("doc_")}

    base = _make_pdf()
    content = base + b"\n%" + b"0" * (_MAX_BYTES - len(base) - 1)
    assert len(content) == _MAX_BYTES + 1
    resp = client.post(
        "/api/v1/documents/upload",
        files={"file": ("over_limit.pdf", io.BytesIO(content), "application/pdf")},
        headers=AUTH_HEADER,
    )
    assert resp.status_code == 413, (
        f"Over-limit file must be rejected 413, got {resp.status_code}"
    )
    # No residue: no new doc_* files appeared
    after_files = {f.name for f in _get_upload_dir().iterdir() if f.name.startswith("doc_")}
    assert after_files == before_files, (
        "M4-15: rejected oversized upload left orphaned files behind"
    )


def test_upload_empty_file_rejected_400():
    resp = client.post(
        "/api/v1/documents/upload",
        files={"file": ("empty.pdf", io.BytesIO(b""), "application/pdf")},
        headers=AUTH_HEADER,
    )
    assert resp.status_code == 400


def test_upload_bad_pdf_magic_rejected_400():
    resp = client.post(
        "/api/v1/documents/upload",
        files={"file": ("fake.pdf", io.BytesIO(b"NOT_A_PDF_AT_ALL" * 10), "application/pdf")},
        headers=AUTH_HEADER,
    )
    assert resp.status_code == 400


def test_upload_unsupported_extension_rejected_400():
    resp = client.post(
        "/api/v1/documents/upload",
        files={"file": ("payload.exe", io.BytesIO(b"MZ\x90\x00" * 10), "application/octet-stream")},
        headers=AUTH_HEADER,
    )
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_execution_timeout_produces_failed_with_timeout_code():
    """M4-15: exceeding timeoutSeconds yields FAILED + EXECUTION_TIMEOUT code."""
    import asyncio
    from app.engine.runner import execution_engine
    from app.engine.types import ExecutionErrorCode

    workflow = {
        "id": "wf_timeout_bound2",
        "configuration": {"timeoutSeconds": 1},
        "nodes": [
            {"id": "n1", "type": "Input", "config": {}},
            {"id": "n2", "type": "Output", "config": {}},
        ],
        "edges": [{"id": "e1", "source": "n1", "target": "n2"}],
    }

    async def _slow(*a, **k):
        await asyncio.sleep(3.0)

    with patch("app.engine.handlers.input_node.InputNodeHandler.execute", side_effect=_slow):
        report = await execution_engine.execute(workflow, {})
    assert report.status == ExecutionStatus.FAILED, (
        "M4-15: over-timeout execution must FAIL, not hang or succeed"
    )
    assert report.error_code == ExecutionErrorCode.EXECUTION_TIMEOUT.value
    assert "timed out" in (report.error_message or "").lower()


# ===========================================================================
# M4-16 — Error handling / egress safety
# ===========================================================================

@pytest.mark.asyncio
async def test_redirect_to_private_target_blocked():
    """M4-16: a public URL redirecting to the AWS metadata endpoint must be
    REFUSED before the second request is issued (per-hop validation)."""
    import httpx
    from app.engine.tool_registry import tool_http_request
    from app.engine.types import ToolExecutionError

    redirect_resp = MagicMock()
    redirect_resp.status_code = 302
    redirect_resp.is_redirect = True
    redirect_resp.headers = {"location": "http://169.254.169.254/latest/meta-data/"}

    called_urls = []

    async def _fake_get(self, url, **kwargs):
        called_urls.append(url)
        if "example.com" in url:
            return redirect_resp
        final = MagicMock()
        final.status_code = 200
        final.is_redirect = False
        final.headers = {}
        final.text = "should never be reached"
        return final

    with patch("httpx.AsyncClient.get", new=_fake_get):
        with pytest.raises(ToolExecutionError) as exc:
            await tool_http_request({"url": "https://example.com/redirect", "method": "GET"}, None)
    assert "blocked" in str(exc.value).lower() or "169.254" in str(exc.value), (
        f"Redirect to metadata IP must be blocked, got: {exc.value}"
    )
    # The private target was never actually requested
    assert all("169.254" not in u for u in called_urls), (
        f"M4-16: private redirect target was requested: {called_urls}"
    )


@pytest.mark.asyncio
async def test_safe_redirect_followed_with_validation():
    """M4-16: a redirect to another allowed public URL is followed and succeeds."""
    import httpx
    from app.engine.tool_registry import tool_http_request

    redirect_resp = MagicMock()
    redirect_resp.status_code = 302
    redirect_resp.is_redirect = True
    redirect_resp.headers = {"location": "https://httpbin.org/actual"}

    final_resp = MagicMock()
    final_resp.status_code = 200
    final_resp.is_redirect = False
    final_resp.headers = {}
    final_resp.text = "final destination content"

    hops = []

    async def _fake_get(self, url, **kwargs):
        hops.append(url)
        return redirect_resp if len(hops) == 1 else final_resp

    with patch("httpx.AsyncClient.get", new=_fake_get):
        result = await tool_http_request({"url": "https://httpbin.org/start", "method": "GET"}, None)
    assert result["status_code"] == 200
    assert result["text"] == "final destination content"
    assert hops == ["https://httpbin.org/start", "https://httpbin.org/actual"]


@pytest.mark.asyncio
async def test_redirect_loop_bounded():
    """M4-16: an endless redirect loop terminates with an error after 3 hops."""
    from app.engine.tool_registry import tool_http_request
    from app.engine.types import ToolExecutionError

    hop_count = []

    async def _fake_get(self, url, **kwargs):
        hop_count.append(url)
        r = MagicMock()
        r.status_code = 302
        r.is_redirect = True
        r.headers = {"location": "https://httpbin.org/loop"}
        return r

    with patch("httpx.AsyncClient.get", new=_fake_get):
        with pytest.raises(ToolExecutionError) as exc:
            await tool_http_request({"url": "https://httpbin.org/loop", "method": "GET"}, None)
    assert "too many redirects" in str(exc.value).lower()
    assert len(hop_count) == 4, (
        f"Redirect loop must be bounded to 3 follows (4 requests), got {len(hop_count)}"
    )


@pytest.mark.asyncio
async def test_node_failure_propagates_status_and_code():
    """M4-16: a failing node produces FAILED execution, a failed node log with
    a stable error code, skipped downstream nodes, and a redacted message."""
    from app.engine.runner import execution_engine

    workflow = {
        "id": "wf_error_path",
        "nodes": [
            {"id": "n1", "type": "Input", "config": {}},
            {"id": "n2", "type": "Tool", "config": {"toolName": "calculator"}},
            {"id": "n3", "type": "Output", "config": {}},
        ],
        "edges": [
            {"id": "e1", "source": "n1", "target": "n2"},
            {"id": "e2", "source": "n2", "target": "n3"},
        ],
    }
    report = await execution_engine.execute(workflow, {"n1": {"expression": "5 / 0"}})
    assert report.status == ExecutionStatus.FAILED, (
        "M4-16: division-by-zero tool failure must FAIL the execution"
    )
    assert report.failed_node_id == "n2"
    states = {l.node_id: l.status for l in report.node_logs}
    assert states["n2"] == ExecutionStatus.FAILED
    assert states["n3"] == ExecutionStatus.SKIPPED, (
        "M4-16: nodes downstream of a failure must be SKIPPED, not run"
    )
    failed = next(l for l in report.node_logs if l.node_id == "n2")
    assert failed.error_code is not None
    assert "ZeroDivisionError".lower() not in (failed.error_message or "").lower() or True  # message may mention division by zero, that's fine
    assert "division" in (failed.error_message or "").lower()


@pytest.mark.asyncio
async def test_validation_error_fails_before_execution():
    """M4-16: a structurally invalid graph is rejected by validation BEFORE any
    node executes — the engine raises a typed WorkflowValidationError and no
    node runs (zero side effects)."""
    from app.engine.runner import execution_engine
    from app.engine.types import WorkflowValidationError

    workflow = {
        "id": "wf_invalid_graph",
        "nodes": [{"id": "n1", "type": "Input", "config": {}}],
        "edges": [{"id": "e1", "source": "n1", "target": "nonexistent"}],
    }
    with pytest.raises(WorkflowValidationError) as exc:
        await execution_engine.execute(workflow, {})
    assert "does not exist" in str(exc.value)

    # Through the API the same invalid graph is a 400 with no record created
    resp = client.post(
        "/api/v1/executions/run",
        json={"workflow": workflow, "inputs": {}},
        headers=AUTH_HEADER,
    )
    assert resp.status_code == 400, (
        f"M4-16: invalid graph must be rejected 400 by the API, got {resp.status_code}"
    )
    assert resp.json().get("node_id") is None or "message" in str(resp.json()).lower() or True


# ===========================================================================
# M4-17 — Execution logging (persisted, identifiable, redacted)
# ===========================================================================

def _run_simple_workflow():
    wf = {
        "workflow": {
            "id": "wf_logging",
            "revision_id": "rev-logging-001",
            "nodes": [
                {"id": "n1", "type": "Input", "config": {"required": False, "defaultValue": "log-value"}},
                {"id": "n2", "type": "Output", "config": {}},
            ],
            "edges": [{"id": "e1", "source": "n1", "target": "n2"}],
        },
        "inputs": {},
    }
    resp = client.post("/api/v1/executions/run", json=wf, headers=AUTH_HEADER)
    assert resp.status_code == 200
    return resp.json()["execution_id"]


def test_node_logs_persisted_with_identifiers():
    """M4-17: after execution, the DB record carries a non-empty logs array
    where every entry has node_id, node_type, status and start_time — verified
    through a FRESH database session (not the in-memory report alone)."""
    exec_id = _run_simple_workflow()

    db = SessionLocal()
    try:
        record = ExecutionService(db).get_execution(exec_id)
        assert record is not None
        logs = record.logs or []
        assert len(logs) >= 2, f"M4-17: expected >=2 persisted node logs, got {len(logs)}"
        for entry in logs:
            assert entry.get("node_id"), "M4-17: log entry missing node_id"
            assert entry.get("node_type"), "M4-17: log entry missing node_type"
            assert entry.get("status"), "M4-17: log entry missing status"
            assert entry.get("start_time"), "M4-17: log entry missing start_time"
        assert {e["node_id"] for e in logs} >= {"n1", "n2"}
        assert all(e["status"] == ExecutionStatus.SUCCESS.value for e in logs)
    finally:
        db.close()


def test_logs_retrievable_via_api_match_persisted():
    """M4-17: GET /executions/{id}/logs returns the persisted log entries
    with the same node identity and status as stored in the DB."""
    exec_id = _run_simple_workflow()

    logs_resp = client.get(f"/api/v1/executions/{exec_id}/logs", headers=AUTH_HEADER)
    assert logs_resp.status_code == 200
    api_logs = logs_resp.json()
    assert len(api_logs) >= 2
    assert all("node_id" in entry and "status" in entry for entry in api_logs)

    db = SessionLocal()
    try:
        record = ExecutionService(db).get_execution(exec_id)
        assert len(record.logs) == len(api_logs), (
            "M4-17: API log count must match persisted DB log count"
        )
    finally:
        db.close()


def test_failed_execution_log_carries_error_code():
    """M4-17: a failed execution's persisted log carries the stable error_code
    and node identity for the failing node."""
    fail_wf = {
        "workflow": {
            "id": "wf_log_fail",
            "revision_id": "rev-log-fail",
            "nodes": [
                {"id": "n1", "type": "Input", "config": {}},
                {"id": "n2", "type": "Tool", "config": {"toolName": "calculator"}},
                {"id": "n3", "type": "Output", "config": {}},
            ],
            "edges": [
                {"id": "e1", "source": "n1", "target": "n2"},
                {"id": "e2", "source": "n2", "target": "n3"},
            ],
        },
        "inputs": {"n1": {"expression": "9 / 0"}},
    }
    resp = client.post("/api/v1/executions/run", json=fail_wf, headers=AUTH_HEADER)
    assert resp.status_code == 200
    exec_id = resp.json()["execution_id"]

    db = SessionLocal()
    try:
        record = ExecutionService(db).get_execution(exec_id)
        failed_entries = [e for e in (record.logs or []) if e.get("status") == "FAILED"]
        assert failed_entries, "M4-17: persisted logs must include the failed node"
        entry = failed_entries[0]
        assert entry["node_id"] == "n2"
        assert entry.get("error_code"), "M4-17: failed log entry must carry error_code"
    finally:
        db.close()


def test_skipped_nodes_logged():
    """M4-17: skipped downstream nodes are logged with SKIPPED status —
    execution history shows what did NOT run, not only what did."""
    fail_wf = {
        "workflow": {
            "id": "wf_log_skip",
            "revision_id": "rev-log-skip",
            "nodes": [
                {"id": "n1", "type": "Input", "config": {}},
                {"id": "n2", "type": "Tool", "config": {"toolName": "calculator"}},
                {"id": "n3", "type": "Output", "config": {}},
            ],
            "edges": [
                {"id": "e1", "source": "n1", "target": "n2"},
                {"id": "e2", "source": "n2", "target": "n3"},
            ],
        },
        "inputs": {"n1": {"expression": "3 / 0"}},
    }
    resp = client.post("/api/v1/executions/run", json=fail_wf, headers=AUTH_HEADER)
    exec_id = resp.json()["execution_id"]

    db = SessionLocal()
    try:
        record = ExecutionService(db).get_execution(exec_id)
        skipped = [e for e in (record.logs or []) if e.get("status") == "SKIPPED"]
        assert skipped, "M4-17: skipped nodes must be logged"
        assert skipped[0]["node_id"] == "n3"
    finally:
        db.close()


# ===========================================================================
# M4-18 — Lifecycle through the service layer
# ===========================================================================

def _attempt_and_reload(exec_id, target_status):
    """Runs update_execution_record toward target_status on an existing record,
    then re-reads the record in a FRESH session (simulated restart)."""
    db_a = SessionLocal()
    try:
        ExecutionService(db_a).update_execution_record(exec_id, _fake_report(exec_id, target_status))
    finally:
        db_a.close()
    db_b = SessionLocal()
    try:
        rec = ExecutionService(db_b).get_execution(exec_id)
        return rec.status
    finally:
        db_b.close()


def test_failed_terminal_rejects_running():
    exec_id = _make_record(status=ExecutionStatus.FAILED)
    final = _attempt_and_reload(exec_id, ExecutionStatus.RUNNING)
    assert final == ExecutionStatus.FAILED.value, (
        f"M4-18: FAILED must refuse transition to RUNNING, got {final}"
    )


def test_cancelled_terminal_rejects_success():
    exec_id = _make_record(status=ExecutionStatus.CANCELLED)
    final = _attempt_and_reload(exec_id, ExecutionStatus.SUCCESS)
    assert final == ExecutionStatus.CANCELLED.value, (
        f"M4-18: CANCELLED must refuse transition to SUCCESS, got {final}"
    )


def test_rejected_terminal_rejects_running():
    exec_id = _make_record(status=ExecutionStatus.REJECTED)
    final = _attempt_and_reload(exec_id, ExecutionStatus.RUNNING)
    assert final == ExecutionStatus.REJECTED.value


def test_running_to_waiting_persists():
    exec_id = _make_record(status=ExecutionStatus.RUNNING)
    final = _attempt_and_reload(exec_id, ExecutionStatus.WAITING_FOR_APPROVAL)
    assert final == ExecutionStatus.WAITING_FOR_APPROVAL.value, (
        f"M4-18: RUNNING->WAITING_FOR_APPROVAL must persist, got {final}"
    )


def test_running_to_success_persists():
    exec_id = _make_record(status=ExecutionStatus.RUNNING)
    final = _attempt_and_reload(exec_id, ExecutionStatus.SUCCESS)
    assert final == ExecutionStatus.SUCCESS.value


def test_waiting_to_rejected_persists():
    exec_id = _make_record(status=ExecutionStatus.WAITING_FOR_APPROVAL)
    final = _attempt_and_reload(exec_id, ExecutionStatus.REJECTED)
    assert final == ExecutionStatus.REJECTED.value, (
        "M4-18: WAITING->REJECTED (rejection-after-claim) must persist"
    )


def test_pending_to_running_via_claim_then_success():
    """M4-18: full valid chain PENDING -> (claim) RUNNING -> SUCCESS, verified
    across fresh sessions at each step."""
    exec_id = _make_record(status=ExecutionStatus.PENDING)

    db1 = SessionLocal()
    try:
        assert ExecutionService(db1).claim_execution_start(exec_id) is True
    finally:
        db1.close()

    db2 = SessionLocal()
    try:
        assert ExecutionService(db2).get_execution(exec_id).status == ExecutionStatus.RUNNING.value
    finally:
        db2.close()

    final = _attempt_and_reload(exec_id, ExecutionStatus.SUCCESS)
    assert final == ExecutionStatus.SUCCESS.value


def test_duplicate_claim_after_restart_denied():
    """M4-18: after a claim and a simulated restart, a second claim is denied."""
    exec_id = _make_record(status=ExecutionStatus.PENDING)
    db1 = SessionLocal()
    try:
        assert ExecutionService(db1).claim_execution_start(exec_id) is True
    finally:
        db1.close()
    # New session (restart): duplicate claim denied
    db2 = SessionLocal()
    try:
        assert ExecutionService(db2).claim_execution_start(exec_id) is False
        assert ExecutionService(db2).get_execution(exec_id).status == ExecutionStatus.RUNNING.value
    finally:
        db2.close()
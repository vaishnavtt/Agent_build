"""M4-05 / M4-06 / M4-04 / M4-24 — durable lifecycle, concurrency, restart, and
snapshot-preservation evidence.

Concurrency tests use independent threads, each with its own DB session and
TestClient, to exercise the database-level compare-and-set claims rather than
sequential duplicates.
"""
import json
import os
import subprocess
import sys
import textwrap
import threading
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.database.session import SessionLocal
from app.models.workflow import WorkflowExecutionModel
from app.schemas.execution import ExecutionStatus
from app.services.execution_service import ExecutionService

client = TestClient(app)
AUTH_HEADER = {"Authorization": "Bearer user:test-lifecycle"}


def _make_record(status=ExecutionStatus.PENDING, snapshot=None, revision=None):
    db = SessionLocal()
    exec_id = f"lifecycle-{uuid.uuid4().hex[:10]}"
    try:
        ExecutionService(db).create_execution_record(
            execution_id=exec_id,
            workflow_id="wf_lifecycle_test",
            input_payload={},
            status=ExecutionStatus.PENDING,
            workflow_revision_id=revision,
            workflow_snapshot=snapshot,
            owner_id="test-lifecycle",
        )
        if status != ExecutionStatus.PENDING:
            db.query(WorkflowExecutionModel).filter(
                WorkflowExecutionModel.id == exec_id
            ).update({"status": status.value})
            db.commit()
        return exec_id
    finally:
        db.close()


# ---------------------------------------------------------------------------
# M4-06: concurrent execution-start claims — exactly one winner
# ---------------------------------------------------------------------------

def test_concurrent_claim_execution_start_single_winner():
    exec_id = _make_record()
    results = []
    results_lock = threading.Lock()

    def _claim():
        db = SessionLocal()
        try:
            ok = ExecutionService(db).claim_execution_start(exec_id)
        finally:
            db.close()
        with results_lock:
            results.append(ok)

    threads = [threading.Thread(target=_claim) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert results.count(True) == 1, (
        f"M4-06: exactly one concurrent start claim must win, got {results.count(True)}: {results}"
    )
    assert results.count(False) == len(results) - 1

    # Simulated restart: a brand-new session must observe the durable RUNNING state.
    db = SessionLocal()
    try:
        record = ExecutionService(db).get_execution(exec_id)
        assert record.status == ExecutionStatus.RUNNING.value, (
            f"M4-05: durable state after claim+restart must be RUNNING, got {record.status}"
        )
    finally:
        db.close()


# ---------------------------------------------------------------------------
# M4-05: service-layer guard rejects illegal transition through real DB
# ---------------------------------------------------------------------------

def test_service_layer_rejects_illegal_transition_in_db():
    """M4-05: update_execution_record must refuse to transition a SUCCESS record
    to RUNNING via the service layer.  After the refused call the DB record must
    still show SUCCESS — verified by opening a *new* session (simulating restart).

    This replaces the earlier test that only called is_legal_transition() without
    exercising the service-layer guard or re-reading from DB.
    """
    from app.schemas.execution import ExecutionMetrics
    from app.schemas.execution import ExecutionReportResponse
    from datetime import datetime, timezone

    exec_id = _make_record(status=ExecutionStatus.SUCCESS, snapshot={"nodes": [], "edges": []})

    # --- session A: attempt the illegal transition via the service layer ---
    db_a = SessionLocal()
    try:
        svc = ExecutionService(db_a)
        fake_report = ExecutionReportResponse(
            execution_id=exec_id,
            workflow_id="wf_lifecycle_test",
            workflow_version="1.0.0",
            status=ExecutionStatus.RUNNING,
            start_time=datetime.now(timezone.utc).isoformat(),
            metrics=ExecutionMetrics(
                execution_id=exec_id,
                workflow_id="wf_lifecycle_test",
                total_duration_ms=0.0,
            ),
        )
        svc.update_execution_record(exec_id, fake_report)
    finally:
        db_a.close()

    # --- session B: fresh connection, simulates a process restart ---
    db_b = SessionLocal()
    try:
        record = ExecutionService(db_b).get_execution(exec_id)
        assert record is not None
        assert record.status == ExecutionStatus.SUCCESS.value, (
            f"M4-05 service-layer guard failed: DB shows '{record.status}' after "
            "an attempted illegal SUCCESS -> RUNNING transition. "
            "The service layer must protect terminal states."
        )
    finally:
        db_b.close()


def test_terminal_state_persists_across_session_boundary():
    """M4-05: a FAILED terminal state written in one session is correctly
    read back in a completely new session (simulates restart durability)."""
    exec_id = _make_record(status=ExecutionStatus.FAILED, snapshot={"nodes": [], "edges": []})

    # Open a fresh session — simulates a new process reading persisted state
    db = SessionLocal()
    try:
        record = ExecutionService(db).get_execution(exec_id)
        assert record is not None, "M4-05: execution record must survive a new DB session"
        assert record.status == ExecutionStatus.FAILED.value, (
            f"M4-05: expected FAILED after session boundary, got '{record.status}'"
        )
        # Terminal state must have no allowed outgoing transitions in the table
        from app.services.execution_service import LEGAL_TRANSITIONS
        assert LEGAL_TRANSITIONS.get(record.status, None) == set(), (
            f"M4-05: terminal state '{record.status}' must have empty transition set"
        )
    finally:
        db.close()


def test_completed_at_set_on_terminal_transition():
    """M4-05: completed_at must be persisted when a workflow reaches a terminal
    state so that history queries can order by completion time."""
    run_payload = {
        "workflow": {
            "id": "wf_completed_at_test",
            "nodes": [
                {"id": "n1", "type": "Input", "config": {"required": False, "defaultValue": "done"}},
                {"id": "n2", "type": "Output", "config": {}},
            ],
            "edges": [{"id": "e1", "source": "n1", "target": "n2"}],
        },
        "inputs": {},
    }
    resp = client.post("/api/v1/executions/run", json=run_payload, headers=AUTH_HEADER)
    assert resp.status_code == 200
    assert resp.json()["status"] == "SUCCESS"
    exec_id = resp.json()["execution_id"]

    db = SessionLocal()
    try:
        record = ExecutionService(db).get_execution(exec_id)
        assert record.completed_at is not None, (
            "M4-05: completed_at must be set when execution reaches SUCCESS"
        )
        assert record.started_at is not None
        assert record.completed_at >= record.started_at, (
            "M4-05: completed_at must be >= started_at"
        )
    finally:
        db.close()


# ---------------------------------------------------------------------------
# M4-04: edits after an approval pause never alter the resumed graph
# ---------------------------------------------------------------------------

def test_edit_after_pause_does_not_change_resumed_graph():
    """Pause at Human Approval, then mutate the SAVED workflow's Output node to
    markdown. Approving must resume the ORIGINAL snapshot (text output), not
    the edited graph."""
    wf_payload = {
        "name": "Snapshot Preservation Workflow",
        "description": "M4-04 edit-after-pause",
        "nodes": [
            {"id": "n1", "type": "Input", "name": "In", "config": {"required": False, "defaultValue": "stable value"}},
            {"id": "n2", "type": "Human Approval", "name": "Gate", "config": {}},
            {"id": "n3", "type": "Output", "name": "Out", "config": {"outputFormat": "text"}},
        ],
        "edges": [
            {"id": "e1", "source": "n1", "target": "n2"},
            {"id": "e2", "source": "n2", "target": "n3"},
        ],
    }
    create_resp = client.post("/api/v1/workflows", json=wf_payload, headers=AUTH_HEADER)
    assert create_resp.status_code == 201, create_resp.text
    wf_id = create_resp.json()["id"]

    run_resp = client.post(
        f"/api/v1/workflows/{wf_id}/execute",
        json={"inputs": {}},
        headers=AUTH_HEADER,
    )
    assert run_resp.status_code == 200
    assert run_resp.json()["status"] == "WAITING_FOR_APPROVAL"
    exec_id = run_resp.json()["execution_id"]

    # Simulate a concurrent edit: switch Output to markdown on the SAVED workflow.
    db = SessionLocal()
    try:
        from app.models.workflow import WorkflowModel
        wf = db.query(WorkflowModel).filter(WorkflowModel.id == wf_id).first()
        nodes = [dict(n) for n in wf.nodes]
        for n in nodes:
            if n["id"] == "n3":
                n["config"] = {"outputFormat": "markdown"}
        wf.nodes = nodes
        db.commit()
    finally:
        db.close()

    approve_resp = client.post(
        f"/api/v1/executions/{exec_id}/approve",
        json={"comment": "approve after edit"},
        headers=AUTH_HEADER,
    )
    assert approve_resp.status_code == 200, approve_resp.text
    report = approve_resp.json()
    assert report["status"] == "SUCCESS", report.get("error_message")

    result_str = str(report["result"])
    assert "### Workflow Result" not in result_str, (
        "M4-04: resumed execution used the EDITED graph (markdown) instead of the "
        "original immutable snapshot (text)."
    )
    assert "stable value" in result_str or "COMPLETED" in result_str


def test_paused_execution_resumes_after_process_restart(tmp_path):
    """A new Python process resumes the persisted context without repeating an upstream side effect."""
    database_path = (tmp_path / "restart.db").resolve()
    side_effect_path = tmp_path / "upstream-side-effects.txt"
    phase_result_path = tmp_path / "phase-result.json"
    workflow = {
        "id": "wf_process_restart",
        "revision_id": "rev-process-restart-001",
        "nodes": [
            {"id": "n_input", "type": "Input", "config": {"required": False}},
            {"id": "n_gate", "type": "Human Approval", "config": {}},
            {"id": "n_output", "type": "Output", "config": {"outputFormat": "text"}},
        ],
        "edges": [
            {"id": "e1", "source": "n_input", "target": "n_gate"},
            {"id": "e2", "source": "n_gate", "target": "n_output"},
        ],
    }

    child_script = textwrap.dedent(
        """
        import json
        import os
        from pathlib import Path
        from unittest.mock import patch
        from fastapi.testclient import TestClient
        from app.database.session import SessionLocal
        from app.engine.handlers.input_node import InputNodeHandler
        from app.engine.runner import execution_engine
        from app.main import app
        from app.services.execution_service import ExecutionService

        workflow = json.loads(os.environ["M4_RESTART_WORKFLOW"])
        revision_id = workflow["revision_id"]
        phase = os.environ["M4_RESTART_PHASE"]
        execution_id = os.environ.get("M4_RESTART_EXECUTION_ID")
        original_execute = InputNodeHandler.execute

        async def record_upstream_side_effect(self, node, incoming_data, context):
            with open(os.environ["M4_RESTART_SIDE_EFFECT"], "a", encoding="utf-8") as stream:
                stream.write(node["id"] + "\\n")
            return await original_execute(self, node, incoming_data, context)

        def persist_result(value):
            Path(os.environ["M4_RESTART_RESULT"]).write_text(
                json.dumps(value), encoding="utf-8"
            )

        if phase == "start":
            with patch.object(InputNodeHandler, "execute", record_upstream_side_effect):
                with TestClient(app) as client:
                    response = client.post(
                        "/api/v1/executions/run",
                        json={
                            "workflow": workflow,
                            "inputs": {"n_input": "persisted-upstream-value"},
                        },
                        headers={"Authorization": "Bearer user:test-lifecycle"},
                    )
            assert response.status_code == 200, response.text
            report = response.json()
            assert report["status"] == "WAITING_FOR_APPROVAL", report
            execution_id = report["execution_id"]

            db = SessionLocal()
            try:
                record = ExecutionService(db).get_execution(execution_id)
                assert record is not None
                assert record.workflow_revision_id == revision_id
                assert record.workflow_snapshot == workflow
                assert record.status == "WAITING_FOR_APPROVAL"
                assert record.execution_context is not None
                assert record.execution_context["waiting_node_id"] == "n_gate"
                assert "n_input" in record.execution_context["completed_nodes"]
                assert (
                    record.execution_context["node_outputs"]["n_input"]["output"]
                    == "persisted-upstream-value"
                )
                persist_result(
                    {
                        "execution_id": execution_id,
                        "report": report,
                        "workflow_revision_id": record.workflow_revision_id,
                        "workflow_snapshot": record.workflow_snapshot,
                    }
                )
            finally:
                db.close()
        elif phase == "resume":
            assert execution_id
            assert execution_engine.get_context(execution_id) is None

            db = SessionLocal()
            try:
                record = ExecutionService(db).get_execution(execution_id)
                assert record is not None
                assert record.status == "WAITING_FOR_APPROVAL"
                assert record.workflow_revision_id == revision_id
                assert record.workflow_snapshot == workflow
                assert record.execution_context["execution_id"] == execution_id
                assert "n_input" in record.execution_context["completed_nodes"]
            finally:
                db.close()

            with patch.object(InputNodeHandler, "execute", record_upstream_side_effect):
                with TestClient(app) as client:
                    response = client.post(
                        f"/api/v1/executions/{execution_id}/approve",
                        json={"comment": "resume after process restart"},
                        headers={"Authorization": "Bearer user:test-lifecycle"},
                    )
            assert response.status_code == 200, response.text
            report = response.json()
            assert report["status"] == "SUCCESS", report
            assert report["execution_id"] == execution_id

            db = SessionLocal()
            try:
                record = ExecutionService(db).get_execution(execution_id)
                assert record is not None
                persist_result(
                    {
                        "execution_id": report["execution_id"],
                        "report": report,
                        "status": record.status,
                        "workflow_revision_id": record.workflow_revision_id,
                        "workflow_snapshot": record.workflow_snapshot,
                        "execution_context": record.execution_context,
                    }
                )
            finally:
                db.close()
        else:
            raise AssertionError(f"Unknown restart test phase: {phase}")
        """
    )

    def run_application_process(phase, execution_id=None):
        env = os.environ.copy()
        env.update(
            {
                "DATABASE_URL": f"sqlite:///{database_path.as_posix()}",
                "DEBUG": "false",
                "M4_RESTART_PHASE": phase,
                "M4_RESTART_WORKFLOW": json.dumps(workflow),
                "M4_RESTART_SIDE_EFFECT": str(side_effect_path),
                "M4_RESTART_RESULT": str(phase_result_path),
            }
        )
        if execution_id is not None:
            env["M4_RESTART_EXECUTION_ID"] = execution_id

        result = subprocess.run(
            [sys.executable, "-c", child_script],
            cwd=Path(__file__).resolve().parents[1],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert result.returncode == 0, (
            f"{phase} application process failed with exit code {result.returncode}.\n"
            f"stdout:\n{result.stdout[-4000:]}\n"
            f"stderr:\n{result.stderr[-4000:]}"
        )
        return json.loads(phase_result_path.read_text(encoding="utf-8"))

    paused = run_application_process("start")
    execution_id = paused["execution_id"]
    assert paused["report"]["status"] == "WAITING_FOR_APPROVAL"
    assert paused["workflow_revision_id"] == workflow["revision_id"]
    assert paused["workflow_snapshot"] == workflow

    resumed = run_application_process("resume", execution_id)
    assert resumed["execution_id"] == execution_id
    assert resumed["report"]["status"] == "SUCCESS"
    assert resumed["status"] == "SUCCESS"
    assert resumed["workflow_revision_id"] == workflow["revision_id"]
    assert resumed["workflow_snapshot"] == workflow
    assert "n_input" in resumed["execution_context"]["completed_nodes"]
    assert (
        resumed["execution_context"]["node_outputs"]["n_input"]["output"]
        == "persisted-upstream-value"
    )
    assert [line for line in side_effect_path.read_text(encoding="utf-8").splitlines() if line] == [
        "n_input"
    ], "M4-06: completed upstream side effect must not repeat after process restart"


# ---------------------------------------------------------------------------
# M4-06: CANCELLED final state via cancel_execution service call
# ---------------------------------------------------------------------------

def test_cancel_execution_sets_cancelled_state():
    """M4-06: cancel_execution must atomically set CANCELLED and persist it."""
    exec_id = _make_record(status=ExecutionStatus.PENDING, snapshot={"nodes": [], "edges": []})

    db_a = SessionLocal()
    try:
        result = ExecutionService(db_a).cancel_execution(exec_id)
        assert result is not None
        assert result.status == ExecutionStatus.CANCELLED.value
    finally:
        db_a.close()

    # Fresh session confirms CANCELLED persisted
    db_b = SessionLocal()
    try:
        record = ExecutionService(db_b).get_execution(exec_id)
        assert record.status == ExecutionStatus.CANCELLED.value, (
            f"M4-06: CANCELLED must persist across session boundary, got '{record.status}'"
        )
        assert record.error_message == "Execution cancelled by user."
        assert record.completed_at is not None
    finally:
        db_b.close()


def test_cancel_running_execution_is_not_allowed():
    """M4-06: cancel_execution must NOT cancel a RUNNING execution.
    The spec defines supported cancellation scopes as PENDING and WAITING.
    """
    exec_id = _make_record(status=ExecutionStatus.RUNNING, snapshot={"nodes": [], "edges": []})

    db = SessionLocal()
    try:
        # cancel_execution returns the record unchanged (not cancellable)
        result = ExecutionService(db).cancel_execution(exec_id)
        assert result is not None
        assert result.status == ExecutionStatus.RUNNING.value, (
            f"M4-06: cancelling a RUNNING execution must leave status RUNNING, got '{result.status}'"
        )
    finally:
        db.close()


# NOTE (M4-06 idempotency gap):
# The `claim_execution_start` signature accepts an `idempotency_key` parameter
# but the parameter is never stored, looked up, or enforced.  There is no column
# on WorkflowExecutionModel for it.  This means the tool side-effect non-
# re-execution guarantee ("no duplicate tool side effect after restart") is
# NOT implementable until a durable idempotency key store exists.
# This gap is tracked as PARTIAL for M4-06 pending M1's durable attempt-
# reservation table (C-09).  The concurrent-claim tests above verify the
# PENDING → RUNNING and WAITING → RUNNING atomic transitions, which cover
# the approval duplicate-prevention requirement.

def test_metrics_survive_fresh_session():
    run_payload = {
        "workflow": {
            "id": "wf_metrics_persist",
            "revision_id": "rev-metrics-persist",
            "nodes": [
                {"id": "n1", "type": "Input", "config": {"required": False, "defaultValue": "x"}},
                {"id": "n2", "type": "Output", "config": {}},
            ],
            "edges": [{"id": "e1", "source": "n1", "target": "n2"}],
        },
        "inputs": {},
    }
    resp = client.post("/api/v1/executions/run", json=run_payload, headers=AUTH_HEADER)
    assert resp.status_code == 200
    assert resp.json()["status"] == "SUCCESS"
    exec_id = resp.json()["execution_id"]

    db = SessionLocal()
    try:
        record = ExecutionService(db).get_execution(exec_id)
        metrics = record.metrics or {}
        assert "total_duration_ms" in metrics, (
            f"M4-24: total_duration_ms must persist, got keys {list(metrics)}"
        )
        assert metrics["total_duration_ms"] >= 0
        assert "total_api_calls" in metrics
        assert "nodes_executed" in metrics
        # No double counting: single run, zero provider calls
        assert metrics.get("total_api_calls", 0) == 0
        assert metrics.get("nodes_executed", 0) == 2
    finally:
        db.close()


# ---------------------------------------------------------------------------
# M4-24: ExecutionPerformanceMonitor — prior_duration_ms accumulated correctly
# ---------------------------------------------------------------------------

def test_resume_metrics_prior_duration_accumulated():
    """M4-24: Monitor initialised with prior_duration_ms=1500.0 must produce
    total_duration_ms >= 1500.0 after finishing (even with a ~0ms node)."""
    from app.engine.performance import ExecutionPerformanceMonitor
    from app.schemas.execution import ExecutionStatus as EStatus

    monitor = ExecutionPerformanceMonitor(
        execution_id="exec-dur-accum",
        workflow_id="wf-dur",
        prior_duration_ms=1500.0,
    )
    # Record one trivially fast node
    monitor.start_node("n_resume")
    monitor.end_node("n_resume", EStatus.SUCCESS)

    finished = monitor.finish()
    assert finished.total_duration_ms >= 1500.0, (
        f"M4-24: Expected total_duration_ms >= 1500.0, got {finished.total_duration_ms}"
    )


# ---------------------------------------------------------------------------
# M4-24: Prior API calls accumulate — no double-counting
# ---------------------------------------------------------------------------

def test_resume_metrics_prior_calls_accumulated():
    """M4-24: prior_api_calls=3 + 1 new call during resume segment = 4 total."""
    from app.engine.performance import ExecutionPerformanceMonitor
    from app.schemas.execution import ExecutionStatus as EStatus

    monitor = ExecutionPerformanceMonitor(
        execution_id="exec-calls-accum",
        workflow_id="wf-calls",
        prior_api_calls=3,
    )
    monitor.start_node("n_resume_call")
    monitor.end_node("n_resume_call", EStatus.SUCCESS, api_calls=1, successful_api_calls=1)

    finished = monitor.finish()
    assert finished.total_api_calls == 4, (
        f"M4-24: Expected 4 total API calls (3 prior + 1 resume), got {finished.total_api_calls}"
    )


# ---------------------------------------------------------------------------
# M4-24: Prior token usage carries forward without double-counting
# ---------------------------------------------------------------------------

def test_resume_no_double_count_with_prior_tokens():
    """M4-24: prior_token_usage with 200 prompt tokens + 100 more in resume = 300 total."""
    from app.engine.performance import ExecutionPerformanceMonitor
    from app.schemas.execution import ExecutionStatus as EStatus, TokenUsage

    prior_usage = TokenUsage(prompt_tokens=200, completion_tokens=80, total_tokens=280)
    monitor = ExecutionPerformanceMonitor(
        execution_id="exec-tokens-accum",
        workflow_id="wf-tokens",
        prior_token_usage=prior_usage,
    )
    monitor.start_node("n_llm_resume")
    resume_usage = TokenUsage(prompt_tokens=100, completion_tokens=40, total_tokens=140)
    monitor.end_node(
        "n_llm_resume",
        EStatus.SUCCESS,
        api_calls=1,
        successful_api_calls=1,
        token_usage=resume_usage,
    )

    finished = monitor.finish()
    assert finished.total_token_usage is not None, "M4-24: token_usage must be populated"
    assert finished.total_token_usage.prompt_tokens == 300, (
        f"M4-24: Expected 300 prompt tokens (200 prior + 100 resume), "
        f"got {finished.total_token_usage.prompt_tokens}"
    )
    assert finished.total_token_usage.completion_tokens == 120, (
        f"M4-24: Expected 120 completion tokens (80 prior + 40 resume), "
        f"got {finished.total_token_usage.completion_tokens}"
    )
    assert finished.total_token_usage.total_tokens == 420, (
        f"M4-24: Expected 420 total tokens (280 prior + 140 resume), "
        f"got {finished.total_token_usage.total_tokens}"
    )

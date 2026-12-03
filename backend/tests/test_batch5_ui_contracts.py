"""Batch 5 — M4-25/26 backend contracts that the live UI depends on.

The frontend reload/history paths consume these exact endpoint shapes:
  GET /api/v1/executions            -> execution history list
  GET /api/v1/executions/{id}       -> current-execution reload by run ID
  GET /api/v1/executions/{id}/logs  -> node-log step reconstruction

These tests pin the field contract so a UI reload cannot break silently.
(Browser acceptance itself remains PENDING — no browser tooling here.)
"""
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.schemas.execution import ExecutionStatus

client = TestClient(app)
AUTH_HEADER = {"Authorization": "Bearer user:test-batch5"}


def _run_success_workflow():
    wf = {
        "workflow": {
            "id": "wf_ui_reload",
            "revision_id": "rev-ui-reload",
            "nodes": [
                {"id": "n1", "type": "Input", "config": {"required": False, "defaultValue": "ui"}},
                {"id": "n2", "type": "Output", "config": {}},
            ],
            "edges": [{"id": "e1", "source": "n1", "target": "n2"}],
        },
        "inputs": {},
    }
    resp = client.post("/api/v1/executions/run", json=wf, headers=AUTH_HEADER)
    assert resp.status_code == 200
    assert resp.json()["status"] == "SUCCESS"
    return resp.json()["execution_id"]


def test_execution_detail_fields_for_ui_reload():
    """M4-26: GET /executions/{id} must expose the fields the UI reload mapper
    consumes: execution_id, workflow_id, status, metrics.total_duration_ms,
    started_at, error_message."""
    exec_id = _run_success_workflow()

    resp = client.get(f"/api/v1/executions/{exec_id}", headers=AUTH_HEADER)
    assert resp.status_code == 200
    body = resp.json()
    assert body["execution_id"] == exec_id
    assert body["status"] == ExecutionStatus.SUCCESS.value
    assert "metrics" in body
    assert "total_duration_ms" in body["metrics"]
    assert body["metrics"]["total_duration_ms"] >= 0
    assert "started_at" in body
    assert body["workflow_id"] == "wf_ui_reload"


def test_execution_history_list_fields_for_ui():
    """M4-25/26: GET /executions returns real, owner-scoped records with the
    list-contract fields; the UI history mapper consumes exactly these."""
    _run_success_workflow()

    resp = client.get("/api/v1/executions?limit=20", headers=AUTH_HEADER)
    assert resp.status_code == 200
    items = resp.json()
    assert isinstance(items, list)
    assert len(items) >= 1, "at least one record must be visible to the owner"
    for item in items:
        assert set(["execution_id", "status", "started_at", "workflow_id"]) <= set(item.keys())


def test_execution_logs_shape_for_step_reconstruction():
    """M4-26: GET /executions/{id}/logs entries carry node_id, node_type,
    status, start_time, duration_ms — the fields the UI uses to rebuild the
    step timeline after a reload."""
    exec_id = _run_success_workflow()

    resp = client.get(f"/api/v1/executions/{exec_id}/logs", headers=AUTH_HEADER)
    assert resp.status_code == 200
    logs = resp.json()
    assert len(logs) >= 2
    for entry in logs:
        assert entry["node_id"]
        assert entry["node_type"]
        assert entry["status"]
        assert "start_time" in entry
        assert "duration_ms" in entry


def test_waiting_execution_detail_drives_approval_banner():
    """M4-26: a paused execution's detail response exposes the WAITING status
    the UI needs to render the sign-off banner after a reload; approving via
    the wired endpoint then reflects SUCCESS on the next reload."""
    wf = {
        "workflow": {
            "id": "wf_ui_wait",
            "revision_id": "rev-ui-wait",
            "nodes": [
                {"id": "n1", "type": "Input", "config": {"required": False, "defaultValue": "x"}},
                {"id": "n2", "type": "Human Approval", "config": {}},
                {"id": "n3", "type": "Output", "config": {}},
            ],
            "edges": [
                {"id": "e1", "source": "n1", "target": "n2"},
                {"id": "e2", "source": "n2", "target": "n3"},
            ],
        },
        "inputs": {},
    }
    run_resp = client.post("/api/v1/executions/run", json=wf, headers=AUTH_HEADER)
    assert run_resp.status_code == 200
    assert run_resp.json()["status"] == "WAITING_FOR_APPROVAL"
    exec_id = run_resp.json()["execution_id"]

    # Reload by ID — the UI reload path
    detail = client.get(f"/api/v1/executions/{exec_id}", headers=AUTH_HEADER)
    assert detail.status_code == 200
    assert detail.json()["status"] == "WAITING_FOR_APPROVAL"

    # Approve via the UI-wired endpoint, then reload again → SUCCESS
    approve = client.post(
        f"/api/v1/executions/{exec_id}/approve",
        json={"comment": "approved via monitor reload flow"},
        headers=AUTH_HEADER,
    )
    assert approve.status_code == 200
    assert approve.json()["status"] == "SUCCESS"
    detail2 = client.get(f"/api/v1/executions/{exec_id}", headers=AUTH_HEADER)
    assert detail2.json()["status"] == "SUCCESS"

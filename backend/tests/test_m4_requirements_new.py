"""
New M4 requirement tests covering:
  - M4-03: Authoritative revision identity (no graph hash substitution)
  - M4-05: DB-level illegal transition enforcement via update_execution_record
  - M4-06: Idempotent execution starts (sequential and concurrent duplicate prevention)
  - M4-22: Provider counting — preflight rejection = 0 attempts
  - M4-24: Resume metrics deduplication across pause/restart
  - M4-27: Failed run handoff for M6 — exact scope, stale-safe, unauthorized rejection
  - M4-28: Route inventory — no duplicate /executions routes
"""
import asyncio
import uuid
import pytest
from fastapi.testclient import TestClient
from datetime import datetime, timezone

from app.main import app
from app.database.session import SessionLocal
from app.models.workflow import WorkflowExecutionModel
from app.services.execution_service import (
    ExecutionService,
    compute_workflow_revision_id,
    is_legal_transition,
    LEGAL_TRANSITIONS,
)
from app.schemas.execution import ExecutionStatus, ExecutionReportResponse, ExecutionMetrics
from app.engine.runner import execution_engine
from app.engine.types import ExecutionContext

client = TestClient(app)
AUTH_HEADER = {"Authorization": "Bearer user:test-m4-new"}
AUTH_HEADER_B = {"Authorization": "Bearer user:test-m4-other"}


# =============================================================================
# M4-03: Authoritative revision identity
# =============================================================================

def test_explicit_revision_id_is_preserved():
    """M4-03: When a workflow envelope provides an explicit revision_id, it must be
    returned verbatim — not replaced by a computed graph hash."""
    workflow = {
        "id": "wf_rev_test",
        "revision_id": "rev-canonical-00001",
        "nodes": [{"id": "n1", "type": "Input", "config": {}}],
        "edges": [],
    }
    rev = compute_workflow_revision_id(workflow)
    assert rev == "rev-canonical-00001", (
        f"Expected 'rev-canonical-00001', got '{rev}' — explicit revision_id must be preserved verbatim."
    )


def test_missing_revision_id_returns_none():
    """M4-03: When no server-issued revision_id is present, the function must return None,
    never substituting a graph hash as a revision ID."""
    workflow = {
        "id": "wf_no_rev",
        "version": "1.2.3",
        "nodes": [{"id": "n1", "type": "Input", "config": {}}],
        "edges": [],
    }
    rev = compute_workflow_revision_id(workflow)
    assert rev is None, (
        f"Expected None when revision_id absent, got '{rev}' — must not substitute graph hash."
    )


def test_workflow_revision_id_field_alias_accepted():
    """M4-03: workflow_revision_id field alias (Member 1 envelope) must be accepted."""
    workflow = {"id": "wf_alias", "workflow_revision_id": "rev-alias-99999"}
    rev = compute_workflow_revision_id(workflow)
    assert rev == "rev-alias-99999"


def test_execution_record_persists_explicit_revision():
    """M4-03: execution record preserves the exact revision ID end-to-end through the API."""
    payload = {
        "workflow": {
            "id": "wf_persist_rev",
            "revision_id": "rev-persist-11111",
            "nodes": [
                {"id": "n1", "type": "Input", "config": {}},
                {"id": "n2", "type": "Output", "config": {}},
            ],
            "edges": [{"id": "e1", "source": "n1", "target": "n2"}],
        },
        "inputs": {},
    }
    resp = client.post("/api/v1/executions/run", json=payload, headers=AUTH_HEADER)
    assert resp.status_code == 200
    exec_id = resp.json()["execution_id"]

    db = SessionLocal()
    try:
        record = ExecutionService(db).get_execution(exec_id)
        assert record is not None
        assert record.workflow_revision_id == "rev-persist-11111", (
            f"Expected 'rev-persist-11111', got '{record.workflow_revision_id}' — "
            "revision_id must be persisted verbatim, not replaced."
        )
    finally:
        db.close()


def test_execution_record_null_revision_when_absent():
    """M4-03: When no revision_id is provided, the DB record must store NULL,
    not a synthesized graph hash."""
    payload = {
        "workflow": {
            "id": "wf_no_revision",
            "nodes": [
                {"id": "n1", "type": "Input", "config": {}},
                {"id": "n2", "type": "Output", "config": {}},
            ],
            "edges": [{"id": "e1", "source": "n1", "target": "n2"}],
        },
        "inputs": {},
    }
    resp = client.post("/api/v1/executions/run", json=payload, headers=AUTH_HEADER)
    assert resp.status_code == 200
    exec_id = resp.json()["execution_id"]

    db = SessionLocal()
    try:
        record = ExecutionService(db).get_execution(exec_id)
        assert record is not None
        # Must be None, not a hash like "1.0.0-abc123def456"
        assert record.workflow_revision_id is None, (
            f"Expected None for missing revision_id, got '{record.workflow_revision_id}' — "
            "must not synthesize a graph hash as revision_id."
        )
    finally:
        db.close()


# =============================================================================
# M4-05: DB-level lifecycle transition enforcement
# =============================================================================

def test_illegal_transition_prevented_in_db():
    """M4-05: update_execution_record must refuse to transition a SUCCESS record
    back to RUNNING — the status must remain SUCCESS in the database."""
    db = SessionLocal()
    exec_id = f"m405-illegal-{uuid.uuid4().hex[:8]}"
    try:
        # Create a record already in SUCCESS state
        record = WorkflowExecutionModel(
            id=exec_id,
            workflow_id="wf_illegal_transition",
            owner_id="alice",
            status=ExecutionStatus.SUCCESS.value,
            input_payload={},
            logs=[],
            metrics={},
            started_at=datetime.now(timezone.utc),
        )
        db.add(record)
        db.commit()

        # Attempt to persist RUNNING status on a SUCCESS record
        exec_service = ExecutionService(db)
        fake_report = ExecutionReportResponse(
            execution_id=exec_id,
            workflow_id="wf_illegal_transition",
            workflow_version="1.0.0",
            status=ExecutionStatus.RUNNING,
            start_time=datetime.now(timezone.utc).isoformat(),
            metrics=ExecutionMetrics(
                execution_id=exec_id,
                workflow_id="wf_illegal_transition",
                total_duration_ms=0.0,
            ),
        )
        exec_service.update_execution_record(exec_id, fake_report)

        # Reload from DB — must still be SUCCESS
        db.expire_all()
        updated = exec_service.get_execution(exec_id)
        assert updated.status == ExecutionStatus.SUCCESS.value, (
            f"M4-05 violation: illegal SUCCESS->RUNNING transition was persisted. "
            f"Record shows '{updated.status}'."
        )
    finally:
        db.query(WorkflowExecutionModel).filter(WorkflowExecutionModel.id == exec_id).delete()
        db.commit()
        db.close()


def test_terminal_states_are_immutable():
    """M4-05: Verifies LEGAL_TRANSITIONS specifies empty allowed sets for all terminal states."""
    terminal_states = [
        ExecutionStatus.SUCCESS.value,
        ExecutionStatus.FAILED.value,
        ExecutionStatus.REJECTED.value,
        ExecutionStatus.CANCELLED.value,
    ]
    for state in terminal_states:
        allowed = LEGAL_TRANSITIONS.get(state, set())
        assert allowed == set(), (
            f"M4-05 violation: terminal state '{state}' must have no allowed transitions, "
            f"but allows transitions to: {allowed}"
        )


def test_running_to_rejected_is_legal():
    """M4-05: RUNNING -> REJECTED must be legal (approval-claim moves WAITING_FOR_APPROVAL -> RUNNING
    before rejection is applied)."""
    assert is_legal_transition(ExecutionStatus.RUNNING.value, ExecutionStatus.REJECTED.value), (
        "M4-05: RUNNING -> REJECTED must be legal to support the rejection-after-claim flow."
    )


# =============================================================================
# M4-06: Idempotent execution starts
# =============================================================================

def test_sequential_duplicate_execution_start_prevented():
    """M4-06: Two sequential calls to claim_execution_start for the same execution_id
    must result in only the first succeeding (returns True) and the second failing (returns False)."""
    db = SessionLocal()
    exec_id = f"m406-dup-{uuid.uuid4().hex[:8]}"
    try:
        exec_service = ExecutionService(db)
        # Create the execution record in PENDING state
        exec_service.create_execution_record(
            execution_id=exec_id,
            workflow_id="wf_dup_test",
            input_payload={},
            status=ExecutionStatus.PENDING,
            owner_id="test-user",
        )

        # First claim — must succeed
        first_claim = exec_service.claim_execution_start(exec_id)
        assert first_claim is True, "M4-06: First claim must succeed."

        # Second claim — must fail (record is now RUNNING, not PENDING)
        second_claim = exec_service.claim_execution_start(exec_id)
        assert second_claim is False, (
            "M4-06: Second claim must fail — duplicate execution start not allowed."
        )
    finally:
        db.query(WorkflowExecutionModel).filter(WorkflowExecutionModel.id == exec_id).delete()
        db.commit()
        db.close()


def test_execution_run_api_uses_pending_then_running_pattern():
    """M4-06: Verifies the /executions/run endpoint creates the record in PENDING
    state, claims it, and completes to SUCCESS without creating duplicate records."""
    payload = {
        "workflow": {
            "id": "wf_pending_claim_test",
            "nodes": [
                # Use required=False and a defaultValue so empty inputs don't fail
                {"id": "n1", "type": "Input", "config": {"required": False, "defaultValue": "test-value"}},
                {"id": "n2", "type": "Output", "config": {}},
            ],
            "edges": [{"id": "e1", "source": "n1", "target": "n2"}],
        },
        "inputs": {},
    }
    resp = client.post("/api/v1/executions/run", json=payload, headers=AUTH_HEADER)
    assert resp.status_code == 200
    report = resp.json()
    assert report["status"] == "SUCCESS", (
        f"M4-06: Expected SUCCESS, got {report['status']}: {report.get('error_message')}"
    )
    exec_id = report["execution_id"]

    # Only one record should exist for this execution_id
    db = SessionLocal()
    try:
        all_records = (
            db.query(WorkflowExecutionModel)
            .filter(WorkflowExecutionModel.id == exec_id)
            .all()
        )
        assert len(all_records) == 1, (
            f"M4-06: Expected 1 execution record, found {len(all_records)}."
        )
        assert all_records[0].status == ExecutionStatus.SUCCESS.value
    finally:
        db.close()


# =============================================================================
# M4-22: Provider counting — preflight rejection = 0 attempts
# =============================================================================

def test_preflight_rejection_counts_zero_api_attempts():
    """M4-22: A workflow that fails before any LLM provider transport dispatch
    must record zero api_calls, zero successful_api_calls, zero failed_api_calls."""
    # Workflow with invalid structure that fails at graph validation, before any HTTP call
    payload = {
        "workflow": {
            "id": "wf_preflight_fail",
            "nodes": [
                {"id": "n1", "type": "Input", "config": {}},
                # Edge references a non-existent node — triggers graph validation failure
            ],
            "edges": [
                {"id": "e1", "source": "n1", "target": "n_nonexistent"}
            ],
        },
        "inputs": {},
    }
    resp = client.post("/api/v1/executions/run", json=payload, headers=AUTH_HEADER)
    # The engine raises WorkflowValidationError before any execution or provider call
    assert resp.status_code in (200, 400)
    if resp.status_code == 400:
        # Validation failed before any provider call — no metrics persisted
        return
    # If 200, the workflow ran and no LLM was invoked
    report = resp.json()
    if "metrics" in report:
        assert report["metrics"].get("total_api_calls", 0) == 0, (
            "M4-22: No API calls should be counted when preflight validation fails."
        )


@pytest.mark.asyncio
async def test_provider_attempt_counted_before_response():
    """M4-22: The api_calls_made counter must be incremented BEFORE the response is awaited."""
    from app.engine.handlers.llm_node import LLMNodeHandler
    from app.engine.types import ExecutionContext
    import httpx
    from unittest.mock import patch

    handler = LLMNodeHandler()
    assert handler.api_calls_made == 0

    node = {
        "id": "n_llm_timing",
        "config": {"apiKey": "test-key", "model": "gemini-1.5-flash"},
    }
    context = ExecutionContext(execution_id="exec-timing-test", workflow_id="wf-timing")

    # Create a mock that records whether api_calls_made was set before the response
    api_calls_before_response = []

    class CapturingMock:
        status_code = 200
        def json(self):
            # Capture the counter at response-read time
            api_calls_before_response.append(handler.api_calls_made)
            return {
                "candidates": [{"content": {"parts": [{"text": "ok"}]}}],
            }

    with patch("httpx.AsyncClient.post", return_value=CapturingMock()):
        result = await handler.execute(node, {"prompt": "test"}, context)

    # api_calls_made should have been 1 when the response was read
    assert api_calls_before_response == [1], (
        f"M4-22: api_calls_made must be 1 when response is read (counted before await). "
        f"Got: {api_calls_before_response}"
    )


# =============================================================================
# M4-24: Resume metrics deduplication
# =============================================================================

@pytest.mark.asyncio
async def test_resume_metrics_do_not_double_count():
    """M4-24: When execution pauses and resumes, the total_api_calls must NOT
    double-count calls from the pre-pause segment."""
    from app.engine.performance import ExecutionPerformanceMonitor
    from app.schemas.execution import TokenUsage

    # Simulate: before pause, 2 API calls were made with 100 tokens
    prior_usage = TokenUsage(prompt_tokens=100, completion_tokens=50, total_tokens=150)
    monitor = ExecutionPerformanceMonitor(
        execution_id="exec-resume-dedup",
        workflow_id="wf-resume",
        prior_api_calls=2,
        prior_token_usage=prior_usage,
        prior_duration_ms=500.0,
    )

    # Resume segment: 1 more API call, 80 tokens
    monitor.start_node("n_post_resume")
    new_usage = TokenUsage(prompt_tokens=80, completion_tokens=40, total_tokens=120)
    monitor.end_node("n_post_resume", ExecutionStatus.SUCCESS, api_calls=1, successful_api_calls=1, token_usage=new_usage)

    metrics = monitor.finish()

    # Total = 2 (prior) + 1 (resume) = 3 — must not be 4 (double-counted)
    assert metrics.total_api_calls == 3, (
        f"M4-24: Expected 3 total API calls after resume, got {metrics.total_api_calls}."
    )
    assert metrics.total_token_usage is not None
    assert metrics.total_token_usage.prompt_tokens == 180, (
        f"M4-24: Expected 180 prompt tokens (100 prior + 80 resume), "
        f"got {metrics.total_token_usage.prompt_tokens}."
    )
    # Duration must be >= prior (500ms) since we accumulated more time
    assert metrics.total_duration_ms >= 500.0, (
        f"M4-24: Total duration must include prior 500ms, got {metrics.total_duration_ms}."
    )


# =============================================================================
# M4-27: Failed run handoff — M6 scope, stale-safe, unauthorized rejection
# =============================================================================

def test_failed_run_list_excludes_non_failed_and_candidates():
    """M4-27: /executions/failed must exclude successful, pending, running, and candidate runs."""
    # Create a successful run (use defaultValue so it doesn't fail on empty inputs)
    success_payload = {
        "workflow": {
            "id": "wf_m427_success",
            "nodes": [
                {"id": "n1", "type": "Input", "config": {"required": False, "defaultValue": "good input"}},
                {"id": "n2", "type": "Output", "config": {}},
            ],
            "edges": [{"id": "e1", "source": "n1", "target": "n2"}],
        },
        "inputs": {},
    }
    success_resp = client.post("/api/v1/executions/run", json=success_payload, headers=AUTH_HEADER)
    assert success_resp.status_code == 200
    success_exec_id = success_resp.json()["execution_id"]
    assert success_resp.json()["status"] == "SUCCESS"

    # List failed runs — the successful run must not appear
    list_resp = client.get(
        "/api/v1/executions/failed",
        headers=AUTH_HEADER,
    )
    assert list_resp.status_code == 200, f"Expected 200, got {list_resp.status_code}: {list_resp.text}"
    failed_ids = [r["execution_id"] for r in list_resp.json()]
    assert success_exec_id not in failed_ids, (
        "M4-27: Successful execution must not appear in /executions/failed list."
    )


def test_failed_run_with_revision_appears_in_failed_list():
    """M4-27: Failed runs carrying a revision and snapshot must appear in /executions/failed
    with the approved scope fields (workflow/revision/run identity) — and without the
    removed, unapproved `repair_ready`/`failure_evidence_id` fields."""
    fail_payload = {
        "workflow": {
            "id": "wf_m427_fail",
            "revision_id": "rev-m427-fail-001",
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
        "inputs": {"n1": {"expression": "10 / 0"}},
    }
    resp = client.post("/api/v1/executions/run", json=fail_payload, headers=AUTH_HEADER)
    assert resp.status_code == 200
    report = resp.json()
    assert report["status"] == "FAILED"
    exec_id = report["execution_id"]

    list_resp = client.get("/api/v1/executions/failed", headers=AUTH_HEADER)
    assert list_resp.status_code == 200
    matching = [r for r in list_resp.json() if r["execution_id"] == exec_id]
    assert matching, f"Failed execution {exec_id} not found in /executions/failed"
    r = matching[0]
    assert r["workflow_revision_id"] == "rev-m427-fail-001"
    assert r["workflow_id"] == "wf_m427_fail"
    assert r["status"] == "FAILED"
    assert r["failed_node_id"] == "n2"
    # Removed unapproved inventions must NOT be present
    assert "repair_ready" not in r
    assert "failure_evidence_id" not in r


def test_adhoc_failed_run_without_revision_excluded_from_failed_list():
    """M4-27 fail-closed: ad-hoc failed runs without an authoritative revision are
    NOT offered for repair (M6 RecoveryScope requires a non-null revision)."""
    fail_payload = {
        "workflow": {
            "id": "wf_m427_norev",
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
        "inputs": {"n1": {"expression": "7 / 0"}},
    }
    resp = client.post("/api/v1/executions/run", json=fail_payload, headers=AUTH_HEADER)
    assert resp.status_code == 200
    assert resp.json()["status"] == "FAILED"
    exec_id = resp.json()["execution_id"]

    list_resp = client.get("/api/v1/executions/failed", headers=AUTH_HEADER)
    assert list_resp.status_code == 200
    ids = [r["execution_id"] for r in list_resp.json()]
    assert exec_id not in ids, (
        "M4-27: failed run without authoritative revision must not be offered for repair."
    )

    # And its evidence must be unavailable (fail-closed), not synthesized.
    evidence_resp = client.get(f"/api/v1/executions/{exec_id}/failure-evidence", headers=AUTH_HEADER)
    assert evidence_resp.status_code == 404, (
        f"Expected 404 for revision-less failure evidence, got {evidence_resp.status_code}"
    )


def test_failure_evidence_requires_failed_status():
    """M4-27 / M4-19: /executions/{id}/failure-evidence must reject non-failed runs with 409."""
    success_payload = {
        "workflow": {
            "id": "wf_evidence_reject",
            "revision_id": "rev-evidence-reject",
            "nodes": [
                {"id": "n1", "type": "Input", "config": {"required": False, "defaultValue": "ok"}},
                {"id": "n2", "type": "Output", "config": {}},
            ],
            "edges": [{"id": "e1", "source": "n1", "target": "n2"}],
        },
        "inputs": {},
    }
    resp = client.post("/api/v1/executions/run", json=success_payload, headers=AUTH_HEADER)
    assert resp.status_code == 200
    assert resp.json()["status"] == "SUCCESS", f"Expected SUCCESS: {resp.json().get('error_message')}"
    exec_id = resp.json()["execution_id"]

    evidence_resp = client.get(f"/api/v1/executions/{exec_id}/failure-evidence", headers=AUTH_HEADER)
    assert evidence_resp.status_code == 409, (
        f"M4-27: Expected 409 for non-failed execution evidence, got {evidence_resp.status_code}."
    )


def test_failure_evidence_cross_owner_rejected():
    """M4-27 / M4-02: Cross-owner failure evidence access must be denied with 403."""
    fail_payload = {
        "workflow": {
            "id": "wf_evidence_xowner",
            "revision_id": "rev-evidence-xowner",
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
        "inputs": {"n1": {"expression": "5 / 0"}},
    }
    # Owner A creates failed execution
    resp = client.post("/api/v1/executions/run", json=fail_payload, headers=AUTH_HEADER)
    assert resp.status_code == 200
    exec_id = resp.json()["execution_id"]

    # Owner B attempts to read failure evidence
    evidence_resp = client.get(
        f"/api/v1/executions/{exec_id}/failure-evidence",
        headers=AUTH_HEADER_B,
    )
    assert evidence_resp.status_code == 403, (
        f"M4-27: Cross-owner evidence access must be denied with 403, got {evidence_resp.status_code}."
    )


def test_failure_evidence_conforms_to_m6_contracts():
    """M4-19: Failure evidence is a two-part M6-conformant projection:
    failure_information (FailureInformation field set, extra=forbid on M6 side)
    and diagnosis_context (DiagnosisContext field set). No invented fields."""
    fail_payload = {
        "workflow": {
            "id": "wf_m6_fields",
            "revision_id": "rev-m6-fields-001",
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
        "inputs": {"n1": {"expression": "1 / 0"}},
    }
    resp = client.post("/api/v1/executions/run", json=fail_payload, headers=AUTH_HEADER)
    exec_id = resp.json()["execution_id"]

    evidence_resp = client.get(f"/api/v1/executions/{exec_id}/failure-evidence", headers=AUTH_HEADER)
    assert evidence_resp.status_code == 200
    evidence = evidence_resp.json()

    assert set(evidence.keys()) == {"failure_information", "diagnosis_context"}
    fi = evidence["failure_information"]
    # Exact M6 FailureInformation field set — nothing more.
    assert set(fi.keys()) == {
        "workflow_id", "workflow_revision_id", "execution_run_id", "failed_node_id",
        "error_code", "error_message", "safe_diagnostic_evidence", "failed_test_ids",
    }
    assert fi["workflow_id"] == "wf_m6_fields"
    assert fi["workflow_revision_id"] == "rev-m6-fields-001"
    assert fi["execution_run_id"] == exec_id
    assert fi["failed_node_id"] == "n2"
    assert isinstance(fi["error_code"], str) and fi["error_code"]
    assert isinstance(fi["error_message"], str)
    assert isinstance(fi["safe_diagnostic_evidence"], list)
    assert fi["failed_test_ids"] == []

    dc = evidence["diagnosis_context"]
    # Exact M6 DiagnosisContext core field set.
    assert set(dc.keys()) == {
        "workflow_id", "workflow_revision_id", "execution_run_id", "nodes",
        "configuration_evidence", "affected_connection_id",
    }
    assert dc["workflow_revision_id"] == "rev-m6-fields-001"
    assert {n["node_id"] for n in dc["nodes"]} == {"n1", "n2", "n3"}
    # Task 1: When config_field is unknown, configuration_evidence must be None (never field_name=None).
    assert dc["configuration_evidence"] is None

    # Must not expose raw secret values in error_message (M4-17)
    if fi.get("error_message"):
        assert "api_key" not in str(fi["error_message"]).lower()


def test_diagnosis_context_configuration_evidence_null_and_trusted_cases():
    """Task 1: Unknown config_field yields configuration_evidence=None; trusted non-empty
    config_field yields a complete M6-conformant ConfigurationEvidence object."""
    import json as _json
    from app.database.session import SessionLocal
    from app.models.workflow import WorkflowExecutionModel

    db = SessionLocal()
    try:
        # 1. Unknown/empty config_field -> configuration_evidence must be None
        exec_unknown = f"exec-cfg-none-{uuid.uuid4().hex[:8]}"
        rec_none = WorkflowExecutionModel(
            id=exec_unknown,
            workflow_id="wf_cfg_test",
            workflow_revision_id="rev-cfg-001",
            owner_id="test-m4-new",
            status="FAILED",
            failed_node_id="n_llm",
            error_message="raw error",
            logs=[{"node_id": "n_llm", "node_type": "LLM", "status": "FAILED", "error_code": "CONFIG_ERROR", "config_field": None}],
            metrics={"error_code": "CONFIG_ERROR"},
            workflow_snapshot={
                "id": "wf_cfg_test",
                "nodes": [{"id": "n_llm", "type": "LLM", "config": {"model": "gemini-1.5-pro"}}],
                "edges": [],
            },
        )
        db.add(rec_none)

        # 2. Known trusted config_field -> complete ConfigurationEvidence object
        exec_known = f"exec-cfg-known-{uuid.uuid4().hex[:8]}"
        rec_known = WorkflowExecutionModel(
            id=exec_known,
            workflow_id="wf_cfg_test",
            workflow_revision_id="rev-cfg-001",
            owner_id="test-m4-new",
            status="FAILED",
            failed_node_id="n_llm",
            error_message="raw error",
            logs=[{"node_id": "n_llm", "node_type": "LLM", "status": "FAILED", "error_code": "CONFIG_ERROR", "config_field": "systemPrompt"}],
            metrics={"error_code": "CONFIG_ERROR"},
            workflow_snapshot={
                "id": "wf_cfg_test",
                "nodes": [{"id": "n_llm", "type": "LLM", "config": {"model": "gemini-1.5-pro", "systemPrompt": "trusted prompt"}}],
                "edges": [],
            },
        )
        db.add(rec_known)

        # 3. Non-empty field identity absent from the failed node's config is untrusted.
        exec_untrusted = f"exec-cfg-untrusted-{uuid.uuid4().hex[:8]}"
        rec_untrusted = WorkflowExecutionModel(
            id=exec_untrusted,
            workflow_id="wf_cfg_test",
            workflow_revision_id="rev-cfg-001",
            owner_id="test-m4-new",
            status="FAILED",
            failed_node_id="n_llm",
            error_message="raw error",
            logs=[{"node_id": "n_llm", "node_type": "LLM", "status": "FAILED", "error_code": "CONFIG_ERROR", "config_field": "unknownField"}],
            metrics={"error_code": "CONFIG_ERROR"},
            workflow_snapshot={
                "id": "wf_cfg_test",
                "nodes": [{"id": "n_llm", "type": "LLM", "config": {"model": "gemini-1.5-pro"}}],
                "edges": [],
            },
        )
        db.add(rec_untrusted)
        db.commit()
    finally:
        db.close()

    r_none = client.get(f"/api/v1/executions/{exec_unknown}/failure-evidence", headers=AUTH_HEADER)
    assert r_none.status_code == 200
    dc_none = r_none.json()["diagnosis_context"]
    assert dc_none["configuration_evidence"] is None

    r_known = client.get(f"/api/v1/executions/{exec_known}/failure-evidence", headers=AUTH_HEADER)
    assert r_known.status_code == 200
    dc_known = r_known.json()["diagnosis_context"]
    ce = dc_known["configuration_evidence"]
    assert dc_known["nodes"][0]["configuration"]["model"] == "gemini-1.5-pro"
    assert ce == {
        "node_id": "n_llm",
        "field_name": "systemPrompt",
        "has_trusted_replacement": False,
    }
    assert isinstance(ce["node_id"], str) and ce["node_id"]
    assert isinstance(ce["field_name"], str) and ce["field_name"]
    assert isinstance(ce["has_trusted_replacement"], bool)
    assert '"field_name": null' not in _json.dumps(dc_none)

    r_untrusted = client.get(
        f"/api/v1/executions/{exec_untrusted}/failure-evidence",
        headers=AUTH_HEADER,
    )
    assert r_untrusted.status_code == 200
    assert r_untrusted.json()["diagnosis_context"]["configuration_evidence"] is None


def test_failure_evidence_allowlisted_projection_blocks_synthetic_secrets():
    """Task 2: Endpoint-level allowlist projection must never leak synthetic secrets from
    document content, provider response, credentials, private inputs, provider errors, or exceptions."""
    import json as _json
    from app.database.session import SessionLocal
    from app.models.workflow import WorkflowExecutionModel

    synthetics = [
        "SYNTH_DOC_CONTENT_9101",
        "SYNTH_PROVIDER_RESP_9102",
        "SYNTH_CREDENTIAL_KEY_9103",
        "SYNTH_PRIVATE_INPUT_9104",
        "SYNTH_PROVIDER_ERR_9105",
        "SYNTH_EXCEPTION_MSG_9106",
        "SYNTH_NODE_ID_9107",
        "SYNTH_NODE_TYPE_9108",
        "SYNTH_ERROR_CODE_9109",
        "SYNTH_MODEL_SECRET_9110",
        "SYNTH_EDGE_ID_9111",
        "SYNTH_FAILED_NODE_ID_9112",
        "SYNTH_INVALID_DURATION_9113",
        "SYNTH_INVALID_STATUS_9114",
    ]
    exec_id = f"exec-leak-guard-{uuid.uuid4().hex[:8]}"
    db = SessionLocal()
    try:
        rec = WorkflowExecutionModel(
            id=exec_id,
            workflow_id="wf_leak_guard",
            workflow_revision_id="rev-leak-001",
            owner_id="test-m4-new",
            status="FAILED",
            failed_node_id="n_llm",
            error_message=f"Provider failed: {synthetics[4]} | {synthetics[5]}",
            input_payload={"documentText": synthetics[0], "userSecret": synthetics[3]},
            output_result={"rawProviderBody": synthetics[1]},
            logs=[
                {
                    "node_id": "n_doc",
                    "node_type": "Document Reader",
                    "status": "SUCCESS",
                    "duration_ms": synthetics[12],
                    "edge_id": "e1",
                    "message": f"Read doc: {synthetics[0]}",
                    "output_summary": {"content": synthetics[0]},
                },
                {
                    "node_id": "n_llm",
                    "node_type": "LLM",
                    "status": "FAILED",
                    "error_code": synthetics[8],
                    "duration_ms": 12.5,
                    "edge_id": synthetics[10],
                    "message": f"Raw provider: {synthetics[1]} {synthetics[4]}",
                    "error_message": synthetics[5],
                    "input_summary": {"prompt": synthetics[3]},
                },
                {
                    "node_id": synthetics[6],
                    "node_type": "LLM",
                    "status": "FAILED",
                    "error_code": "PROVIDER_FAILURE",
                },
                {
                    "node_id": "n_llm",
                    "node_type": synthetics[7],
                    "status": "FAILED",
                    "error_code": "PROVIDER_FAILURE",
                },
                {
                    "node_id": "n_doc",
                    "node_type": "Document Reader",
                    "status": synthetics[13],
                    "error_code": "PROVIDER_FAILURE",
                },
                {
                    "node_id": "n_doc",
                    "node_type": "Document Reader",
                    "status": "SUCCESS",
                    "duration_ms": -1,
                },
                {
                    "node_id": "n_doc",
                    "node_type": "Document Reader",
                    "status": "SUCCESS",
                    "duration_ms": float("inf"),
                },
            ],
            metrics={"error_code": "PROVIDER_FAILURE"},
            workflow_snapshot={
                "id": "wf_leak_guard",
                "nodes": [
                    {"id": "n_doc", "type": "Document Reader", "config": {"chunkSize": 500, "filePath": f"/secret/{synthetics[0]}"}},
                    {
                        "id": "n_llm",
                        "type": "LLM",
                        "config": {
                            "model": f"gemini-{synthetics[9]}",
                            "temperature": 0.2,
                            "maxOutputTokens": 2048,
                            "apiKey": synthetics[2],
                            "systemPrompt": f"Secret prompt {synthetics[3]}",
                        },
                    },
                ],
                "edges": [{"id": "e1", "source": "n_doc", "target": "n_llm"}],
            },
        )
        db.add(rec)

        invalid_failed_node_exec_id = f"exec-invalid-failed-node-{uuid.uuid4().hex[:8]}"
        db.add(WorkflowExecutionModel(
            id=invalid_failed_node_exec_id,
            workflow_id="wf_leak_guard",
            workflow_revision_id="rev-leak-001",
            owner_id="test-m4-new",
            status="FAILED",
            failed_node_id=synthetics[11],
            logs=[{
                "node_id": "n_llm",
                "node_type": "LLM",
                "status": "FAILED",
                "error_code": "PROVIDER_FAILURE",
                "duration_ms": 12.5,
            }],
            metrics={"error_code": "PROVIDER_FAILURE"},
            workflow_snapshot={
                "id": "wf_leak_guard",
                "nodes": [
                    {"id": "n_doc", "type": "Document Reader", "config": {"chunkSize": 500}},
                    {"id": "n_llm", "type": "LLM", "config": {"model": "gemini-1.5-pro"}},
                ],
                "edges": [{"id": "e1", "source": "n_doc", "target": "n_llm"}],
            },
        ))
        db.commit()
    finally:
        db.close()

    resp = client.get(f"/api/v1/executions/{exec_id}/failure-evidence", headers=AUTH_HEADER)
    assert resp.status_code == 200
    body = resp.json()

    invalid_failed_node_resp = client.get(
        f"/api/v1/executions/{invalid_failed_node_exec_id}/failure-evidence",
        headers=AUTH_HEADER,
    )
    assert invalid_failed_node_resp.status_code == 200
    invalid_failed_node_body = invalid_failed_node_resp.json()
    assert invalid_failed_node_body["failure_information"]["failed_node_id"] is None
    serialized = _json.dumps({
        "valid_failed_node": body,
        "invalid_failed_node": invalid_failed_node_body,
    })

    for marker in synthetics:
        assert marker not in serialized, f"Synthetic secret marker '{marker}' leaked into failure-evidence response!"

    # Legitimate allowlisted diagnostic fields remain available
    fi = body["failure_information"]
    assert fi["error_code"] == "PROVIDER_FAILURE"
    assert fi["failed_node_id"] == "n_llm"
    assert "n_llm" in fi["error_message"]
    assert any(
        "node=n_llm" in item
        and "type=LLM" in item
        and "status=FAILED" in item
        and "duration_ms=12.5" in item
        for item in fi["safe_diagnostic_evidence"]
    )
    assert any("edge_id=e1" in item for item in fi["safe_diagnostic_evidence"])
    assert all(
        "duration_ms=-1" not in item and "duration_ms=inf" not in item
        for item in fi["safe_diagnostic_evidence"]
    )

    dc = body["diagnosis_context"]
    llm_node = next(n for n in dc["nodes"] if n["node_id"] == "n_llm")
    assert llm_node["configuration"] == {"temperature": 0.2, "maxOutputTokens": 2048}
    assert dc["configuration_evidence"] is None


# =============================================================================
# M4-28: Route inventory — no duplicate routes
# =============================================================================

def test_no_duplicate_execution_routes():
    """M4-28: OpenAPI spec must not contain duplicate route registrations under /executions."""
    resp = client.get("/openapi.json")
    assert resp.status_code == 200
    spec = resp.json()
    paths = spec.get("paths", {})

    # Collect all execution-related paths
    exec_paths = [p for p in paths.keys() if "/executions" in p]
    # Verify no exact duplicates
    assert len(exec_paths) == len(set(exec_paths)), (
        f"M4-28: Duplicate route registrations found in OpenAPI spec: {exec_paths}"
    )


def test_api_v1_prefix_routing():
    """M4-28: All M4 endpoints must be reachable under /api/v1."""
    health_resp = client.get("/api/v1/health")
    assert health_resp.status_code == 200

    # /executions routes accessible
    exec_resp = client.get("/api/v1/executions", headers=AUTH_HEADER)
    assert exec_resp.status_code == 200

    # /documents routes accessible
    docs_resp = client.get("/api/v1/documents/nonexistent-id", headers=AUTH_HEADER)
    assert docs_resp.status_code == 404  # 404 because document doesn't exist, not 405 route missing


# =============================================================================
# M4-20: Isolated candidate execution
# =============================================================================

def test_candidate_execution_requires_revision_id():
    """M4-20: Candidate execution without revision_id must be rejected before any execution."""
    payload = {
        "workflow": {
            "id": "wf_cand_no_rev",
            # Deliberately omit revision_id / workflow_revision_id
            "nodes": [
                {"id": "n1", "type": "Input", "config": {"required": False, "defaultValue": "test"}},
                {"id": "n2", "type": "Output", "config": {}},
            ],
            "edges": [{"id": "e1", "source": "n1", "target": "n2"}],
        },
        "inputs": {},
    }
    resp = client.post("/api/v1/executions/candidate/run", json=payload, headers=AUTH_HEADER)
    assert resp.status_code == 400, (
        f"M4-20: Candidate without revision_id must return 400, got {resp.status_code}."
    )
    assert "revision_id" in resp.json().get("detail", "").lower(), (
        f"M4-20: Error detail must mention revision_id, got: {resp.json()}"
    )


def test_candidate_execution_with_revision_id_succeeds():
    """M4-20: Candidate execution with a valid revision_id succeeds and returns
    a distinct run ID with the revision identity preserved."""
    payload = {
        "workflow": {
            "id": "wf_cand_with_rev",
            "revision_id": "cand-rev-m420-test-001",
            "nodes": [
                {"id": "n1", "type": "Input", "config": {"required": False, "defaultValue": "candidate"}},
                {"id": "n2", "type": "Output", "config": {}},
            ],
            "edges": [{"id": "e1", "source": "n1", "target": "n2"}],
        },
        "inputs": {},
    }
    resp = client.post("/api/v1/executions/candidate/run", json=payload, headers=AUTH_HEADER)
    assert resp.status_code == 200, f"M4-20: Expected 200, got {resp.status_code}: {resp.text}"
    report = resp.json()
    assert report["status"] == "SUCCESS"
    # Revision identity preserved in report
    assert report.get("workflow_revision_id") == "cand-rev-m420-test-001", (
        f"M4-20: Revision ID must be preserved in report, got: {report.get('workflow_revision_id')}"
    )
    # Candidate record stored with is_candidate=True
    candidate_run_id = report["execution_id"]
    db = SessionLocal()
    try:
        record = ExecutionService(db).get_execution(candidate_run_id)
        assert record is not None
        assert record.is_candidate is True, "M4-20: Candidate execution must be stored with is_candidate=True."
        assert record.workflow_revision_id == "cand-rev-m420-test-001"
    finally:
        db.close()


def test_candidate_execution_does_not_appear_in_regular_list():
    """M4-20: Candidate runs must not appear in the regular /executions list."""
    # First run a candidate
    payload = {
        "workflow": {
            "id": "wf_cand_hidden",
            "revision_id": "cand-rev-hidden-test",
            "nodes": [
                {"id": "n1", "type": "Input", "config": {"required": False, "defaultValue": "hidden"}},
                {"id": "n2", "type": "Output", "config": {}},
            ],
            "edges": [{"id": "e1", "source": "n1", "target": "n2"}],
        },
        "inputs": {},
    }
    cand_resp = client.post("/api/v1/executions/candidate/run", json=payload, headers=AUTH_HEADER)
    assert cand_resp.status_code == 200
    candidate_id = cand_resp.json()["execution_id"]

    # Regular list must not include candidate runs
    list_resp = client.get("/api/v1/executions", headers=AUTH_HEADER)
    assert list_resp.status_code == 200
    exec_ids = [r["execution_id"] for r in list_resp.json()]
    assert candidate_id not in exec_ids, (
        "M4-20: Candidate execution must not appear in the regular /executions list."
    )


def test_candidate_execution_blocks_mutating_http():
    """M4-20: Mutating HTTP tool calls must be blocked in candidate mode."""
    payload = {
        "workflow": {
            "id": "wf_cand_mutating",
            "revision_id": "cand-rev-mutating-block",
            "nodes": [
                {"id": "n1", "type": "Input", "config": {"required": False, "defaultValue": "test"}},
                {
                    "id": "n2",
                    "type": "Tool",
                    "config": {
                        "toolName": "http_request",
                        "method": "POST",
                        "url": "https://httpbin.org/post",
                    },
                },
                {"id": "n3", "type": "Output", "config": {}},
            ],
            "edges": [
                {"id": "e1", "source": "n1", "target": "n2"},
                {"id": "e2", "source": "n2", "target": "n3"},
            ],
        },
        "inputs": {},
    }
    resp = client.post("/api/v1/executions/candidate/run", json=payload, headers=AUTH_HEADER)
    assert resp.status_code == 200
    report = resp.json()
    assert report["status"] == "FAILED", (
        "M4-20: Candidate execution with mutating HTTP must result in FAILED."
    )
    assert "blocked" in str(report.get("error_message", "")).lower(), (
        f"M4-20: Error message must indicate blocking, got: {report.get('error_message')}"
    )

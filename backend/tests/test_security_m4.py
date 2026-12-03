"""
M4-01 / M4-02 Security tests for the Workflow Execution Engine.

Verifies:
  - Anonymous upload requests are denied (HTTP 401)                 [M4-01]
  - Forged admin identity without admin token is denied (HTTP 403)  [M4-01]
  - Cross-owner document retrieval is denied (HTTP 403)             [M4-02]
  - Valid principal succeeds document upload (HTTP 201)             [M4-01]
  - file_path is not exposed in upload response                     [M4-15]
"""
import io
import pypdf
import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _create_minimal_pdf() -> bytes:
    writer = pypdf.PdfWriter()
    writer.add_blank_page(width=612, height=792)
    stream = io.BytesIO()
    writer.write(stream)
    return stream.getvalue()


# ---------------------------------------------------------------------------
# M4-01: Default-closed — anonymous requests denied
# ---------------------------------------------------------------------------

def test_anonymous_upload_denied():
    """POST /documents/upload without any auth header → 401."""
    pdf = ("test.pdf", io.BytesIO(_create_minimal_pdf()), "application/pdf")
    resp = client.post("/api/v1/documents/upload", files={"file": pdf})
    assert resp.status_code == 401, f"Expected 401, got {resp.status_code}"


def test_forged_admin_header_without_token_denied():
    """X-User-ID: admin without any Bearer admin token → 403.

    A caller-controlled header claiming the administrator identity is not a
    credential: the request must never be treated as an authenticated admin."""
    pdf = ("test.pdf", io.BytesIO(_create_minimal_pdf()), "application/pdf")
    resp = client.post(
        "/api/v1/documents/upload",
        files={"file": pdf},
        headers={"X-User-ID": "admin"},
    )
    assert resp.status_code == 403, (
        f"Expected 403 for forged admin header without admin token, got {resp.status_code}"
    )


def test_user_named_admin_is_not_admin():
    """M4-01: a Bearer token of the form 'user:admin' authenticates as a regular
    user named 'admin' and must NOT receive administrative privileges."""
    resp = client.get(
        "/api/v1/executions",
        headers={"Authorization": "Bearer user:admin"},
    )
    # Non-admin principals see only their own (empty) list — the request itself
    # must succeed, but the principal must not bypass owner scoping.
    assert resp.status_code == 200
    # Owner-scoped listing: a non-admin 'admin' user sees only their own runs
    assert all(r.get("owner_id", "admin") == "admin" for r in resp.json())


# ---------------------------------------------------------------------------
# M4-01: Valid principal succeeds
# ---------------------------------------------------------------------------

def test_valid_principal_succeeds():
    """POST with X-User-ID: valid-user → 201."""
    pdf = ("resume.pdf", io.BytesIO(_create_minimal_pdf()), "application/pdf")
    resp = client.post(
        "/api/v1/documents/upload",
        files={"file": pdf},
        headers={"Authorization": "Bearer user:valid-user"},
    )
    assert resp.status_code == 201, f"Expected 201 for valid principal, got {resp.status_code}: {resp.text}"
    data = resp.json()
    assert "document_id" in data
    assert data["status"] == "ready"


# ---------------------------------------------------------------------------
# M4-15: file_path MUST NOT appear in upload response
# ---------------------------------------------------------------------------

def test_upload_response_excludes_file_path():
    """Upload response must not include absolute file_path (M4-15 security)."""
    pdf = ("sec_test.pdf", io.BytesIO(_create_minimal_pdf()), "application/pdf")
    resp = client.post(
        "/api/v1/documents/upload",
        files={"file": pdf},
        headers={"Authorization": "Bearer user:user-sec"},
    )
    assert resp.status_code == 201
    assert "file_path" not in resp.json(), "file_path must not be exposed in upload response (M4-15)"


# ---------------------------------------------------------------------------
# M4-02: Cross-owner document retrieval denied
# ---------------------------------------------------------------------------

def test_cross_owner_document_retrieval_denied():
    """User A uploads; User B GET → 403."""
    pdf = ("private.pdf", io.BytesIO(_create_minimal_pdf()), "application/pdf")
    upload = client.post(
        "/api/v1/documents/upload",
        files={"file": pdf},
        headers={"Authorization": "Bearer user:owner-alice"},
    )
    assert upload.status_code == 201
    doc_id = upload.json()["document_id"]

    # User B tries to access
    get_resp = client.get(
        f"/api/v1/documents/{doc_id}",
        headers={"Authorization": "Bearer user:attacker-bob"},
    )
    assert get_resp.status_code == 403, (
        f"Expected 403 for cross-owner retrieval, got {get_resp.status_code}"
    )


def test_own_document_retrieval_succeeds():
    """Document owner can retrieve their own document."""
    pdf = ("mine.pdf", io.BytesIO(_create_minimal_pdf()), "application/pdf")
    upload = client.post(
        "/api/v1/documents/upload",
        files={"file": pdf},
        headers={"Authorization": "Bearer user:owner-carol"},
    )
    assert upload.status_code == 201
    doc_id = upload.json()["document_id"]

    get_resp = client.get(
        f"/api/v1/documents/{doc_id}",
        headers={"Authorization": "Bearer user:owner-carol"},
    )
    assert get_resp.status_code == 200
    assert get_resp.json()["exists"] is True


# ---------------------------------------------------------------------------
# M4-01 / M4-02: Execution authentication & ownership enforcement
# ---------------------------------------------------------------------------

def test_anonymous_execution_run_denied():
    """POST /executions/run without authentication header → 401 Unauthorized."""
    payload = {
        "workflow": {
            "id": "wf_anon",
            "nodes": [
                {"id": "n1", "type": "Input", "config": {}},
                {"id": "n2", "type": "Output", "config": {}},
            ],
            "edges": [{"id": "e1", "source": "n1", "target": "n2"}],
        },
        "inputs": {},
    }
    resp = client.post("/api/v1/executions/run", json=payload)
    assert resp.status_code == 401, f"Expected 401, got {resp.status_code}"


def test_cross_owner_execution_read_denied():
    """User A runs an execution; User B is denied read access (403)."""
    payload = {
        "workflow": {
            "id": "wf_owner_test",
            "nodes": [
                {"id": "n1", "type": "Input", "config": {}},
                {"id": "n2", "type": "Output", "config": {}},
            ],
            "edges": [{"id": "e1", "source": "n1", "target": "n2"}],
        },
        "inputs": {"n1": "secret data"},
    }
    run_resp = client.post(
        "/api/v1/executions/run",
        json=payload,
        headers={"Authorization": "Bearer user:alice"},
    )
    assert run_resp.status_code == 200
    exec_id = run_resp.json()["execution_id"]

    # Bob attempts to read Alice's execution
    read_resp = client.get(
        f"/api/v1/executions/{exec_id}",
        headers={"Authorization": "Bearer user:bob"},
    )
    assert read_resp.status_code == 403, f"Expected 403 for cross-owner read, got {read_resp.status_code}"

    # Bob attempts to read Alice's execution logs
    logs_resp = client.get(
        f"/api/v1/executions/{exec_id}/logs",
        headers={"Authorization": "Bearer user:bob"},
    )
    assert logs_resp.status_code == 403, f"Expected 403 for cross-owner logs, got {logs_resp.status_code}"

    # Alice herself succeeds
    alice_resp = client.get(
        f"/api/v1/executions/{exec_id}",
        headers={"Authorization": "Bearer user:alice"},
    )
    assert alice_resp.status_code == 200


def test_missing_snapshot_fails_safely_no_mutable_fallback():
    """M4-04: Approval on an execution lacking an immutable snapshot fails with 409 (no mutable fallback)."""
    from app.database.session import SessionLocal
    from app.models.workflow import WorkflowExecutionModel
    from datetime import datetime, timezone
    import uuid

    db = SessionLocal()
    fake_id = f"test-nosnap-{uuid.uuid4().hex[:8]}"
    try:
        rec = WorkflowExecutionModel(
            id=fake_id,
            workflow_id="wf_mutable_test",
            workflow_revision_id="rev-1",
            owner_id="alice",
            status="WAITING_FOR_APPROVAL",
            input_payload={},
            logs=[],
            metrics={},
            workflow_snapshot=None,  # No snapshot!
            started_at=datetime.now(timezone.utc),
        )
        db.add(rec)
        db.commit()

        # Alice attempts to approve an execution with no snapshot
        approve_resp = client.post(
            f"/api/v1/executions/{fake_id}/approve",
            json={"comment": "approve test"},
            headers={"Authorization": "Bearer user:alice"},
        )
        # M4-04: Must fail safely with 409 Conflict, NOT falling back to mutable active workflow!
        assert approve_resp.status_code == 409
        assert "snapshot" in approve_resp.json()["detail"].lower()
    finally:
        db.query(WorkflowExecutionModel).filter(WorkflowExecutionModel.id == fake_id).delete()
        db.commit()
        db.close()


def test_cross_owner_saved_workflow_execute_denied():
    """M4-02: User A creates a workflow; User B cannot execute it (403)."""
    wf_payload = {
        "name": "Alice Private Workflow",
        "nodes": [
            {"id": "n1", "type": "Input", "config": {}},
            {"id": "n2", "type": "Output", "config": {}},
        ],
        "edges": [{"id": "e1", "source": "n1", "target": "n2"}],
    }
    create_resp = client.post(
        "/api/v1/workflows",
        json=wf_payload,
        headers={"Authorization": "Bearer user:owner-alice"},
    )
    assert create_resp.status_code == 201, create_resp.text
    wf_id = create_resp.json()["id"]

    # Alice can execute her own workflow
    own_resp = client.post(
        f"/api/v1/workflows/{wf_id}/execute",
        json={"inputs": {"n1": "alice data"}},
        headers={"Authorization": "Bearer user:owner-alice"},
    )
    assert own_resp.status_code == 200, own_resp.text

    # Bob is denied
    bob_resp = client.post(
        f"/api/v1/workflows/{wf_id}/execute",
        json={"inputs": {"n1": "bob attempt"}},
        headers={"Authorization": "Bearer user:attacker-bob"},
    )
    assert bob_resp.status_code == 403, (
        f"Expected 403 for cross-owner workflow execution, got {bob_resp.status_code}"
    )


def test_unowned_legacy_workflow_denied():
    """M4-02: workflows without any owner assignment are denied (fail-closed)
    pending the M1 ownership migration policy."""
    from app.database.session import SessionLocal
    from app.models.workflow import WorkflowModel

    db = SessionLocal()
    import uuid as _uuid
    wf_id = f"unowned-{_uuid.uuid4().hex[:8]}"
    try:
        db.add(WorkflowModel(
            id=wf_id,
            name="Legacy Unowned",
            nodes=[{"id": "n1", "type": "Input", "config": {}}],
            edges=[],
            configuration={},  # no owner_id anywhere
        ))
        db.commit()

        resp = client.post(
            f"/api/v1/workflows/{wf_id}/execute",
            json={"inputs": {}},
            headers={"Authorization": "Bearer user:someuser"},
        )
        assert resp.status_code == 403, (
            f"Expected 403 for unowned workflow, got {resp.status_code}"
        )
    finally:
        db.query(WorkflowModel).filter(WorkflowModel.id == wf_id).delete()
        db.commit()
        db.close()


def test_lifecycle_legal_and_illegal_transitions():
    """M4-05: Lifecycle state machine enforces legal transitions and rejects illegal ones."""
    from app.services.execution_service import is_legal_transition
    from app.schemas.execution import ExecutionStatus

    # Legal transitions
    assert is_legal_transition(ExecutionStatus.PENDING.value, ExecutionStatus.RUNNING.value) is True
    assert is_legal_transition(ExecutionStatus.RUNNING.value, ExecutionStatus.SUCCESS.value) is True
    assert is_legal_transition(ExecutionStatus.RUNNING.value, ExecutionStatus.FAILED.value) is True
    assert is_legal_transition(ExecutionStatus.RUNNING.value, ExecutionStatus.WAITING_FOR_APPROVAL.value) is True
    assert is_legal_transition(ExecutionStatus.WAITING_FOR_APPROVAL.value, ExecutionStatus.REJECTED.value) is True

    # Illegal transitions (terminal states cannot transition)
    assert is_legal_transition(ExecutionStatus.SUCCESS.value, ExecutionStatus.RUNNING.value) is False
    assert is_legal_transition(ExecutionStatus.FAILED.value, ExecutionStatus.RUNNING.value) is False
    assert is_legal_transition(ExecutionStatus.REJECTED.value, ExecutionStatus.SUCCESS.value) is False
    assert is_legal_transition(ExecutionStatus.CANCELLED.value, ExecutionStatus.RUNNING.value) is False


# ---------------------------------------------------------------------------
# M4-15: Retention policy — cleanup does not remove valid documents
# ---------------------------------------------------------------------------

def test_upload_cleanup_does_not_remove_valid_docs():
    """M4-15: _cleanup_orphaned_uploads must not delete a successfully-uploaded document
    whose metadata entry is intact, regardless of the age threshold."""
    from app.api.v1.endpoints.documents import _cleanup_orphaned_uploads, _get_upload_dir, _load_metadata

    # Upload a valid document
    pdf = ("cleanup_test.pdf", io.BytesIO(_create_minimal_pdf()), "application/pdf")
    resp = client.post(
        "/api/v1/documents/upload",
        files={"file": pdf},
        headers={"Authorization": "Bearer user:cleanup-test-user"},
    )
    assert resp.status_code == 201
    doc_id = resp.json()["document_id"]
    stored_filename = resp.json()["stored_filename"]

    # Run cleanup with a 0-hour threshold (removes anything old enough) — the newly
    # uploaded file should be spared because it appears in the metadata store.
    removed = _cleanup_orphaned_uploads(max_age_hours=0)

    # Verify the uploaded file still exists on disk
    upload_dir = _get_upload_dir()
    assert (upload_dir / stored_filename).exists(), (
        f"M4-15: cleanup removed a valid, metadata-registered document '{stored_filename}' — "
        "cleanup must only remove orphaned (metadata-absent) files."
    )

    # Verify the document is still accessible via the API
    get_resp = client.get(
        f"/api/v1/documents/{doc_id}",
        headers={"Authorization": "Bearer user:cleanup-test-user"},
    )
    assert get_resp.status_code == 200
    assert get_resp.json()["exists"] is True

"""M4-01 / M4-02 — P0 Authentication security remediation tests.

Covers:
  - Arbitrary Bearer rejection (the P0 vulnerability fix)
  - user: prefix enforcement
  - Forged administrator rejection
  - X-User-ID rejection as identity
  - Anonymous request rejection
  - Invalid / malformed token rejection
  - Valid principal acceptance
  - Cross-owner execution denial
  - Cross-owner log access denial
  - Cross-owner approval denial
  - Cross-owner upload access denial
  - Cross-owner candidate execution denial
  - Dependency-override pattern for test-only principal injection

All tests with cross-owner semantics use ``Bearer user:<id>`` only.
Tests that require a fixed principal without HTTP overhead use
``app.dependency_overrides[get_current_principal]`` with ``make_test_principal``.
"""
import io
import uuid
import pytest
import pypdf

from fastapi.testclient import TestClient

from app.main import app
from app.core.security import get_current_principal, make_test_principal

client = TestClient(app)


def _make_pdf() -> bytes:
    writer = pypdf.PdfWriter()
    writer.add_blank_page(width=612, height=792)
    stream = io.BytesIO()
    writer.write(stream)
    return stream.getvalue()


# ===========================================================================
# P0 FIX VERIFICATION — arbitrary Bearer strings are now rejected
# ===========================================================================

def test_arbitrary_bearer_token_rejected():
    """P0: a raw Bearer string that is not 'user:<id>' or an admin-token MUST
    return 401, not create a valid principal."""
    arbitrary_tokens = [
        "alice",                      # bare name — was silently promoted before fix
        "some-service-account",       # service account string
        "1234567890abcdef" * 4,       # 64-char hex — the old token[:64] path
        "eyJhbGciOiJIUzI1NiJ9.xxx",  # JWT-like but unverified
        "Bearer alice",               # nested Bearer (double-wrapped)
    ]
    for token in arbitrary_tokens:
        resp = client.post(
            "/api/v1/executions/run",
            json={"workflow": {"id": "w", "nodes": [], "edges": []}, "inputs": {}},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 401, (
            f"P0: arbitrary Bearer '{token[:30]}...' must return 401, got {resp.status_code}. "
            "The old fallback 'token[:64]' was a security vulnerability."
        )


def test_bearer_user_prefix_accepted():
    """Bearer 'user:<id>' is the only accepted non-admin format."""
    resp = client.get(
        "/api/v1/executions",
        headers={"Authorization": "Bearer user:valid-id"},
    )
    assert resp.status_code == 200, (
        f"'Bearer user:valid-id' must be accepted, got {resp.status_code}"
    )


def test_bearer_empty_user_id_rejected():
    """'Bearer user:' with empty id must be rejected."""
    resp = client.get(
        "/api/v1/executions",
        headers={"Authorization": "Bearer user:"},
    )
    assert resp.status_code == 401


def test_bearer_user_id_too_long_rejected():
    """'Bearer user:' with id > 100 chars must be rejected."""
    long_id = "x" * 101
    resp = client.get(
        "/api/v1/executions",
        headers={"Authorization": f"Bearer user:{long_id}"},
    )
    assert resp.status_code == 401


def test_empty_bearer_token_rejected():
    """'Bearer ' with trailing space and no token is rejected."""
    resp = client.get(
        "/api/v1/executions",
        headers={"Authorization": "Bearer "},
    )
    assert resp.status_code == 401


# ===========================================================================
# M4-01 — Default-closed: anonymous / missing credentials rejected
# ===========================================================================

def test_no_credentials_rejected():
    """No Authorization header and no X-User-ID → 401."""
    resp = client.post(
        "/api/v1/executions/run",
        json={"workflow": {"id": "w", "nodes": [], "edges": []}, "inputs": {}},
    )
    assert resp.status_code == 401


def test_x_user_id_alone_rejected():
    """X-User-ID header without a Bearer token → 401 (not an accepted credential)."""
    resp = client.post(
        "/api/v1/executions/run",
        json={"workflow": {"id": "w", "nodes": [], "edges": []}, "inputs": {}},
        headers={"X-User-ID": "alice"},
    )
    assert resp.status_code == 401, (
        f"X-User-ID alone must not grant access, got {resp.status_code}"
    )


def test_x_principal_id_alone_rejected():
    """X-Principal-ID header without a Bearer token → 401."""
    resp = client.get(
        "/api/v1/executions",
        headers={"X-Principal-ID": "alice"},
    )
    assert resp.status_code == 401


# ===========================================================================
# M4-01 — Forged administrator rejection
# ===========================================================================

def test_forged_admin_via_x_user_id_rejected():
    """X-User-ID: admin without an admin-token → 403 (detected as forged)."""
    resp = client.post(
        "/api/v1/documents/upload",
        files={"file": ("f.pdf", io.BytesIO(_make_pdf()), "application/pdf")},
        headers={"X-User-ID": "admin"},
    )
    assert resp.status_code == 403, (
        f"Forged X-User-ID: admin must be 403, got {resp.status_code}"
    )


def test_forged_host_admin_via_x_user_id_rejected():
    """X-User-ID: host-admin without admin-token → 403."""
    resp = client.get(
        "/api/v1/executions",
        headers={"X-User-ID": "host-admin"},
    )
    assert resp.status_code == 403


def test_forged_system_via_x_user_id_rejected():
    """X-User-ID: system without admin-token → 403."""
    resp = client.get(
        "/api/v1/executions",
        headers={"X-User-ID": "system"},
    )
    assert resp.status_code == 403


def test_bearer_user_admin_is_not_admin_role():
    """'Bearer user:admin' gives a regular user named 'admin' — NOT admin role.
    Admin role requires the actual admin-token."""
    # A non-admin 'admin' user should see only their own (empty) execution list
    # and must NOT be able to access another user's executions.
    resp = client.get(
        "/api/v1/executions",
        headers={"Authorization": "Bearer user:admin"},
    )
    assert resp.status_code == 200
    for item in resp.json():
        assert item.get("owner_id") == "admin", (
            "user:admin must be scoped to owner_id='admin' only"
        )


# ===========================================================================
# Valid principal acceptance
# ===========================================================================

def test_valid_bearer_user_executions_list():
    """'Bearer user:test-auth-user' → 200 on /executions."""
    resp = client.get(
        "/api/v1/executions",
        headers={"Authorization": "Bearer user:test-auth-user"},
    )
    assert resp.status_code == 200


def test_valid_bearer_user_upload():
    """'Bearer user:test-upload-user' → 201 on /documents/upload."""
    resp = client.post(
        "/api/v1/documents/upload",
        files={"file": ("auth_test.pdf", io.BytesIO(_make_pdf()), "application/pdf")},
        headers={"Authorization": "Bearer user:test-upload-user"},
    )
    assert resp.status_code == 201


# ===========================================================================
# M4-02 — Cross-owner denial across all protected operations
# ===========================================================================

def _run_workflow_as(owner: str, revision_id: str = None) -> str:
    """Run a minimal ad-hoc workflow and return the execution_id."""
    wf = {
        "id": f"wf-crossowner-{uuid.uuid4().hex[:8]}",
        "nodes": [
            {"id": "n1", "type": "Input", "config": {"required": False, "defaultValue": "data"}},
            {"id": "n2", "type": "Output", "config": {}},
        ],
        "edges": [{"id": "e1", "source": "n1", "target": "n2"}],
    }
    if revision_id:
        wf["revision_id"] = revision_id
    resp = client.post(
        "/api/v1/executions/run",
        json={"workflow": wf, "inputs": {}},
        headers={"Authorization": f"Bearer user:{owner}"},
    )
    assert resp.status_code == 200, f"Failed to create execution as {owner}: {resp.text}"
    return resp.json()["execution_id"]


def test_cross_owner_execution_read_denied():
    """M4-02: User B cannot read User A's execution (403)."""
    exec_id = _run_workflow_as("alice-co")
    resp = client.get(
        f"/api/v1/executions/{exec_id}",
        headers={"Authorization": "Bearer user:bob-co"},
    )
    assert resp.status_code == 403, (
        f"Cross-owner GET /executions/{{id}} must be 403, got {resp.status_code}"
    )
    # Owner herself succeeds
    assert client.get(
        f"/api/v1/executions/{exec_id}",
        headers={"Authorization": "Bearer user:alice-co"},
    ).status_code == 200


def test_cross_owner_execution_logs_denied():
    """M4-02: User B cannot read User A's execution logs (403)."""
    exec_id = _run_workflow_as("alice-logs")
    resp = client.get(
        f"/api/v1/executions/{exec_id}/logs",
        headers={"Authorization": "Bearer user:bob-logs"},
    )
    assert resp.status_code == 403


def test_cross_owner_execution_cancel_denied():
    """M4-02: User B cannot cancel User A's execution."""
    exec_id = _run_workflow_as("alice-cancel")
    resp = client.post(
        f"/api/v1/executions/{exec_id}/cancel",
        headers={"Authorization": "Bearer user:bob-cancel"},
    )
    assert resp.status_code == 403


def test_cross_owner_failure_evidence_denied():
    """M4-02 / M4-27: User B cannot read User A's failure evidence."""
    # Create a minimal FAILED execution by deliberately causing a division error
    wf = {
        "id": "wf-xowner-fail",
        "revision_id": "rev-xowner-fail-001",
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
    run_resp = client.post(
        "/api/v1/executions/run",
        json={"workflow": wf, "inputs": {"n1": {"expression": "1/0"}}},
        headers={"Authorization": "Bearer user:alice-evidence"},
    )
    assert run_resp.status_code == 200
    exec_id = run_resp.json()["execution_id"]

    resp = client.get(
        f"/api/v1/executions/{exec_id}/failure-evidence",
        headers={"Authorization": "Bearer user:bob-evidence"},
    )
    assert resp.status_code == 403, (
        f"Cross-owner failure evidence must be 403, got {resp.status_code}"
    )


def test_cross_owner_document_upload_read_denied():
    """M4-02: User B cannot read a document uploaded by User A."""
    upload = client.post(
        "/api/v1/documents/upload",
        files={"file": ("private.pdf", io.BytesIO(_make_pdf()), "application/pdf")},
        headers={"Authorization": "Bearer user:alice-doc"},
    )
    assert upload.status_code == 201
    doc_id = upload.json()["document_id"]

    resp = client.get(
        f"/api/v1/documents/{doc_id}",
        headers={"Authorization": "Bearer user:bob-doc"},
    )
    assert resp.status_code == 403


def test_cross_owner_candidate_execution_denied():
    """M4-02 / M4-20: candidate execution is owned; User B cannot see
    User A's candidate run in the standard execution list."""
    cand_resp = client.post(
        "/api/v1/executions/candidate/run",
        json={
            "workflow": {
                "id": "wf-cand-co",
                "revision_id": "rev-cand-co-001",
                "nodes": [
                    {"id": "n1", "type": "Input", "config": {"required": False, "defaultValue": "x"}},
                    {"id": "n2", "type": "Output", "config": {}},
                ],
                "edges": [{"id": "e1", "source": "n1", "target": "n2"}],
            },
            "inputs": {},
        },
        headers={"Authorization": "Bearer user:alice-cand"},
    )
    assert cand_resp.status_code == 200
    cand_exec_id = cand_resp.json()["execution_id"]

    # Regular list for Bob must NOT include Alice's candidate run
    bob_list = client.get(
        "/api/v1/executions",
        headers={"Authorization": "Bearer user:bob-cand"},
    )
    assert bob_list.status_code == 200
    ids = [r["execution_id"] for r in bob_list.json()]
    assert cand_exec_id not in ids, (
        "M4-02: Alice's candidate execution must not appear in Bob's execution list."
    )


# ===========================================================================
# Dependency-override pattern — explicit test-only principal injection
# ===========================================================================

def test_dependency_override_injects_known_principal():
    """The ``make_test_principal`` helper via ``app.dependency_overrides``
    is the correct pattern for test-only identity injection.  It never
    produces a production bypass because it only takes effect when the override
    is explicitly registered for the duration of a single test."""
    app.dependency_overrides[get_current_principal] = lambda: make_test_principal("override-alice")
    try:
        resp = client.get("/api/v1/executions")
        assert resp.status_code == 200
        # Every returned record must belong to override-alice
        for item in resp.json():
            assert item.get("owner_id") == "override-alice"
    finally:
        app.dependency_overrides.clear()


def test_dependency_override_admin_injection():
    """Admin override returns admin-role principal with no headers at all."""
    app.dependency_overrides[get_current_principal] = lambda: make_test_principal("admin-override", is_admin=True)
    try:
        resp = client.get("/api/v1/executions")
        assert resp.status_code == 200
    finally:
        app.dependency_overrides.clear()


def test_make_test_principal_does_not_affect_next_request():
    """Clearing dependency_overrides restores the real auth check: a
    subsequent request without credentials is rejected."""
    app.dependency_overrides[get_current_principal] = lambda: make_test_principal("temp-user")
    app.dependency_overrides.clear()

    resp = client.get("/api/v1/executions")
    assert resp.status_code == 401, (
        "After clearing overrides, the real auth gate must be active (401 for no creds)."
    )


# ===========================================================================
# Approval cross-owner denial
# ===========================================================================

def test_cross_owner_approval_denied():
    """M4-02: User B cannot approve User A's paused execution."""
    from fastapi.testclient import TestClient

    # Create a workflow that pauses for approval
    wf_with_approval = {
        "workflow": {
            "id": f"wf-coapprove-{uuid.uuid4().hex[:8]}",
            "nodes": [
                {"id": "n1", "type": "Input", "config": {"required": False, "defaultValue": "data"}},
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
    run_resp = client.post(
        "/api/v1/executions/run",
        json=wf_with_approval,
        headers={"Authorization": "Bearer user:alice-approve"},
    )
    assert run_resp.status_code == 200
    assert run_resp.json()["status"] == "WAITING_FOR_APPROVAL"
    exec_id = run_resp.json()["execution_id"]

    # Bob tries to approve Alice's execution
    bob_resp = client.post(
        f"/api/v1/executions/{exec_id}/approve",
        json={"comment": "Bob trying to approve"},
        headers={"Authorization": "Bearer user:bob-approve"},
    )
    assert bob_resp.status_code == 403, (
        f"Cross-owner approval must be 403, got {bob_resp.status_code}"
    )

    # Alice can approve her own execution
    alice_resp = client.post(
        f"/api/v1/executions/{exec_id}/approve",
        json={"comment": "Alice approves"},
        headers={"Authorization": "Bearer user:alice-approve"},
    )
    assert alice_resp.status_code == 200

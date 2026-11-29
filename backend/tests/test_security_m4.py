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
    """X-User-ID: admin without Bearer admin token → 403.
    The principal carries the 'admin' username but no verified admin role,
    which the endpoint must reject for privileged operations."""
    pdf = ("test.pdf", io.BytesIO(_create_minimal_pdf()), "application/pdf")
    resp = client.post(
        "/api/v1/documents/upload",
        files={"file": pdf},
        headers={"X-User-ID": "admin"},
    )
    # Must be either 401 (not authenticated as admin) or 403 (authenticated but not authorized).
    assert resp.status_code in (401, 403), (
        f"Expected 401 or 403 for forged admin header, got {resp.status_code}"
    )


# ---------------------------------------------------------------------------
# M4-01: Valid principal succeeds
# ---------------------------------------------------------------------------

def test_valid_principal_succeeds():
    """POST with X-User-ID: valid-user → 201."""
    pdf = ("resume.pdf", io.BytesIO(_create_minimal_pdf()), "application/pdf")
    resp = client.post(
        "/api/v1/documents/upload",
        files={"file": pdf},
        headers={"X-User-ID": "valid-user"},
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
        headers={"X-User-ID": "user-sec"},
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
        headers={"X-User-ID": "owner-alice"},
    )
    assert upload.status_code == 201
    doc_id = upload.json()["document_id"]

    # User B tries to access
    get_resp = client.get(
        f"/api/v1/documents/{doc_id}",
        headers={"X-User-ID": "attacker-bob"},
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
        headers={"X-User-ID": "owner-carol"},
    )
    assert upload.status_code == 201
    doc_id = upload.json()["document_id"]

    get_resp = client.get(
        f"/api/v1/documents/{doc_id}",
        headers={"X-User-ID": "owner-carol"},
    )
    assert get_resp.status_code == 200
    assert get_resp.json()["exists"] is True

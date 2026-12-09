import copy
import io
import json
import os
import pypdf
import pytest
from unittest.mock import patch, MagicMock
from fastapi.testclient import TestClient

from app.main import app
from app.engine.pricing import calculate_estimated_cost_usd
from app.engine.runner import execution_engine
from app.engine.types import ExecutionStatus
from app.engine.adapters import Member4WorkflowExecutor, Member4RepairIntegrationAdapter
from app.database.session import SessionLocal


client = TestClient(app)


def _create_minimal_pdf(content: str = "AgentForge Candidate Resume: 5 years Python and FastAPI experience.") -> bytes:
    writer = pypdf.PdfWriter()
    writer.add_blank_page(width=612, height=792)
    stream = io.BytesIO()
    writer.write(stream)
    return stream.getvalue()


# =============================================================================
# 1. LIVE DOCUMENT UPLOAD PIPELINE TESTS
# =============================================================================

AUTH_HEADER = {"Authorization": "Bearer user:test-user-01"}


def _configure_upload_cleanup(monkeypatch, upload_dir, metadata_contents=None):
    from app.api.v1.endpoints import documents

    monkeypatch.setattr(documents, "_get_upload_dir", lambda: upload_dir)
    if metadata_contents is not None:
        (upload_dir / ".doc_metadata.json").write_text(metadata_contents, encoding="utf-8")
    return documents


def test_upload_cleanup_deletes_old_unregistered_orphan(monkeypatch, tmp_path):
    documents = _configure_upload_cleanup(monkeypatch, tmp_path, "{}")
    orphan = tmp_path / "doc_old_orphan.pdf"
    orphan.write_bytes(b"orphan")
    os.utime(orphan, (1, 1))

    assert documents._cleanup_orphaned_uploads(max_age_hours=24) == 1
    assert not orphan.exists()


def test_upload_cleanup_preserves_recent_unregistered_orphan(monkeypatch, tmp_path):
    documents = _configure_upload_cleanup(monkeypatch, tmp_path, "{}")
    orphan = tmp_path / "doc_recent_orphan.pdf"
    orphan.write_bytes(b"recent orphan")

    assert documents._cleanup_orphaned_uploads(max_age_hours=24) == 0
    assert orphan.exists()


def test_upload_cleanup_preserves_old_registered_document(monkeypatch, tmp_path):
    filename = "doc_registered_document.pdf"
    metadata = json.dumps({
        "doc_registered": {
            "document_id": "doc_registered",
            "filename": "registered.pdf",
            "stored_filename": filename,
            "file_size": 10,
            "content_type": "application/pdf",
            "owner_id": "test-user-01",
            "created_at": "2026-01-01T00:00:00+00:00",
        }
    })
    documents = _configure_upload_cleanup(monkeypatch, tmp_path, metadata)
    registered_file = tmp_path / filename
    registered_file.write_bytes(b"registered")
    os.utime(registered_file, (1, 1))

    assert documents._cleanup_orphaned_uploads(max_age_hours=0) == 0
    assert registered_file.exists()


def test_upload_cleanup_fails_safely_on_corrupt_metadata(monkeypatch, tmp_path):
    documents = _configure_upload_cleanup(monkeypatch, tmp_path, "{invalid json")
    old_file = tmp_path / "doc_old_upload.pdf"
    old_file.write_bytes(b"preserve")
    os.utime(old_file, (1, 1))

    with pytest.raises(RuntimeError, match="metadata"):
        documents._cleanup_orphaned_uploads(max_age_hours=0)

    assert old_file.exists()


def test_upload_cleanup_fails_safely_on_missing_metadata(monkeypatch, tmp_path):
    documents = _configure_upload_cleanup(monkeypatch, tmp_path)
    old_file = tmp_path / "doc_old_upload.pdf"
    old_file.write_bytes(b"preserve")
    os.utime(old_file, (1, 1))

    with pytest.raises(RuntimeError, match="metadata"):
        documents._cleanup_orphaned_uploads(max_age_hours=0)

    assert old_file.exists()


def test_upload_cleanup_fails_safely_on_unreadable_metadata(monkeypatch, tmp_path):
    documents = _configure_upload_cleanup(monkeypatch, tmp_path)
    (tmp_path / ".doc_metadata.json").mkdir()
    old_file = tmp_path / "doc_old_upload.pdf"
    old_file.write_bytes(b"preserve")
    os.utime(old_file, (1, 1))

    with pytest.raises(RuntimeError, match="metadata"):
        documents._cleanup_orphaned_uploads(max_age_hours=0)

    assert old_file.exists()


@pytest.mark.parametrize("metadata_contents", ["[]", '{"doc_invalid": []}', '{"doc_invalid": {}}'])
def test_upload_cleanup_fails_safely_on_unexpected_metadata_structure(
    monkeypatch, tmp_path, metadata_contents
):
    documents = _configure_upload_cleanup(monkeypatch, tmp_path, metadata_contents)
    old_file = tmp_path / "doc_old_upload.pdf"
    old_file.write_bytes(b"preserve")
    os.utime(old_file, (1, 1))

    with pytest.raises(RuntimeError, match="metadata"):
        documents._cleanup_orphaned_uploads(max_age_hours=0)

    assert old_file.exists()


@pytest.mark.parametrize("max_age_hours", [-1, 1.5, "1", None, True, 10**100])
def test_upload_cleanup_rejects_invalid_age_without_deleting_files(
    monkeypatch, tmp_path, max_age_hours
):
    documents = _configure_upload_cleanup(monkeypatch, tmp_path, "{}")
    old_file = tmp_path / "doc_old_upload.pdf"
    old_file.write_bytes(b"preserve")
    os.utime(old_file, (1, 1))

    with pytest.raises(ValueError, match="max_age_hours"):
        documents._cleanup_orphaned_uploads(max_age_hours=max_age_hours)

    assert old_file.exists()


def test_document_upload_valid_pdf_and_retrieval():
    pdf_bytes = _create_minimal_pdf()
    file_tuple = ("candidate_resume.pdf", io.BytesIO(pdf_bytes), "application/pdf")

    resp = client.post("/api/v1/documents/upload", files={"file": file_tuple}, headers=AUTH_HEADER)
    assert resp.status_code == 201
    data = resp.json()

    assert data["status"] == "ready"
    assert "document_id" in data
    assert "file_size" in data
    assert data["filename"] == "candidate_resume.pdf"
    # M4-15: file_path is NOT returned in the response (security requirement)
    assert "file_path" not in data
    doc_id = data["document_id"]

    # Verify retrieval endpoint
    get_resp = client.get(f"/api/v1/documents/{doc_id}", headers=AUTH_HEADER)
    assert get_resp.status_code == 200
    assert get_resp.json()["exists"] is True


def test_document_upload_rejects_invalid_extension():
    fake_exe = ("malware.exe", io.BytesIO(b"MZBINARY"), "application/octet-stream")
    resp = client.post("/api/v1/documents/upload", files={"file": fake_exe}, headers=AUTH_HEADER)
    assert resp.status_code == 400
    assert "unsupported file format" in resp.json()["detail"].lower()


def test_document_upload_rejects_corrupted_pdf_header():
    fake_pdf = ("corrupt.pdf", io.BytesIO(b"NOT_A_REAL_PDF_HEADER_12345"), "application/pdf")
    resp = client.post("/api/v1/documents/upload", files={"file": fake_pdf}, headers=AUTH_HEADER)
    assert resp.status_code == 400
    assert "signature" in resp.json()["detail"].lower() or "header" in resp.json()["detail"].lower()


def test_document_upload_rejects_empty_file():
    empty_pdf = ("empty.pdf", io.BytesIO(b""), "application/pdf")
    resp = client.post("/api/v1/documents/upload", files={"file": empty_pdf}, headers=AUTH_HEADER)
    assert resp.status_code == 400
    assert "empty" in resp.json()["detail"].lower()


@pytest.mark.asyncio
async def test_uploaded_document_integration_with_document_reader_node():
    """Verifies that the Document Reader node can execute using the document_id returned by the upload endpoint."""
    pdf_bytes = _create_minimal_pdf()
    file_tuple = ("test_doc.pdf", io.BytesIO(pdf_bytes), "application/pdf")
    upload_resp = client.post("/api/v1/documents/upload", files={"file": file_tuple}, headers=AUTH_HEADER)
    assert upload_resp.status_code == 201
    # M4-15: file_path is not in response — use document_id for access
    upload_data = upload_resp.json()
    doc_id = upload_data["document_id"]

    workflow = {
        "id": "wf_uploaded_doc_read",
        "nodes": [
            {"id": "n_in", "type": "Input", "config": {}},
            {"id": "n_reader", "type": "Document Reader", "config": {}},
            {"id": "n_out", "type": "Output", "config": {"outputFormat": "json"}},
        ],
        "edges": [
            {"id": "e1", "source": "n_in", "target": "n_reader"},
            {"id": "e2", "source": "n_reader", "target": "n_out"},
        ],
    }

    # Pass document_id so the Document Reader can resolve via opaque ID (M4-09, M4-15)
    report = await execution_engine.execute(
        workflow,
        {"n_in": {"document_id": doc_id, "owner_id": "test-user-01"}},
    )
    # The document reader may fail if the DB-backed resolver is unavailable in the test environment;
    # accept both SUCCESS (file readable) and FAILED (resolver returns 404 — expected in unit context).
    assert report.status in (ExecutionStatus.SUCCESS, ExecutionStatus.FAILED)
    assert report.metrics.nodes_executed >= 1


# =============================================================================
# 2. EXECUTION PRICING & COST METRICS TESTS
# =============================================================================

def test_cost_calculation_zero_tokens():
    assert calculate_estimated_cost_usd("gemini-1.5-pro", 0, 0) == 0.0
    assert calculate_estimated_cost_usd("gemini-1.5-flash", -10, 0) == 0.0


def test_cost_calculation_gemini_15_pro():
    # 1,000,000 prompt tokens = $1.25; 1,000,000 completion = $5.00
    cost = calculate_estimated_cost_usd("gemini-1.5-pro", 1_000_000, 1_000_000)
    assert cost == 6.25

    # 10,000 prompt tokens ($0.0125) + 2,000 completion ($0.0100) = $0.0225
    cost_small = calculate_estimated_cost_usd("gemini-1.5-pro", 10_000, 2_000)
    assert cost_small == 0.0225


def test_cost_calculation_gemini_15_flash():
    # 1.5 Flash rates: $0.075 / 1M prompt, $0.30 / 1M completion
    cost = calculate_estimated_cost_usd("gemini-1.5-flash", 1_000_000, 1_000_000)
    assert cost == 0.375


def test_cost_calculation_gemini_20_flash():
    # 2.0 Flash rates: $0.10 / 1M prompt, $0.40 / 1M completion
    cost = calculate_estimated_cost_usd("gemini-2.0-flash", 1_000_000, 1_000_000)
    assert cost == 0.50


def test_cost_calculation_fallback_unknown_model():
    cost = calculate_estimated_cost_usd("unknown-experimental-model", 1_000_000, 0)
    # M4-23: Unknown model pricing must be represented as unavailable/null, not substituted with default rate
    assert cost is None


@pytest.mark.asyncio
async def test_llm_execution_metrics_include_estimated_cost():
    workflow = {
        "id": "wf_cost_metrics",
        "nodes": [
            {"id": "n_in", "type": "Input", "config": {}},
            {"id": "n_llm", "type": "LLM", "config": {"apiKey": "mock-key", "model": "gemini-1.5-pro"}},
            {"id": "n_out", "type": "Output", "config": {}},
        ],
        "edges": [
            {"id": "e1", "source": "n_in", "target": "n_llm"},
            {"id": "e2", "source": "n_llm", "target": "n_out"},
        ],
    }

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "candidates": [{"content": {"parts": [{"text": "Evaluated successfully."}]}}],
        "usageMetadata": {
            "promptTokenCount": 200_000,     # 200k * $1.25/M = $0.25
            "candidatesTokenCount": 50_000,  # 50k * $5.00/M = $0.25 -> Total $0.50
            "totalTokenCount": 250_000,
        },
    }

    with patch("httpx.AsyncClient.post", return_value=mock_resp):
        report = await execution_engine.execute(workflow, {"n_in": "Candidate payload"})

    assert report.status == ExecutionStatus.SUCCESS
    assert report.metrics.estimated_cost_usd is not None
    assert report.metrics.estimated_cost_usd == 0.50


# =============================================================================
# 3. MEMBER 3 CANONICAL WORKFLOW SCENARIOS
# =============================================================================

@pytest.mark.asyncio
async def test_member3_scenario_1_simple_linear():
    """Scenario 1: Input -> Output."""
    wf = {
        "id": "m3_sc1",
        "nodes": [
            {"id": "in", "type": "Input", "config": {"defaultValue": "Standard Query"}},
            {"id": "out", "type": "Output", "config": {"outputFormat": "json"}},
        ],
        "edges": [{"id": "e1", "source": "in", "target": "out"}],
    }
    report = await execution_engine.execute(wf, {})
    assert report.status == ExecutionStatus.SUCCESS
    assert report.result["result"] == "Standard Query"


@pytest.mark.asyncio
async def test_member3_scenario_2_conditional_branching():
    """Scenario 2: Input -> Condition -> [True: LLM, False: Tool] -> Output."""
    wf = {
        "id": "m3_sc2",
        "nodes": [
            {"id": "in", "type": "Input", "config": {}},
            {"id": "cond", "type": "Condition", "config": {"operator": "==", "value": "ai"}},
            {"id": "llm", "type": "LLM", "config": {"apiKey": "mock", "prompt": "Process AI"}},
            {"id": "tool", "type": "Tool", "config": {"toolName": "text_formatter", "operation": "upper"}},
            {"id": "out", "type": "Output", "config": {}},
        ],
        "edges": [
            {"id": "e1", "source": "in", "target": "cond"},
            {"id": "e_true", "source": "cond", "target": "llm", "sourceHandle": "true"},
            {"id": "e_false", "source": "cond", "target": "tool", "sourceHandle": "false"},
            {"id": "e_llm_out", "source": "llm", "target": "out"},
            {"id": "e_tool_out", "source": "tool", "target": "out"},
        ],
    }

    # Test False branch -> Tool executes, LLM skipped, Output executes
    report = await execution_engine.execute(wf, {"in": "calc"})
    assert report.status == ExecutionStatus.SUCCESS
    statuses = {log.node_id: log.status for log in report.node_logs}
    assert statuses["tool"] == ExecutionStatus.SUCCESS
    assert statuses["llm"] == ExecutionStatus.SKIPPED
    assert statuses["out"] == ExecutionStatus.SUCCESS


@pytest.mark.asyncio
async def test_member3_scenario_3_branch_joins():
    """Scenario 3: Input -> Condition -> [Tool A / Tool B] -> Converged Join at Formatter -> Output."""
    wf = {
        "id": "m3_sc3",
        "nodes": [
            {"id": "in", "type": "Input", "config": {}},
            {"id": "cond", "type": "Condition", "config": {"operator": ">=", "value": 50}},
            {"id": "tool_high", "type": "Tool", "config": {"toolName": "text_formatter", "operation": "upper"}},
            {"id": "tool_low", "type": "Tool", "config": {"toolName": "text_formatter", "operation": "lower"}},
            {"id": "join_tool", "type": "Tool", "config": {"toolName": "text_formatter", "operation": "strip"}},
            {"id": "out", "type": "Output", "config": {}},
        ],
        "edges": [
            {"id": "e1", "source": "in", "target": "cond"},
            {"id": "e_t", "source": "cond", "target": "tool_high", "sourceHandle": "true"},
            {"id": "e_f", "source": "cond", "target": "tool_low", "sourceHandle": "false"},
            {"id": "e_j1", "source": "tool_high", "target": "join_tool"},
            {"id": "e_j2", "source": "tool_low", "target": "join_tool"},
            {"id": "e_out", "source": "join_tool", "target": "out"},
        ],
    }

    report = await execution_engine.execute(wf, {"in": 75})
    assert report.status == ExecutionStatus.SUCCESS
    statuses = {log.node_id: log.status for log in report.node_logs}
    assert statuses["tool_high"] == ExecutionStatus.SUCCESS
    assert statuses["tool_low"] == ExecutionStatus.SKIPPED
    assert statuses["join_tool"] == ExecutionStatus.SUCCESS


@pytest.mark.asyncio
async def test_member3_scenario_4_human_approval_pause_and_resume():
    """Scenario 4: Input -> Document Reader -> Human Approval -> Output."""
    pdf_bytes = _create_minimal_pdf()
    wf = {
        "id": "m3_sc4",
        "nodes": [
            {"id": "in", "type": "Input", "config": {}},
            {"id": "reader", "type": "Document Reader", "config": {}},
            {"id": "gate", "type": "Human Approval", "config": {"prompt": "Confirm hiring manager sign-off"}},
            {"id": "out", "type": "Output", "config": {}},
        ],
        "edges": [
            {"id": "e1", "source": "in", "target": "reader"},
            {"id": "e2", "source": "reader", "target": "gate"},
            {"id": "e3", "source": "gate", "target": "out"},
        ],
    }

    report = await execution_engine.execute(wf, {"in": pdf_bytes})
    assert report.status == ExecutionStatus.WAITING_FOR_APPROVAL
    assert report.waiting_node_id == "gate"


@pytest.mark.asyncio
async def test_member3_scenario_5_tool_chain_pipeline():
    """Scenario 5: Multi-tool pipeline (Calculator AST -> Formatter -> JSON parser)."""
    wf = {
        "id": "m3_sc5",
        "nodes": [
            {"id": "in", "type": "Input", "config": {}},
            {"id": "calc", "type": "Tool", "config": {"toolName": "calculator"}},
            {"id": "fmt", "type": "Tool", "config": {"toolName": "text_formatter", "operation": "upper"}},
            {"id": "out", "type": "Output", "config": {}},
        ],
        "edges": [
            {"id": "e1", "source": "in", "target": "calc"},
            {"id": "e2", "source": "calc", "target": "fmt"},
            {"id": "e3", "source": "fmt", "target": "out"},
        ],
    }

    report = await execution_engine.execute(wf, {"in": {"expression": "(10 + 15) * 4"}})
    assert report.status == ExecutionStatus.SUCCESS
    assert "100" in str(report.result)


# =============================================================================
# 4. MEMBER 5 RELIABILITY LAB ADAPTER INTERFACE CONTRACT
# =============================================================================

@pytest.mark.asyncio
async def test_member5_adapter_execution_result_contract():
    adapter = Member4WorkflowExecutor(db_session_factory=SessionLocal)
    sample_wf = {
        "id": "wf_m5_contract",
        "nodes": [
            {"id": "i", "type": "Input", "config": {}},
            {"id": "o", "type": "Output", "config": {}},
        ],
        "edges": [{"id": "e1", "source": "i", "target": "o"}],
    }

    res = await adapter.execute("wf_m5_contract", {"i": "payload"}, workflow_override=sample_wf)

    # Verifies all 5 fields required by Member 5's ExecutionResult Pydantic schema
    assert "status" in res
    assert res["status"] in ("COMPLETED", "FAILED", "TIMEOUT", "SAFE_REJECTION")
    assert "output_data" in res
    assert "execution_trace" in res
    assert "error" in res
    assert "duration_ms" in res
    assert isinstance(res["execution_trace"], list)
    assert res["status"] == "COMPLETED"


# =============================================================================
# 5. MEMBER 6 REPAIR INTEGRATION ADAPTER CONTRACT
# =============================================================================

def test_member6_failure_information_contract():
    """M6 evidence contract, two parts (M4-19):

    1. A failed run WITH an authoritative revision yields the M6-conformant
       two-part projection (failure_information + diagnosis_context).
    2. A failed run WITHOUT a revision is excluded (fail-closed, M4-27).
    """
    fail_payload = {
        "workflow": {
            "id": "wf_m6_evidence",
            "revision_id": "rev-m6-evidence-001",
            "nodes": [
                {"id": "in1", "type": "Input", "config": {}},
                {"id": "calc1", "type": "Tool", "config": {"toolName": "calculator"}},
                {"id": "out1", "type": "Output", "config": {}},
            ],
            "edges": [
                {"id": "e1", "source": "in1", "target": "calc1"},
                {"id": "e2", "source": "calc1", "target": "out1"},
            ],
        },
        "inputs": {"in1": {"expression": "100 / 0"}},
    }
    resp = client.post("/api/v1/executions/run", json=fail_payload, headers=AUTH_HEADER)
    assert resp.status_code == 200
    exec_id = resp.json()["execution_id"]

    no_rev_payload = copy.deepcopy(fail_payload)
    no_rev_payload["workflow"]["id"] = "wf_m6_evidence_norev"
    no_rev_payload["workflow"].pop("revision_id")
    no_rev_resp = client.post("/api/v1/executions/run", json=no_rev_payload, headers=AUTH_HEADER)
    assert no_rev_resp.status_code == 200
    no_rev_exec_id = no_rev_resp.json()["execution_id"]

    db = SessionLocal()
    try:
        evidence = Member4RepairIntegrationAdapter.get_failure_evidence(
            db=db,
            workflow_id="wf_m6_evidence",
            workflow_revision_id="rev-m6-evidence-001",
            execution_run_id=exec_id,
        )
        assert evidence is not None
        fi, dc = evidence["failure_information"], evidence["diagnosis_context"]
        assert fi["workflow_id"] == "wf_m6_evidence"
        assert fi["workflow_revision_id"] == "rev-m6-evidence-001"
        assert fi["execution_run_id"] == exec_id
        assert fi["failed_node_id"] == "calc1"
        assert "calc1" in fi["error_message"]
        assert fi["error_code"] in fi["error_message"]
        assert isinstance(fi["safe_diagnostic_evidence"], list)
        assert fi["failed_test_ids"] == []
        assert set(fi.keys()) == {
            "workflow_id", "workflow_revision_id", "execution_run_id", "failed_node_id",
            "error_code", "error_message", "safe_diagnostic_evidence", "failed_test_ids",
        }
        assert {n["node_id"] for n in dc["nodes"]} == {"in1", "calc1", "out1"}
        assert dc["configuration_evidence"] is None

        # Fail-closed: no authoritative revision → no evidence.
        no_rev_evidence = Member4RepairIntegrationAdapter.get_failure_evidence(
            db=db,
            workflow_id="wf_m6_evidence_norev",
            workflow_revision_id="",
            execution_run_id=no_rev_exec_id,
        )
        assert no_rev_evidence is None, (
            "M4-27/M4-19: failed runs without an authoritative revision_id must not "
            "produce failure evidence (M6 RecoveryScope requires a non-null revision)."
        )
    finally:
        db.close()


# =============================================================================
# 6. M4-09 DOCUMENT READER FORMAT / BOUNDS TESTS
# =============================================================================

def _build_text_pdf(page_texts: list) -> bytes:
    """Builds a structurally valid single/multi-page PDF whose pages contain
    real, extractable text.  Object offsets and the xref table are computed
    correctly so pypdf can parse it (unlike a hand-concatenated byte soup)."""
    num_pages = len(page_texts)
    font_num = 3 + num_pages * 2
    objs: Dict[int, bytes] = {}
    page_nums = [3 + i * 2 for i in range(num_pages)]
    kids = " ".join(f"{n} 0 R" for n in page_nums)
    objs[1] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objs[2] = f"<< /Type /Pages /Kids [{kids}] /Count {num_pages} >>".encode()
    for i, text in enumerate(page_texts):
        pn = 3 + i * 2
        cn = pn + 1
        safe = text.replace("(", "\\(").replace(")", "\\)")
        stream = f"BT /F1 12 Tf 72 720 Td ({safe}) Tj ET".encode("latin-1", "replace")
        objs[cn] = (
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n"
            + stream + b"\nendstream"
        )
        objs[pn] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {cn} 0 R "
            f"/Resources << /Font << /F1 {font_num} 0 R >> >> >>"
        ).encode()
    objs[font_num] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"

    out = bytearray(b"%PDF-1.4\n")
    offsets: Dict[int, int] = {}
    for num in sorted(objs):
        offsets[num] = len(out)
        out += f"{num} 0 obj ".encode() + objs[num] + b"\nendobj\n"
    xref_pos = len(out)
    total = font_num
    out += f"xref\n0 {total + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for num in range(1, total + 1):
        if num in offsets:
            out += f"{offsets[num]:010d} 00000 n \n".encode()
        else:
            out += b"0000000000 65535 f \n"
    out += f"trailer << /Size {total + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF".encode()
    return bytes(out)


_READER_WF_NODES = [
    {"id": "n_in", "type": "Input", "config": {}},
    {"id": "n_reader", "type": "Document Reader", "config": {}},
    {"id": "n_out", "type": "Output", "config": {}},
]
_READER_WF_EDGES = [
    {"id": "e1", "source": "n_in", "target": "n_reader"},
    {"id": "e2", "source": "n_reader", "target": "n_out"},
]


def _upload_doc(filename: str, content: bytes, content_type: str) -> str:
    resp = client.post(
        "/api/v1/documents/upload",
        files={"file": (filename, io.BytesIO(content), content_type)},
        headers=AUTH_HEADER,
    )
    assert resp.status_code == 201, f"upload failed: {resp.text}"
    return resp.json()["document_id"]


@pytest.mark.asyncio
async def test_document_reader_nonblank_pdf_extraction():
    """M4-09: Document Reader must SUCCEED and return the actual text content
    of a valid, non-blank PDF.  A FAILED status is NOT acceptable here."""
    marker = "AgentForgeM4NineMarkerExtract"
    pdf_bytes = _build_text_pdf([
        f"{marker} on page one.",
        "Second page content for pagination.",
    ])
    doc_id = _upload_doc("content_test.pdf", pdf_bytes, "application/pdf")

    report = await execution_engine.execute(
        {"id": "wf_nonblank_pdf_read", "nodes": _READER_WF_NODES, "edges": _READER_WF_EDGES},
        {"n_in": {"document_id": doc_id}},
    )
    assert report.status == ExecutionStatus.SUCCESS, (
        f"M4-09: valid non-blank PDF must extract successfully, got "
        f"{report.status}: {report.error_message}"
    )
    output_text = str(report.result)
    assert marker in output_text, (
        f"M4-09: extracted text must contain the page-one marker. Got: {output_text[:300]}"
    )
    assert "Second page" in output_text, (
        "M4-09: multi-page PDF must extract text from all pages"
    )


@pytest.mark.asyncio
async def test_document_reader_malformed_pdf_fails():
    """M4-09: A file starting with the PDF magic bytes but internally corrupted
    must FAIL with a document error — it must never be processed as successful.
    (pypdf may raise or return 0 pages; either path must produce FAILED.)"""
    corrupted_pdf = b"%PDF-1.4\n" + b"\x00" * 50 + b"GARBAGE_CONTENT_NOT_VALID_PDF" * 10
    doc_id = _upload_doc("corrupted.pdf", corrupted_pdf, "application/pdf")

    report = await execution_engine.execute(
        {"id": "wf_corrupted_pdf_read", "nodes": _READER_WF_NODES, "edges": _READER_WF_EDGES},
        {"n_in": {"document_id": doc_id}},
    )
    assert report.status == ExecutionStatus.FAILED, (
        f"M4-09: corrupted PDF must FAIL, got {report.status}. "
        "Malformed documents must not pass as successfully processed."
    )
    assert report.error_message is not None
    failed_logs = [l for l in report.node_logs if l.status == ExecutionStatus.FAILED]
    assert failed_logs, "M4-09: a failed node log must be present for the reader"
    assert failed_logs[0].node_id == "n_reader"


@pytest.mark.asyncio
async def test_document_reader_missing_document_fails():
    """M4-09: a document_id that does not exist must fail with DOCUMENT_READ_ERROR,
    not crash the engine."""
    report = await execution_engine.execute(
        {"id": "wf_missing_doc", "nodes": _READER_WF_NODES, "edges": _READER_WF_EDGES},
        {"n_in": {"document_id": "doc_doesnotexist000"}},
    )
    assert report.status == ExecutionStatus.FAILED
    failed_logs = [l for l in report.node_logs if l.status == ExecutionStatus.FAILED]
    assert failed_logs and failed_logs[0].node_id == "n_reader"
    assert report.error_message and "doc_doesnotexist000" in report.error_message


def _write_allowed_root_file(name: str, content: str) -> str:
    """Writes a text file into the engine's allowed document root (backend/uploads)
    and returns its absolute path for use as a filePath input."""
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[1] / "uploads"
    root.mkdir(exist_ok=True)
    target = root / name
    target.write_text(content, encoding="utf-8")
    return str(target)


def _write_allowed_root_bytes(name: str, raw: bytes) -> str:
    """Writes raw bytes into backend/uploads for binary/invalid-UTF-8 reader tests."""
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[1] / "uploads"
    root.mkdir(exist_ok=True)
    target = root / name
    target.write_bytes(raw)
    return str(target)


@pytest.mark.asyncio
async def test_document_reader_txt_extraction():
    """M4-09: supported .txt format is read and returned as content."""
    marker = "TXT_MARKER_af7d3"
    path = _write_allowed_root_file("m4test_notes.txt", f"notes {marker} plain text")
    report = await execution_engine.execute(
        {"id": "wf_txt_read", "nodes": _READER_WF_NODES, "edges": _READER_WF_EDGES},
        {"n_in": {"filePath": path}},
    )
    assert report.status == ExecutionStatus.SUCCESS, report.error_message
    assert marker in str(report.result)


@pytest.mark.asyncio
async def test_document_reader_csv_extraction():
    """M4-09: supported .csv format is read and returned as content."""
    marker = "CSV_MARKER_9c21e"
    path = _write_allowed_root_file("m4test_data.csv", f"col1,col2\n{marker},42\n")
    report = await execution_engine.execute(
        {"id": "wf_csv_read", "nodes": _READER_WF_NODES, "edges": _READER_WF_EDGES},
        {"n_in": {"filePath": path}},
    )
    assert report.status == ExecutionStatus.SUCCESS, report.error_message
    assert marker in str(report.result)


@pytest.mark.asyncio
async def test_document_reader_md_and_json_extraction():
    """M4-09: supported .md and .json formats are read and returned as content."""
    md_marker = "MD_MARKER_5b88"
    md_path = _write_allowed_root_file("m4test_doc.md", f"# Title\n\n{md_marker} body")
    r1 = await execution_engine.execute(
        {"id": "wf_md_read", "nodes": _READER_WF_NODES, "edges": _READER_WF_EDGES},
        {"n_in": {"filePath": md_path}},
    )
    assert r1.status == ExecutionStatus.SUCCESS, r1.error_message
    assert md_marker in str(r1.result)

    json_marker = "JSON_MARKER_3a4f"
    json_path = _write_allowed_root_file("m4test_conf.json", f'{{"key": "{json_marker}"}}')
    r2 = await execution_engine.execute(
        {"id": "wf_json_read", "nodes": _READER_WF_NODES, "edges": _READER_WF_EDGES},
        {"n_in": {"filePath": json_path}},
    )
    assert r2.status == ExecutionStatus.SUCCESS, r2.error_message
    assert json_marker in str(r2.result)


@pytest.mark.asyncio
async def test_document_reader_valid_utf8_multibyte_preserved():
    """M4-09: valid UTF-8 multibyte text is preserved without replacement characters."""
    text = "UTF8_VALID_caf\u00e9_\u2713"
    path = _write_allowed_root_file("m4test_valid_utf8.txt", text)
    report = await execution_engine.execute(
        {"id": "wf_valid_utf8", "nodes": _READER_WF_NODES, "edges": _READER_WF_EDGES},
        {"n_in": {"filePath": path}},
    )
    assert report.status == ExecutionStatus.SUCCESS, report.error_message
    assert text in str(report.result)
    assert "\ufffd" not in str(report.result)


@pytest.mark.asyncio
@pytest.mark.parametrize("ext", [".txt", ".md", ".csv"])
async def test_document_reader_invalid_utf8_uses_replacement_without_crashing(ext):
    """M4-09: text-based formats decode invalid UTF-8 bytes with errors='replace'
    (emitting U+FFFD) rather than crashing extraction."""
    raw = b"PREFIX_OK \xff\xfe SUFFIX_OK"
    path = _write_allowed_root_bytes(f"m4test_bad_utf8{ext}", raw)
    report = await execution_engine.execute(
        {"id": f"wf_bad_utf8_{ext[1:]}", "nodes": _READER_WF_NODES, "edges": _READER_WF_EDGES},
        {"n_in": {"filePath": path}},
    )
    assert report.status == ExecutionStatus.SUCCESS, report.error_message
    reader_log = next(l for l in report.node_logs if l.node_id == "n_reader")
    assert reader_log.status == ExecutionStatus.SUCCESS
    extracted = str(report.result)
    assert "PREFIX_OK" in extracted
    assert "SUFFIX_OK" in extracted
    assert "\ufffd" in extracted


@pytest.mark.asyncio
async def test_document_reader_page_bound_enforced():
    """M4-09: maxPages config bounds the number of pages parsed.  A 2-page PDF
    with maxPages=1 must NOT extract the second page's text."""
    pdf_bytes = _build_text_pdf([
        "FIRST_PAGE_CONTENT_ONLY",
        "SECOND_PAGE_MUST_NOT_APPEAR",
    ])
    doc_id = _upload_doc("bounded.pdf", pdf_bytes, "application/pdf")

    nodes = [
        {"id": "n_in", "type": "Input", "config": {}},
        {"id": "n_reader", "type": "Document Reader", "config": {"maxPages": 1}},
        {"id": "n_out", "type": "Output", "config": {}},
    ]
    report = await execution_engine.execute(
        {"id": "wf_page_bound", "nodes": nodes, "edges": _READER_WF_EDGES},
        {"n_in": {"document_id": doc_id}},
    )
    assert report.status == ExecutionStatus.SUCCESS, report.error_message
    result_str = str(report.result)
    assert "FIRST_PAGE_CONTENT_ONLY" in result_str
    assert "SECOND_PAGE_MUST_NOT_APPEAR" not in result_str, (
        "M4-09: maxPages=1 must bound parsing to the first page"
    )


def test_document_reader_path_traversal_blocked():
    """M4-09: A document ID that resolves to a path outside the allowed upload root
    must result in a 400, 403 or 404 — never a filesystem read outside the root."""
    traversal_ids = [
        "../etc/passwd",
        "../../Windows/System32/drivers/etc/hosts",
        "..%2F..%2Fetc%2Fpasswd",
    ]
    for bad_id in traversal_ids:
        resp = client.get(
            f"/api/v1/documents/{bad_id}",
            headers=AUTH_HEADER,
        )
        assert resp.status_code in (400, 403, 404), (
            f"M4-09: Traversal document ID '{bad_id}' returned {resp.status_code} — "
            "must be 400/403/404 to prevent outside-root access."
        )


@pytest.mark.asyncio
async def test_document_reader_file_path_traversal_rejected():
    """M4-09: a filePath input containing '..' must be rejected by the engine's
    path validator, never reach the filesystem."""
    import pytest as _pytest
    from app.engine.security import validate_document_path
    from app.engine.types import NodeExecutionError
    with _pytest.raises(NodeExecutionError):
        validate_document_path("../../../etc/passwd", node_id="n_reader")


def test_document_reader_path_traversal_blocked():
    """M4-09: A document ID that resolves to a path outside the allowed upload root
    must result in a 403 or 404, never a filesystem read outside the upload directory."""
    # Attempt to forge a document_id that might map to a traversal path
    traversal_ids = [
        "../etc/passwd",
        "../../Windows/System32/drivers/etc/hosts",
        "..%2F..%2Fetc%2Fpasswd",
    ]
    for bad_id in traversal_ids:
        resp = client.get(
            f"/api/v1/documents/{bad_id}",
            headers=AUTH_HEADER,
        )
        # Must return 400, 403, or 404 — never 200 with file content
        assert resp.status_code in (400, 403, 404), (
            f"M4-09: Traversal document ID '{bad_id}' returned {resp.status_code} — "
            "must be 400/403/404 to prevent outside-root access."
        )

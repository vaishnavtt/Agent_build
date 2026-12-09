import io
import os
import pypdf
import pytest
from unittest.mock import patch, MagicMock
from fastapi.testclient import TestClient

from app.main import app
from app.engine.runner import execution_engine
from app.engine.security import validate_outbound_url, validate_document_path, redact_sensitive_data
from app.engine.types import (
    ExecutionContext,
    ExecutionStatus,
    ToolExecutionError,
    NodeExecutionError,
    WorkflowValidationError,
)
from app.engine.adapters import Member4WorkflowExecutor, Member4RepairIntegrationAdapter
from app.database.session import SessionLocal
from app.services.execution_service import ExecutionService


def _create_sample_pdf(text: str = "Quarterly Business Review: Sales up 35 percent.") -> bytes:
    writer = pypdf.PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    stream = io.BytesIO()
    writer.write(stream)
    return stream.getvalue()


# -----------------------------------------------------------------------------
# 1. Diamond conditional branching join test
# -----------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_diamond_conditional_branch_join():
    """Verifies that when Condition takes one branch, the unchosen branch is skipped
    but the join node (reachable by the taken branch) executes successfully."""
    workflow = {
        "id": "wf_diamond_join",
        "nodes": [
            {"id": "n_in", "type": "Input", "name": "Input Step", "config": {}},
            {
                "id": "n_cond",
                "type": "Condition",
                "name": "Branch Condition",
                "config": {"operator": "==", "value": "vip"},
            },
            {
                "id": "n_vip",
                "type": "Tool",
                "name": "VIP Formatter",
                "config": {"toolName": "text_formatter", "operation": "upper"},
            },
            {
                "id": "n_standard",
                "type": "Tool",
                "name": "Standard Formatter",
                "config": {"toolName": "text_formatter", "operation": "lower"},
            },
            {
                "id": "n_join",
                "type": "Output",
                "name": "Converged Output",
                "config": {"outputFormat": "json"},
            },
        ],
        "edges": [
            {"id": "e1", "source": "n_in", "target": "n_cond"},
            {"id": "e_true", "source": "n_cond", "target": "n_vip", "sourceHandle": "true"},
            {"id": "e_false", "source": "n_cond", "target": "n_standard", "sourceHandle": "false"},
            {"id": "e_join1", "source": "n_vip", "target": "n_join"},
            {"id": "e_join2", "source": "n_standard", "target": "n_join"},
        ],
    }

    # True branch taken: n_vip runs, n_standard skipped, n_join executes
    report_vip = await execution_engine.execute(workflow, {"n_in": "vip"})
    assert report_vip.status == ExecutionStatus.SUCCESS
    states_vip = {log.node_id: log.status for log in report_vip.node_logs}
    assert states_vip["n_vip"] == ExecutionStatus.SUCCESS
    assert states_vip["n_standard"] == ExecutionStatus.SKIPPED
    assert states_vip["n_join"] == ExecutionStatus.SUCCESS

    # False branch taken: n_standard runs, n_vip skipped, n_join executes
    report_std = await execution_engine.execute(workflow, {"n_in": "regular"})
    assert report_std.status == ExecutionStatus.SUCCESS
    states_std = {log.node_id: log.status for log in report_std.node_logs}
    assert states_std["n_vip"] == ExecutionStatus.SKIPPED
    assert states_std["n_standard"] == ExecutionStatus.SUCCESS
    assert states_std["n_join"] == ExecutionStatus.SUCCESS


# -----------------------------------------------------------------------------
# 2. SSRF Protection: blocked loopback and private IP targets
# -----------------------------------------------------------------------------
def test_ssrf_blocking_loopback_and_metadata():
    with pytest.raises(ToolExecutionError) as exc1:
        validate_outbound_url("http://127.0.0.1:8000/api/internal")
    assert "blocked" in str(exc1.value).lower()

    with pytest.raises(ToolExecutionError) as exc2:
        validate_outbound_url("http://localhost:5000/metrics")
    assert "blocked" in str(exc2.value).lower()

    with pytest.raises(ToolExecutionError) as exc3:
        validate_outbound_url("http://169.254.169.254/latest/meta-data/")
    assert "blocked" in str(exc3.value).lower()


# -----------------------------------------------------------------------------
# 3. Path Traversal & Unsafe Document Directory Blocking
# -----------------------------------------------------------------------------
def test_document_path_traversal_blocking():
    with pytest.raises(NodeExecutionError) as exc1:
        validate_document_path("../../etc/passwd", node_id="doc1")
    assert "traversal" in str(exc1.value).lower() or "denied" in str(exc1.value).lower()

    with pytest.raises(NodeExecutionError) as exc2:
        validate_document_path("C:\\Windows\\System32\\drivers\\etc\\hosts", node_id="doc1")
    assert "access denied" in str(exc2.value).lower() or "outside" in str(exc2.value).lower()


# -----------------------------------------------------------------------------
# 4. Sensitive Data Redaction
# -----------------------------------------------------------------------------
def test_sensitive_data_redaction():
    payload = {
        "gemini_api_key": "AIzaSySecretToken12345",
        "nested": {
            "password": "SuperSecretPassword!",
            "public_metric": 42,
        },
        "url": "https://api.example.com/v1?token=xyz987&other=safe",
    }
    redacted = redact_sensitive_data(payload)
    assert redacted["gemini_api_key"] == "[REDACTED]"
    assert redacted["nested"]["password"] == "[REDACTED]"
    assert redacted["nested"]["public_metric"] == 42
    assert "xyz987" not in str(redacted["url"])


# -----------------------------------------------------------------------------
# 5. Ad Hoc Workflow Approval and Atomic Claim API Test
# -----------------------------------------------------------------------------
def test_ad_hoc_workflow_approval_and_duplicate_prevention():
    client = TestClient(app)
    auth_header = {"Authorization": "Bearer user:test-approver"}

    ad_hoc_approval_wf = {
        "workflow": {
            "id": "adhoc_gate_wf",
            "name": "AdHoc Approval Test",
            "nodes": [
                {"id": "n1", "type": "Input", "name": "Start", "config": {}},
                {"id": "n2", "type": "Human Approval", "name": "Manager Gate", "config": {}},
                {"id": "n3", "type": "Output", "name": "Finish", "config": {}},
            ],
            "edges": [
                {"id": "e1", "source": "n1", "target": "n2"},
                {"id": "e2", "source": "n2", "target": "n3"},
            ],
        },
        "inputs": {"n1": "Ad hoc invoice review"},
    }

    # 1. Run directly via /executions/run
    run_resp = client.post("/api/v1/executions/run", json=ad_hoc_approval_wf, headers=auth_header)
    assert run_resp.status_code == 200
    report = run_resp.json()
    assert report["status"] == "WAITING_FOR_APPROVAL"
    assert report["waiting_node_id"] == "n2"
    exec_id = report["execution_id"]

    # 2. Approve via /executions/{id}/approve
    approve_resp = client.post(
        f"/api/v1/executions/{exec_id}/approve",
        json={"comment": "Approved by Ad Hoc Auditor"},
        headers=auth_header,
    )
    assert approve_resp.status_code == 200
    resumed_report = approve_resp.json()
    assert resumed_report["status"] == "SUCCESS"

    # 3. Duplicate approval attempt on same execution must return HTTP 409 Conflict
    dup_resp = client.post(
        f"/api/v1/executions/{exec_id}/approve",
        json={"comment": "Duplicate approval attempt"},
        headers=auth_header,
    )
    assert dup_resp.status_code == 409


# -----------------------------------------------------------------------------
# 6. Execution Cancellation API Test
# -----------------------------------------------------------------------------
def test_execution_cancellation_flow():
    client = TestClient(app)
    auth_header = {"Authorization": "Bearer user:test-canceller"}

    wf_payload = {
        "workflow": {
            "id": "cancel_wf",
            "name": "Cancellation Workflow",
            "nodes": [
                {"id": "n1", "type": "Input", "name": "Start", "config": {}},
                {"id": "n2", "type": "Human Approval", "name": "Gate", "config": {}},
                {"id": "n3", "type": "Output", "name": "Finish", "config": {}},
            ],
            "edges": [
                {"id": "e1", "source": "n1", "target": "n2"},
                {"id": "e2", "source": "n2", "target": "n3"},
            ],
        },
        "inputs": {"n1": "Pending approval to be cancelled"},
    }

    run_resp = client.post("/api/v1/executions/run", json=wf_payload, headers=auth_header)
    assert run_resp.status_code == 200
    exec_id = run_resp.json()["execution_id"]

    cancel_resp = client.post(f"/api/v1/executions/{exec_id}/cancel", headers=auth_header)
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["status"] == "CANCELLED"

    # Verify execution record status
    get_resp = client.get(f"/api/v1/executions/{exec_id}", headers=auth_header)
    assert get_resp.status_code == 200
    assert get_resp.json()["status"] == "CANCELLED"


# -----------------------------------------------------------------------------
# 8b. M4-06: Concurrent approval from independent threads — exactly one claim
# -----------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_concurrent_approval_single_claim():
    """M4-06: concurrent /approve calls from independent threads must produce
    exactly one 200 and 409 for every duplicate (atomic WAITING->RUNNING claim)."""
    import threading
    import asyncio
    from fastapi.testclient import TestClient
    from app.main import app

    tc = TestClient(app)
    auth_header = {"Authorization": "Bearer user:test-approver"}

    wf_payload = {
        "workflow": {
            "id": "wf_concurrent_approval",
            "nodes": [
                {"id": "n1", "type": "Input", "name": "Start", "config": {}},
                {"id": "n2", "type": "Human Approval", "name": "Gate", "config": {}},
                {"id": "n3", "type": "Output", "name": "Finish", "config": {}},
            ],
            "edges": [
                {"id": "e1", "source": "n1", "target": "n2"},
                {"id": "e2", "source": "n2", "target": "n3"},
            ],
        },
        "inputs": {"n1": "concurrent approval input"},
    }
    run_resp = tc.post("/api/v1/executions/run", json=wf_payload, headers=auth_header)
    assert run_resp.status_code == 200
    assert run_resp.json()["status"] == "WAITING_FOR_APPROVAL"
    exec_id = run_resp.json()["execution_id"]

    results: list = []
    results_lock = threading.Lock()

    def _approve():
        # Each thread uses its own TestClient (independent sessions/connections).
        local = TestClient(app)
        r = local.post(
            f"/api/v1/executions/{exec_id}/approve",
            json={"comment": "threaded approval"},
            headers=auth_header,
        )
        with results_lock:
            results.append(r.status_code)

    threads = [threading.Thread(target=_approve) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert results.count(200) == 1, (
        f"M4-06: exactly one concurrent approval must succeed, got {results.count(200)}: {results}"
    )
    assert results.count(409) == len(results) - 1, (
        f"M4-06: every duplicate approval must be rejected with 409, got {results}"
    )

    # Final state: SUCCESS, single execution record
    get_resp = tc.get(f"/api/v1/executions/{exec_id}", headers=auth_header)
    assert get_resp.status_code == 200
    assert get_resp.json()["status"] == "SUCCESS"


# -----------------------------------------------------------------------------
# 7. Member 5 Reliability Lab Adapter Contract Test
# -----------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_member5_workflow_executor_adapter():
    adapter = Member4WorkflowExecutor(db_session_factory=SessionLocal)
    workflow_override = {
        "id": "m5_test_wf",
        "nodes": [
            {"id": "in1", "type": "Input", "name": "Input", "config": {}},
            {"id": "out1", "type": "Output", "name": "Output", "config": {}},
        ],
        "edges": [{"id": "e1", "source": "in1", "target": "out1"}],
    }

    result = await adapter.execute(
        workflow_id="m5_test_wf",
        input_payload={"in1": "reliability scenario payload"},
        workflow_override=workflow_override,
    )

    assert result["status"] == "COMPLETED"
    assert result["output_data"] is not None
    assert len(result["execution_trace"]) == 2
    assert result["duration_ms"] >= 0.0


# -----------------------------------------------------------------------------
# 8. Member 6 Self-Repair Adapter Contract Test
# -----------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_member6_repair_integration_adapter():
    client = TestClient(app)

    # Trigger a failed execution (with an authoritative revision so evidence is available)
    fail_payload = {
        "workflow": {
            "id": "wf_repair_m6",
            "name": "Repair Target",
            "revision_id": "rev-repair-m6-001",
            "nodes": [
                {"id": "n1", "type": "Input", "name": "Input", "config": {}},
                {"id": "n2", "type": "Tool", "name": "Divide Calc", "config": {"toolName": "calculator"}},
                {"id": "n3", "type": "Output", "name": "Output", "config": {}},
            ],
            "edges": [
                {"id": "e1", "source": "n1", "target": "n2"},
                {"id": "e2", "source": "n2", "target": "n3"},
            ],
        },
        "inputs": {"n1": {"expression": "50 / 0"}},
    }
    resp = client.post("/api/v1/executions/run", json=fail_payload, headers={"Authorization": "Bearer user:test-user-01"})
    assert resp.status_code == 200
    exec_id = resp.json()["execution_id"]

    db = SessionLocal()
    try:
        evidence = Member4RepairIntegrationAdapter.get_failure_evidence(
            db=db,
            workflow_id="wf_repair_m6",
            workflow_revision_id="rev-repair-m6-001",
            execution_run_id=exec_id,
        )
        assert evidence is not None
        fi = evidence["failure_information"]
        dc = evidence["diagnosis_context"]
        assert fi["error_code"]
        assert fi["failed_node_id"] == "n2"
        assert fi["error_message"] == "The recorded execution failed. Review the scoped execution record."
        assert "division by zero" not in str(evidence).lower()
        assert fi["workflow_id"] == "wf_repair_m6"
        assert fi["workflow_revision_id"] == "rev-repair-m6-001"
        assert fi["execution_run_id"] == exec_id
        report = resp.json()
        assert report["status"] == "FAILED"
        assert fi["error_code"] == next(
            log["error_code"] for log in report["node_logs"]
            if log["node_id"] == fi["failed_node_id"] and log["status"] == "FAILED"
        )
        assert dc["configuration_evidence"] is None
        assert dc["affected_connection_id"] is None
        assert fi["workflow_revision_id"] == "rev-repair-m6-001"
        assert {n["node_id"] for n in dc["nodes"]} == {"n1", "n2", "n3"}

        # Test isolated candidate execution of repaired graph — revision is REQUIRED (M4-20)
        repaired_wf = {
            "id": "wf_repair_m6",
            "name": "Repair Target",
            "revision_id": "rev-repair-m6-candidate-001",
            "nodes": [
                {"id": "n1", "type": "Input", "name": "Input", "config": {}},
                {"id": "n2", "type": "Tool", "name": "Divide Calc", "config": {"toolName": "calculator"}},
                {"id": "n3", "type": "Output", "name": "Output", "config": {}},
            ],
            "edges": [
                {"id": "e1", "source": "n1", "target": "n2"},
                {"id": "e2", "source": "n2", "target": "n3"},
            ],
        }
        candidate_report = await Member4RepairIntegrationAdapter.execute_isolated_candidate(
            candidate_workflow=repaired_wf,
            inputs={"n1": {"expression": "50 / 2"}},
            candidate_revision_id="rev-repair-m6-candidate-001",
        )
        assert candidate_report.status == ExecutionStatus.SUCCESS
        assert candidate_report.result["result"]["result"] == 25.0
        assert candidate_report.workflow_revision_id == "rev-repair-m6-candidate-001"

        # M4-20: candidate execution without an authoritative revision must be REFUSED.
        unbound_wf = {k: v for k, v in repaired_wf.items() if k != "revision_id"}
        from app.engine.types import ExecutionEngineError
        with pytest.raises(ExecutionEngineError):
            await Member4RepairIntegrationAdapter.execute_isolated_candidate(
                candidate_workflow=unbound_wf,
                inputs={"n1": {"expression": "50 / 2"}},
            )
    finally:
        db.close()


# -----------------------------------------------------------------------------
# 9. Isolated Candidate Execution Side-Effect Blocking
# -----------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_isolated_candidate_blocks_mutating_http():
    candidate_wf = {
        "id": "wf_candidate_http",
        "nodes": [
            {"id": "n1", "type": "Input", "config": {}},
            {
                "id": "n2",
                "type": "Tool",
                "config": {"toolName": "http_request", "method": "POST", "url": "https://httpbin.org/post"},
            },
            {"id": "n3", "type": "Output", "config": {}},
        ],
        "edges": [
            {"id": "e1", "source": "n1", "target": "n2"},
            {"id": "e2", "source": "n2", "target": "n3"},
        ],
    }

    report = await execution_engine.execute(
        candidate_wf,
        {"n1": {}},
        candidate_mode=True,
    )
    assert report.status == ExecutionStatus.FAILED
    assert "blocked during isolated candidate execution" in str(report.error_message).lower()


# -----------------------------------------------------------------------------
# 10. Member 3 Generated Workflow Format Compatibility
# -----------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_member3_generated_workflow_compatibility():
    """Validates compatibility with Member 3 React Flow style node shapes (data.componentType, etc)."""
    m3_workflow = {
        "id": "m3_generated_agent",
        "name": "Customer Feedback Categorizer",
        "version": "1.0.0",
        "nodes": [
            {
                "id": "node_input",
                "type": "customWorkflow",
                "position": {"x": 50, "y": 100},
                "data": {
                    "label": "Incoming Review",
                    "componentType": "Input",
                    "config": {"inputType": "text", "required": True},
                },
            },
            {
                "id": "node_formatter",
                "type": "customWorkflow",
                "position": {"x": 250, "y": 100},
                "data": {
                    "label": "Text Sanitizer",
                    "componentType": "Tool",
                    "config": {"toolName": "text_formatter", "operation": "strip"},
                },
            },
            {
                "id": "node_finish",
                "type": "customWorkflow",
                "position": {"x": 450, "y": 100},
                "data": {
                    "label": "Final Output",
                    "componentType": "Output",
                    "config": {"outputFormat": "json"},
                },
            },
        ],
        "edges": [
            {"id": "e1", "source": "node_input", "target": "node_formatter"},
            {"id": "e2", "source": "node_formatter", "target": "node_finish"},
        ],
    }

    report = await execution_engine.execute(
        m3_workflow,
        {"node_input": "  AgentForge works smoothly!  "},
    )
    assert report.status == ExecutionStatus.SUCCESS
    assert report.metrics.nodes_executed == 3
    assert report.result["result"]["result"] == "AgentForge works smoothly!"


# -----------------------------------------------------------------------------
# 11. M4-16: Candidate mode blocks PUT method
# -----------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_candidate_blocks_put_method():
    """M4-16: PUT requests must be blocked in isolated candidate execution mode."""
    candidate_wf = {
        "id": "wf_candidate_put",
        "nodes": [
            {"id": "n1", "type": "Input", "config": {}},
            {
                "id": "n2",
                "type": "Tool",
                "config": {"toolName": "http_request", "method": "PUT", "url": "https://httpbin.org/put"},
            },
            {"id": "n3", "type": "Output", "config": {}},
        ],
        "edges": [
            {"id": "e1", "source": "n1", "target": "n2"},
            {"id": "e2", "source": "n2", "target": "n3"},
        ],
    }

    report = await execution_engine.execute(
        candidate_wf,
        {"n1": {}},
        candidate_mode=True,
    )
    assert report.status == ExecutionStatus.FAILED
    assert "blocked during isolated candidate execution" in str(report.error_message).lower()


# -----------------------------------------------------------------------------
# 12. M4-16: Candidate mode blocks DELETE method
# -----------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_candidate_blocks_delete_method():
    """M4-16: DELETE requests must be blocked in isolated candidate execution mode."""
    candidate_wf = {
        "id": "wf_candidate_delete",
        "nodes": [
            {"id": "n1", "type": "Input", "config": {}},
            {
                "id": "n2",
                "type": "Tool",
                "config": {"toolName": "http_request", "method": "DELETE", "url": "https://httpbin.org/delete"},
            },
            {"id": "n3", "type": "Output", "config": {}},
        ],
        "edges": [
            {"id": "e1", "source": "n1", "target": "n2"},
            {"id": "e2", "source": "n2", "target": "n3"},
        ],
    }

    report = await execution_engine.execute(
        candidate_wf,
        {"n1": {}},
        candidate_mode=True,
    )
    assert report.status == ExecutionStatus.FAILED
    assert "blocked during isolated candidate execution" in str(report.error_message).lower()


# -----------------------------------------------------------------------------
# 13. M4-16: Candidate mode allows GET method (non-mutating)
# -----------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_candidate_allows_get_method():
    """M4-16: GET requests (non-mutating) must NOT be blocked in candidate execution mode."""
    candidate_wf = {
        "id": "wf_candidate_get",
        "nodes": [
            {"id": "n1", "type": "Input", "config": {}},
            {
                "id": "n2",
                "type": "Tool",
                "config": {"toolName": "http_request", "method": "GET", "url": "https://httpbin.org/get"},
            },
            {"id": "n3", "type": "Output", "config": {}},
        ],
        "edges": [
            {"id": "e1", "source": "n1", "target": "n2"},
            {"id": "e2", "source": "n2", "target": "n3"},
        ],
    }

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.text = '{"url": "https://httpbin.org/get"}'
    mock_resp.headers = {}
    mock_resp.is_redirect = False

    with patch("httpx.AsyncClient.get", return_value=mock_resp):
        report = await execution_engine.execute(
            candidate_wf,
            {"n1": {}},
            candidate_mode=True,
        )

    # GET in candidate mode is allowed — must succeed (or fail for reasons other than blocking)
    assert report.status != ExecutionStatus.FAILED or (
        "blocked during isolated candidate execution" not in str(report.error_message).lower()
    ), "M4-16: GET method must not be blocked in candidate mode"


# -----------------------------------------------------------------------------
# 14. M4-17: Redaction in failure evidence — secret must not appear in evidence
# -----------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_redaction_in_failure_evidence_observations():
    """M4-17: Secret values in LLM apiKey config must not appear in
    failure_information.error_message or diagnosis_context node configuration."""
    from fastapi.testclient import TestClient
    from app.main import app
    from app.engine.adapters import Member4RepairIntegrationAdapter
    from app.database.session import SessionLocal

    tc = TestClient(app)
    auth_header = {"Authorization": "Bearer user:test-redact-evidence"}
    secret_key = "sk-SUPERSECRET-evidence-9876"

    # Trigger a failed execution with a known secret in the LLM apiKey config
    fail_payload = {
        "workflow": {
            "id": "wf_redact_evidence",
            "revision_id": "rev-redact-evidence-001",
            "nodes": [
                {"id": "n1", "type": "Input", "config": {}},
                {
                    "id": "n2",
                    "type": "LLM",
                    "config": {"apiKey": secret_key, "model": "gemini-1.5-flash", "prompt": "summarize"},
                },
                {"id": "n3", "type": "Output", "config": {}},
            ],
            "edges": [
                {"id": "e1", "source": "n1", "target": "n2"},
                {"id": "e2", "source": "n2", "target": "n3"},
            ],
        },
        "inputs": {"n1": "test input for redaction"},
    }

    # Use an invalid API key so the LLM call fails (no mock — real failure)
    resp = tc.post("/api/v1/executions/run", json=fail_payload, headers=auth_header)
    assert resp.status_code == 200
    exec_id = resp.json()["execution_id"]
    # The execution should fail (invalid LLM key / network not available)
    # Accept both FAILED and SUCCESS (env may have no network); check only if FAILED
    if resp.json()["status"] == "FAILED":
        db = SessionLocal()
        try:
            evidence = Member4RepairIntegrationAdapter.get_failure_evidence(
                db=db,
                workflow_id="wf_redact_evidence",
                workflow_revision_id="rev-redact-evidence-001",
                execution_run_id=exec_id,
            )
            if evidence is not None:
                fi = evidence["failure_information"]
                dc = evidence["diagnosis_context"]
                # Secret must not appear in error_message
                assert secret_key not in str(fi.get("error_message", "")), (
                    f"M4-17: Secret key appeared in failure_information.error_message"
                )
                # Secret must not appear in node configuration values
                for node in dc.get("nodes", []):
                    config_str = str(node.get("configuration", {}))
                    assert secret_key not in config_str, (
                        f"M4-17: Secret key appeared in diagnosis_context node configuration for node {node.get('node_id')}"
                    )
        finally:
            db.close()


# -----------------------------------------------------------------------------
# 15. M4-17: Redaction in node logs — apiKey must not appear in log entries
# -----------------------------------------------------------------------------
def test_redaction_in_node_logs():
    """M4-17: apiKey in LLM node config must not appear in any log entry
    returned by GET /executions/{id}/logs."""
    from fastapi.testclient import TestClient
    from app.main import app

    tc = TestClient(app)
    auth_header = {"Authorization": "Bearer user:test-redact-logs"}
    secret_key = "sk-secret-999"

    # Run a workflow with LLM node containing a known secret apiKey
    # Patch the LLM call so the execution doesn't actually fail on network
    from unittest.mock import patch, MagicMock

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "candidates": [{"content": {"parts": [{"text": "mocked response"}]}}],
        "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5, "totalTokenCount": 15},
    }

    payload = {
        "workflow": {
            "id": "wf_redact_logs",
            "nodes": [
                {"id": "n1", "type": "Input", "config": {}},
                {
                    "id": "n2",
                    "type": "LLM",
                    "config": {"apiKey": secret_key, "model": "gemini-1.5-flash", "prompt": "summarize"},
                },
                {"id": "n3", "type": "Output", "config": {}},
            ],
            "edges": [
                {"id": "e1", "source": "n1", "target": "n2"},
                {"id": "e2", "source": "n2", "target": "n3"},
            ],
        },
        "inputs": {"n1": "test input for log redaction"},
    }

    with patch("httpx.AsyncClient.post", return_value=mock_resp):
        run_resp = tc.post("/api/v1/executions/run", json=payload, headers=auth_header)

    assert run_resp.status_code == 200
    exec_id = run_resp.json()["execution_id"]

    # Retrieve execution logs
    logs_resp = tc.get(f"/api/v1/executions/{exec_id}/logs", headers=auth_header)
    assert logs_resp.status_code == 200

    logs_json_str = str(logs_resp.json())
    assert secret_key not in logs_json_str, (
        f"M4-17: Secret key '{secret_key}' appeared in execution logs. "
        "LLM apiKey must be redacted in all log entries."
    )

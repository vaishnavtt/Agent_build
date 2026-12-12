def test_execution_persistence_status_normalization_and_telemetry(client):
    """Verify execution creation, update, status normalization, and unknown status preservation."""
    wf = client.post(
        "/api/v1/workflows",
        json={"name": "Exec Workflow", "nodes": [{"id": "n1"}], "edges": []},
    ).json()
    wf_id = wf["id"]
    rev_id = wf["active_revision_id"]

    # Create pending execution with unknown telemetry remaining NULL
    res = client.post(
        f"/api/v1/workflows/{wf_id}/execute",
        json={
            "workflow_id": wf_id,
            "revision_id": rev_id,
            "status": "RUNNING",
            "input_payload": {"prompt": "hello"},
        },
    )
    assert res.status_code == 201
    ex = res.json()
    assert ex["status"] == "RUNNING"
    assert ex["revision_id"] == rev_id
    assert ex["token_usage"] is None
    assert ex["estimated_cost"] is None

    # Update execution to completed with measured telemetry
    upd = client.patch(
        f"/api/v1/executions/{ex['id']}",
        json={
            "status": "COMPLETED",
            "output_result": {"answer": "world"},
            "execution_duration": 1.25,
            "ai_provider": "gemini",
            "ai_model": "gemini-1.5-pro",
        },
    )
    assert upd.status_code == 200
    upd_data = upd.json()
    assert upd_data["status"] == "COMPLETED"
    assert upd_data["output_result"] == {"answer": "world"}
    assert upd_data["execution_duration"] == 1.25
    assert upd_data["token_usage"] is None

    # Unknown legacy status is preserved verbatim
    unk = client.post(
        f"/api/v1/workflows/{wf_id}/execute",
        json={"workflow_id": wf_id, "status": "LEGACY_CUSTOM_STATE"},
    )
    assert unk.status_code == 201
    assert unk.json()["status"] == "LEGACY_CUSTOM_STATE"

    # List endpoints filter cleanly
    all_execs = client.get(f"/api/v1/executions?workflow_id={wf_id}").json()
    assert len(all_execs) == 2
    completed_only = client.get(f"/api/v1/workflows/{wf_id}/executions?status=COMPLETED").json()
    assert len(completed_only) == 1
    assert completed_only[0]["id"] == ex["id"]


def test_atomic_execution_idempotency_and_unique_constraint(client, db_session):
    """Verify duplicate idempotency keys return the original execution and DB enforces uniqueness."""
    import pytest
    from sqlalchemy.exc import IntegrityError
    from app.models.workflow import WorkflowExecutionModel

    wf = client.post(
        "/api/v1/workflows",
        json={"name": "Idem Workflow", "nodes": [{"id": "n1"}], "edges": []},
    ).json()
    wf_id = wf["id"]

    # First call via Idempotency-Key header
    first = client.post(
        f"/api/v1/workflows/{wf_id}/execute",
        json={"workflow_id": wf_id, "status": "COMPLETED", "output_result": {"val": 1}},
        headers={"Idempotency-Key": "run-abc-123"},
    )
    assert first.status_code == 201
    first_id = first.json()["id"]

    # Retry with same Idempotency-Key header returns the exact same execution
    retry = client.post(
        f"/api/v1/workflows/{wf_id}/execute",
        json={"workflow_id": wf_id, "status": "COMPLETED", "output_result": {"val": 2}},
        headers={"Idempotency-Key": "run-abc-123"},
    )
    assert retry.status_code == 201
    assert retry.json()["id"] == first_id
    assert retry.json()["output_result"] == {"val": 1}

    # DB-level unique constraint rejects raw duplicate (workflow_id, idempotency_key)
    dup_model = WorkflowExecutionModel(
        workflow_id=wf_id,
        idempotency_key="run-abc-123",
        status="completed",
    )
    db_session.add(dup_model)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Multiple NULL idempotency_key rows remain allowed
    no_key_1 = client.post(
        f"/api/v1/workflows/{wf_id}/execute",
        json={"workflow_id": wf_id, "status": "completed"},
    )
    no_key_2 = client.post(
        f"/api/v1/workflows/{wf_id}/execute",
        json={"workflow_id": wf_id, "status": "completed"},
    )
    assert no_key_1.status_code == 201 and no_key_2.status_code == 201
    assert no_key_1.json()["id"] != no_key_2.json()["id"]


def test_idempotency_digest_and_revision_conflict_detection(client):
    """Verify identical (key, revision, input) returns existing, while changed input or revision returns 409."""
    wf = client.post(
        "/api/v1/workflows",
        json={"name": "Digest Conflict WF", "nodes": [{"id": "n1"}], "edges": []},
    ).json()
    wf_id = wf["id"]
    rev1_id = wf["active_revision_id"]

    # Create Revision 2
    upd_wf = client.put(
        f"/api/v1/workflows/{wf_id}",
        json={"name": "Digest Conflict WF v2", "nodes": [{"id": "n1"}, {"id": "n2"}], "edges": []},
    ).json()
    rev2_id = upd_wf["active_revision_id"]
    assert rev2_id != rev1_id

    # Initial execution with key + rev1 + input A
    first = client.post(
        f"/api/v1/workflows/{wf_id}/execute",
        json={
            "workflow_id": wf_id,
            "revision_id": rev1_id,
            "status": "COMPLETED",
            "input_payload": {"b": 2, "a": 1},
            "output_result": {"ok": True},
        },
        headers={"Idempotency-Key": "idem-digest-1"},
    )
    assert first.status_code == 201
    first_data = first.json()
    assert first_data["input_digest"] is not None

    # Identical retry (even with different JSON key order) returns existing execution
    same_retry = client.post(
        f"/api/v1/workflows/{wf_id}/execute",
        json={
            "workflow_id": wf_id,
            "revision_id": rev1_id,
            "status": "COMPLETED",
            "input_payload": {"a": 1, "b": 2},
        },
        headers={"Idempotency-Key": "idem-digest-1"},
    )
    assert same_retry.status_code == 201
    assert same_retry.json()["id"] == first_data["id"]

    # Reuse same key with DIFFERENT input payload -> 409 Conflict
    diff_input = client.post(
        f"/api/v1/workflows/{wf_id}/execute",
        json={
            "workflow_id": wf_id,
            "revision_id": rev1_id,
            "status": "COMPLETED",
            "input_payload": {"a": 999, "b": 2},
        },
        headers={"Idempotency-Key": "idem-digest-1"},
    )
    assert diff_input.status_code == 409

    # Reuse same key with DIFFERENT revision_id -> 409 Conflict
    diff_rev = client.post(
        f"/api/v1/workflows/{wf_id}/execute",
        json={
            "workflow_id": wf_id,
            "revision_id": rev2_id,
            "status": "COMPLETED",
            "input_payload": {"a": 1, "b": 2},
        },
        headers={"Idempotency-Key": "idem-digest-1"},
    )
    assert diff_rev.status_code == 409


def test_execution_claim_lifecycle_and_concurrency(client, tmp_path):
    """Verify NEWLY_CLAIMED, IN_PROGRESS, COMPLETED, CONFLICT and concurrent claim safety."""
    from concurrent.futures import ThreadPoolExecutor
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from app.database.base import Base
    from app.schemas.workflow import ExecutionClaimRequest, WorkflowCreate
    from app.services.workflow_service import WorkflowService

    wf = client.post(
        "/api/v1/workflows",
        json={"name": "Claim WF", "nodes": [{"id": "n1"}], "edges": []},
    ).json()
    wf_id = wf["id"]
    rev1_id = wf["active_revision_id"]

    upd_wf = client.put(
        f"/api/v1/workflows/{wf_id}",
        json={"name": "Claim WF v2"},
    ).json()
    rev2_id = upd_wf["active_revision_id"]

    # 1. NEWLY_CLAIMED -> HTTP 201, should_dispatch=True
    claim1 = client.post(
        f"/api/v1/workflows/{wf_id}/executions/claim",
        json={
            "idempotency_key": "claim-key-1",
            "revision_id": rev1_id,
            "input_payload": {"task": "summarize", "text": "abc"},
        },
    )
    assert claim1.status_code == 201
    c1 = claim1.json()
    assert c1["outcome"] == "NEWLY_CLAIMED"
    assert c1["should_dispatch"] is True
    exec_id = c1["execution_id"]
    assert exec_id is not None

    # 2. Retry while running -> IN_PROGRESS, HTTP 200, should_dispatch=False, same execution_id
    claim2 = client.post(
        f"/api/v1/workflows/{wf_id}/executions/claim",
        json={
            "idempotency_key": "claim-key-1",
            "revision_id": rev1_id,
            "input_payload": {"text": "abc", "task": "summarize"},
        },
    )
    assert claim2.status_code == 200
    c2 = claim2.json()
    assert c2["outcome"] == "IN_PROGRESS"
    assert c2["should_dispatch"] is False
    assert c2["execution_id"] == exec_id

    # 3. Conflict with different input or different revision -> CONFLICT, HTTP 409, should_dispatch=False
    conflict_input = client.post(
        f"/api/v1/workflows/{wf_id}/executions/claim",
        json={
            "idempotency_key": "claim-key-1",
            "revision_id": rev1_id,
            "input_payload": {"task": "different"},
        },
    )
    assert conflict_input.status_code == 409
    assert conflict_input.json()["outcome"] == "CONFLICT"
    assert conflict_input.json()["should_dispatch"] is False
    assert conflict_input.json()["execution_id"] == exec_id

    conflict_rev = client.post(
        f"/api/v1/workflows/{wf_id}/executions/claim",
        json={
            "idempotency_key": "claim-key-1",
            "revision_id": rev2_id,
            "input_payload": {"task": "summarize", "text": "abc"},
        },
    )
    assert conflict_rev.status_code == 409
    assert conflict_rev.json()["outcome"] == "CONFLICT"
    assert conflict_rev.json()["should_dispatch"] is False

    # 4. Complete the execution, then retry claim -> COMPLETED, HTTP 200, should_dispatch=False
    patch_res = client.patch(
        f"/api/v1/executions/{exec_id}",
        json={
            "status": "COMPLETED",
            "output": {"result": "done"},
            "metrics": {"latency_ms": 142, "steps": 3},
            "node_logs": [{"node_id": "n1", "status": "ok"}],
        },
    )
    assert patch_res.status_code == 200

    claim3 = client.post(
        f"/api/v1/workflows/{wf_id}/executions/claim",
        json={
            "idempotency_key": "claim-key-1",
            "revision_id": rev1_id,
            "input_payload": {"task": "summarize", "text": "abc"},
        },
    )
    assert claim3.status_code == 200
    c3 = claim3.json()
    assert c3["outcome"] == "COMPLETED"
    assert c3["should_dispatch"] is False
    assert c3["execution_id"] == exec_id
    assert c3["execution"]["metrics"] == {"latency_ms": 142, "steps": 3}

    # 5. Concurrent claims on a file-backed SQLite DB: exactly one NEWLY_CLAIMED
    concurrent_db = tmp_path / "concurrent_claims.db"
    concurrent_engine = create_engine(
        f"sqlite:///{concurrent_db.as_posix()}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=concurrent_engine)
    ConcurrentSession = sessionmaker(bind=concurrent_engine)

    seed_sess = ConcurrentSession()
    try:
        seed_wf = WorkflowService(seed_sess).create_workflow(
            WorkflowCreate(name="Concurrent Claim WF", nodes=[{"id": "n1"}], edges=[]),
            creator_id="concurrent-owner",
        )
        c_wf_id = seed_wf.id
        c_rev_id = seed_wf.active_revision_id
    finally:
        seed_sess.close()

    def _race_claim(_idx: int):
        sess = ConcurrentSession()
        try:
            svc = WorkflowService(sess)
            return svc.claim_execution(
                c_wf_id,
                ExecutionClaimRequest(
                    idempotency_key="concurrent-claim-key",
                    revision_id=c_rev_id,
                    input_payload={"item": 42},
                ),
            )
        finally:
            sess.close()

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_race_claim, range(4)))
    concurrent_engine.dispose()

    newly_claimed = [r for r in results if r.outcome.value == "NEWLY_CLAIMED"]
    already_claimed = [r for r in results if r.outcome.value == "IN_PROGRESS"]
    assert len(newly_claimed) == 1
    assert len(already_claimed) == 3
    assert all(r.execution_id == newly_claimed[0].execution_id for r in results)
    assert sum(1 for r in results if r.should_dispatch) == 1


def test_execution_receipt_fields_durable_persistence(client, db_session):
    """Verify metrics, error_code, failed_node_id, output/output_result, error_message, and node_logs persist."""
    wf = client.post(
        "/api/v1/workflows",
        json={"name": "Receipt WF", "nodes": [{"id": "n1"}], "edges": []},
    ).json()
    wf_id = wf["id"]

    created = client.post(
        f"/api/v1/workflows/{wf_id}/execute",
        json={
            "workflow_id": wf_id,
            "revision_id": wf["active_revision_id"],
            "status": "FAILED",
            "input_payload": {"q": "test"},
            "output": {"partial": True},
            "error_message": "Tool invocation timed out",
            "error_code": "TOOL_TIMEOUT",
            "failed_node_id": "node-tool-2",
            "metrics": {"duration_ms": 5001, "retries": 2},
            "node_logs": [{"node_id": "node-tool-2", "error": "timeout"}],
        },
    )
    assert created.status_code == 201
    ex_id = created.json()["id"]

    # Expire ORM cache and read back via API to prove DB persistence
    db_session.expire_all()
    fetched = client.get(f"/api/v1/executions/{ex_id}")
    assert fetched.status_code == 200
    body = fetched.json()
    assert body["status"] == "FAILED"
    assert body["output_result"] == {"partial": True}
    assert body["output"] == {"partial": True}
    assert body["error_message"] == "Tool invocation timed out"
    assert body["error_code"] == "TOOL_TIMEOUT"
    assert body["failed_node_id"] == "node-tool-2"
    assert body["metrics"] == {"duration_ms": 5001, "retries": 2}
    assert body["node_logs"] == [{"node_id": "node-tool-2", "error": "timeout"}]


def test_snapshot_normalization_and_authorized_lookup_contracts(client, db_session):
    """Verify snapshot exposes top-level id/name + metadata.id/name and authorized revision/receipt lookups."""
    import pytest
    from fastapi import HTTPException
    from app.core.security import get_current_principal
    from app.main import app as fastapi_app
    from app.services.workflow_service import WorkflowService
    from tests.conftest import make_test_principal

    wf = client.post(
        "/api/v1/workflows",
        json={"name": "Snapshot Contract WF", "nodes": [{"id": "start"}], "edges": []},
    ).json()
    wf_id = wf["id"]
    rev_id = wf["active_revision_id"]

    # Revision endpoint returns normalized snapshot
    rev_resp = client.get(f"/api/v1/workflows/{wf_id}/revisions/{rev_id}")
    assert rev_resp.status_code == 200
    snap = rev_resp.json()["snapshot"]
    assert snap["id"] == wf_id
    assert snap["name"] == "Snapshot Contract WF"
    assert snap["metadata"]["id"] == wf_id
    assert snap["metadata"]["name"] == "Snapshot Contract WF"

    # Execution receipt created under owner
    exec_resp = client.post(
        f"/api/v1/workflows/{wf_id}/execute",
        json={"status": "COMPLETED", "output_result": {"ok": 1}},
    ).json()
    exec_id = exec_resp["id"]

    # Service-level reusable authorized interfaces
    svc = WorkflowService(db_session)
    owner_principal = make_test_principal("test-user-1")
    other_principal = make_test_principal("other-user-999")

    auth_rev = svc.get_authorized_revision(wf_id, rev_id, owner_principal)
    assert auth_rev.snapshot["id"] == wf_id
    assert auth_rev.snapshot["name"] == "Snapshot Contract WF"
    assert auth_rev.snapshot["metadata"]["id"] == wf_id

    auth_receipt = svc.get_authorized_execution_receipt(exec_id, owner_principal)
    assert auth_receipt.id == exec_id

    # Cross-owner access is denied with 403
    with pytest.raises(HTTPException) as exc_rev:
        svc.get_authorized_revision(wf_id, rev_id, other_principal)
    assert exc_rev.value.status_code == 403

    with pytest.raises(HTTPException) as exc_rec:
        svc.get_authorized_execution_receipt(exec_id, other_principal)
    assert exc_rec.value.status_code == 403

    # HTTP cross-owner receipt readback returns 403
    fastapi_app.dependency_overrides[get_current_principal] = lambda: other_principal
    http_forbidden = client.get(f"/api/v1/executions/{exec_id}")
    assert http_forbidden.status_code == 403

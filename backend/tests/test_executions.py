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

from app.models.workflow import WorkflowExecutionModel, WorkflowRevisionModel


def test_immutable_revisions_created_and_never_mutated_on_update(client, db_session):
    """Creating and updating a workflow appends immutable revisions without mutating prior snapshots."""
    res = client.post(
        "/api/v1/workflows",
        json={
            "name": "Rev Workflow",
            "version": "1.0.0",
            "nodes": [{"id": "n1", "type": "Input"}],
            "edges": [],
        },
    )
    assert res.status_code == 201
    wf = res.json()
    wf_id = wf["id"]
    rev1_id = wf["active_revision_id"]
    assert wf["current_revision_number"] == 1
    assert rev1_id is not None

    # Update workflow -> creates Revision 2, keeps Revision 1 snapshot intact
    upd = client.put(
        f"/api/v1/workflows/{wf_id}",
        json={
            "version": "1.1.0",
            "nodes": [{"id": "n1", "type": "Input"}, {"id": "n2", "type": "Output"}],
            "edges": [{"id": "e1", "source": "n1", "target": "n2"}],
        },
    )
    assert upd.status_code == 200
    wf2 = upd.json()
    assert wf2["current_revision_number"] == 2
    assert wf2["active_revision_id"] != rev1_id

    revs = client.get(f"/api/v1/workflows/{wf_id}/revisions").json()
    assert len(revs) == 2
    assert [r["revision_number"] for r in revs] == [2, 1]
    assert len(revs[1]["snapshot"]["nodes"]) == 1
    assert len(revs[0]["snapshot"]["nodes"]) == 2


def test_promotion_requires_passing_execution_and_checks_expected_revision(client, db_session):
    """Promotion requires completed execution evidence and enforces expected_revision_id."""
    wf = client.post(
        "/api/v1/workflows",
        json={"name": "Promote Test", "nodes": [{"id": "n1"}], "edges": []},
    ).json()
    wf_id = wf["id"]
    rev1_id = wf["active_revision_id"]

    # Without passing execution -> 412 Precondition Failed
    no_exec = client.post(f"/api/v1/workflows/{wf_id}/revisions/{rev1_id}/promote")
    assert no_exec.status_code == 412

    # Failed execution is not enough -> 412
    client.post(
        f"/api/v1/workflows/{wf_id}/execute",
        json={"workflow_id": wf_id, "revision_id": rev1_id, "status": "FAILED"},
    )
    assert client.post(f"/api/v1/workflows/{wf_id}/revisions/{rev1_id}/promote").status_code == 412

    # Completed execution enables promotion
    exec_ok = client.post(
        f"/api/v1/workflows/{wf_id}/execute",
        json={"workflow_id": wf_id, "revision_id": rev1_id, "status": "SUCCEEDED"},
    ).json()

    # Stale expected_revision_id -> 409 Conflict
    stale = client.post(
        f"/api/v1/workflows/{wf_id}/revisions/{rev1_id}/promote",
        json={"expected_revision_id": "stale-id", "execution_id": exec_ok["id"]},
    )
    assert stale.status_code == 409

    promoted = client.post(
        f"/api/v1/workflows/{wf_id}/revisions/{rev1_id}/promote",
        json={"expected_revision_id": rev1_id, "execution_id": exec_ok["id"]},
    )
    assert promoted.status_code == 200
    assert promoted.json()["is_verified"] is True

    last_working = client.get(f"/api/v1/workflows/{wf_id}/revisions/last-working")
    assert last_working.status_code == 200
    assert last_working.json()["id"] == rev1_id

    # Update to unverified Rev 2, then restore Rev 1 -> appends Rev 3 preserving Rev 1 & 2
    wf2 = client.put(
        f"/api/v1/workflows/{wf_id}",
        json={"nodes": [{"id": "n1"}, {"id": "broken"}]},
    ).json()
    rev2_id = wf2["active_revision_id"]
    restored = client.post(
        f"/api/v1/workflows/{wf_id}/revisions/{rev1_id}/restore",
        json={"expected_revision_id": rev2_id, "summary": "Rollback to verified rev 1"},
    )
    assert restored.status_code == 200
    assert restored.json()["revision_number"] == 3
    assert restored.json()["is_verified"] is True
    assert db_session.query(WorkflowRevisionModel).filter_by(workflow_id=wf_id).count() == 3


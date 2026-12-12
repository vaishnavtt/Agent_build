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
    no_exec = client.post(
        f"/api/v1/workflows/{wf_id}/revisions/{rev1_id}/promote",
        json={"expected_active_revision_id": rev1_id},
    )
    assert no_exec.status_code == 412

    # Failed execution is not enough -> 412
    client.post(
        f"/api/v1/workflows/{wf_id}/execute",
        json={"workflow_id": wf_id, "revision_id": rev1_id, "status": "FAILED"},
    )
    assert (
        client.post(
            f"/api/v1/workflows/{wf_id}/revisions/{rev1_id}/promote",
            json={"expected_active_revision_id": rev1_id},
        ).status_code
        == 412
    )

    # Trusted execution enables promotion (untrusted owner /execute cannot promote)
    from app.core.security import DEFAULT_USER_PERMISSIONS, VerifiedPrincipal, get_current_principal
    from app.main import app as fastapi_app
    from tests.conftest import make_test_principal

    untrusted_exec = client.post(
        f"/api/v1/workflows/{wf_id}/execute",
        json={"workflow_id": wf_id, "revision_id": rev1_id, "status": "SUCCEEDED"},
    ).json()
    assert untrusted_exec["is_trusted"] is False
    assert (
        client.post(
            f"/api/v1/workflows/{wf_id}/revisions/{rev1_id}/promote",
            json={"expected_active_revision_id": rev1_id, "execution_id": untrusted_exec["id"]},
        ).status_code
        == 412
    )

    runner_principal = VerifiedPrincipal(
        principal_id="trusted-runner",
        issuer="https://test-project.supabase.co/auth/v1",
        subject="trusted-runner",
        provider_role="service_principal",
        permissions=DEFAULT_USER_PERMISSIONS,
        is_service_principal=True,
        is_authenticated=True,
    )
    fastapi_app.dependency_overrides[get_current_principal] = lambda: runner_principal
    exec_ok = client.post(
        f"/api/v1/workflows/{wf_id}/execute",
        json={"workflow_id": wf_id, "revision_id": rev1_id, "status": "SUCCEEDED"},
    ).json()
    fastapi_app.dependency_overrides[get_current_principal] = lambda: make_test_principal()
    assert exec_ok["is_trusted"] is True

    # Stale expected_active_revision_id -> 409 Conflict
    stale = client.post(
        f"/api/v1/workflows/{wf_id}/revisions/{rev1_id}/promote",
        json={"expected_active_revision_id": "stale-id", "execution_id": exec_ok["id"]},
    )
    assert stale.status_code == 409

    promoted = client.post(
        f"/api/v1/workflows/{wf_id}/revisions/{rev1_id}/promote",
        json={"expected_active_revision_id": rev1_id, "execution_id": exec_ok["id"]},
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
        json={"expected_active_revision_id": rev2_id, "summary": "Rollback to verified rev 1"},
    )
    assert restored.status_code == 200
    assert restored.json()["revision_number"] == 3
    assert restored.json()["is_verified"] is True
    assert db_session.query(WorkflowRevisionModel).filter_by(workflow_id=wf_id).count() == 3


def test_exact_revision_promotion_and_mandatory_active_revision_checks(client, db_session, tmp_path):
    """Verify exact-revision promotion evidence checks and mandatory expected_active_revision_id concurrency."""
    from concurrent.futures import ThreadPoolExecutor
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from app.core.security import DEFAULT_USER_PERMISSIONS, VerifiedPrincipal, get_current_principal
    from app.database.base import Base
    from app.main import app as fastapi_app
    from app.schemas.workflow import WorkflowCreate, WorkflowExecutionCreate
    from app.services.workflow_service import RevisionConflictError, WorkflowService
    from tests.conftest import make_test_principal

    wf1 = client.post(
        "/api/v1/workflows",
        json={"name": "Exact Rev WF 1", "nodes": [{"id": "n1"}], "edges": []},
    ).json()
    wf1_id = wf1["id"]
    rev1_id = wf1["active_revision_id"]

    wf1_v2 = client.put(f"/api/v1/workflows/{wf1_id}", json={"name": "Exact Rev WF 1 v2"}).json()
    rev2_id = wf1_v2["active_revision_id"]

    other_wf = client.post(
        "/api/v1/workflows",
        json={"name": "Other WF", "nodes": [{"id": "n1"}], "edges": []},
    ).json()
    other_wf_id = other_wf["id"]
    other_rev_id = other_wf["active_revision_id"]

    runner_principal = VerifiedPrincipal(
        principal_id="trusted-runner",
        issuer="https://test-project.supabase.co/auth/v1",
        subject="trusted-runner",
        provider_role="service_principal",
        permissions=DEFAULT_USER_PERMISSIONS,
        is_service_principal=True,
        is_authenticated=True,
    )
    fastapi_app.dependency_overrides[get_current_principal] = lambda: runner_principal
    null_rev_exec = client.post(
        f"/api/v1/workflows/{wf1_id}/execute",
        json={"workflow_id": wf1_id, "revision_id": None, "status": "COMPLETED"},
    ).json()
    rev1_exec = client.post(
        f"/api/v1/workflows/{wf1_id}/execute",
        json={"workflow_id": wf1_id, "revision_id": rev1_id, "status": "COMPLETED"},
    ).json()
    other_wf_exec = client.post(
        f"/api/v1/workflows/{other_wf_id}/execute",
        json={"workflow_id": other_wf_id, "revision_id": other_rev_id, "status": "COMPLETED"},
    ).json()
    fastapi_app.dependency_overrides[get_current_principal] = lambda: make_test_principal()

    # Missing/null expected_active_revision_id rejected with 422 on promote & restore
    assert client.post(f"/api/v1/workflows/{wf1_id}/revisions/{rev1_id}/promote").status_code == 422
    assert (
        client.post(
            f"/api/v1/workflows/{wf1_id}/revisions/{rev1_id}/promote",
            json={"expected_active_revision_id": None, "execution_id": rev1_exec["id"]},
        ).status_code
        == 422
    )
    assert client.post(f"/api/v1/workflows/{wf1_id}/revisions/{rev1_id}/restore").status_code == 422
    assert (
        client.post(
            f"/api/v1/workflows/{wf1_id}/revisions/{rev1_id}/restore",
            json={"expected_active_revision_id": None},
        ).status_code
        == 422
    )

    # Null revision_id evidence -> 412
    assert (
        client.post(
            f"/api/v1/workflows/{wf1_id}/revisions/{rev2_id}/promote",
            json={"expected_active_revision_id": rev2_id, "execution_id": null_rev_exec["id"]},
        ).status_code
        == 412
    )
    # Mismatched revision_id evidence -> 412
    assert (
        client.post(
            f"/api/v1/workflows/{wf1_id}/revisions/{rev2_id}/promote",
            json={"expected_active_revision_id": rev2_id, "execution_id": rev1_exec["id"]},
        ).status_code
        == 412
    )
    # Wrong workflow_id evidence -> 412
    assert (
        client.post(
            f"/api/v1/workflows/{wf1_id}/revisions/{rev2_id}/promote",
            json={"expected_active_revision_id": rev2_id, "execution_id": other_wf_exec["id"]},
        ).status_code
        == 412
    )

    # Valid exact-revision trusted evidence promotes rev1 while active is rev2
    ok_promote = client.post(
        f"/api/v1/workflows/{wf1_id}/revisions/{rev1_id}/promote",
        json={"expected_active_revision_id": rev2_id, "execution_id": rev1_exec["id"]},
    )
    assert ok_promote.status_code == 200
    assert ok_promote.json()["is_verified"] is True

    # Stale restore rejected with 409
    assert (
        client.post(
            f"/api/v1/workflows/{wf1_id}/revisions/{rev1_id}/restore",
            json={"expected_active_revision_id": rev2_id},
        ).status_code
        == 409
    )

    # Concurrent restore race on file-backed SQLite: exactly 1 succeeds, 1 gets RevisionConflictError
    race_db = tmp_path / "concurrent_restore.db"
    race_engine = create_engine(
        f"sqlite:///{race_db.as_posix()}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=race_engine)
    RaceSession = sessionmaker(bind=race_engine)

    with RaceSession() as seed:
        svc = WorkflowService(seed)
        wf_obj = svc.create_workflow(
            WorkflowCreate(name="Race WF", nodes=[{"id": "n1"}], edges=[]),
            creator_id="race-owner",
        )
        r1_id = wf_obj.active_revision_id
        ex_obj = svc.create_execution(
            WorkflowExecutionCreate(
                workflow_id=wf_obj.id,
                revision_id=r1_id,
                status="COMPLETED",
            ),
            trusted_runner=True,
        )
        svc.promote_revision(
            wf_obj.id,
            r1_id,
            expected_active_revision_id=r1_id,
            execution_id=ex_obj.id,
        )
        race_wf_id = wf_obj.id

    def _race_restore(_idx: int):
        with RaceSession() as sess:
            try:
                rev = WorkflowService(sess).restore_revision(
                    race_wf_id,
                    r1_id,
                    modifier_id="race-owner",
                    expected_active_revision_id=r1_id,
                )
                return ("ok", rev.id)
            except RevisionConflictError:
                return ("conflict", None)

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(_race_restore, range(2)))
    race_engine.dispose()

    assert sum(1 for tag, _ in outcomes if tag == "ok") == 1
    assert sum(1 for tag, _ in outcomes if tag == "conflict") == 1


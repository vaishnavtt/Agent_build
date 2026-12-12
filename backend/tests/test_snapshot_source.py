"""Tests for the Member 1 production SnapshotSource adapter (Member 6 contract)."""

import json

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from app.database.base import Base
from app.models.workflow import WorkflowRevisionModel
from app.schemas.workflow import WorkflowCreate
from app.services.recovery_persistence import M1SnapshotSource
from app.services.repair.recovery_contracts import RevisionConflict
from app.services.repair.service import WorkflowSnapshot
from app.services.workflow_service import WorkflowService, canonical_graph_digest
from tests.conftest import make_test_principal


def _setup_file_db(tmp_path, name: str = "snapshots.db"):
    db_file = tmp_path / name
    db_url = f"sqlite:///{db_file.as_posix()}"
    engine = create_engine(db_url, connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SessionFactory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    return db_url, engine, SessionFactory


def _create_workflow(SessionFactory, owner_id: str, name: str):
    with SessionFactory() as db:
        wf = WorkflowService(db).create_workflow(
            WorkflowCreate(name=name, nodes=[{"id": "n1", "type": "Input"}], edges=[]),
            creator_id=owner_id,
        )
        return wf.id, wf.active_revision_id


def test_snapshot_source_persists_identity_and_digest_parity(tmp_path):
    db_url, engine, SessionFactory = _setup_file_db(tmp_path, "persist.db")
    owner = make_test_principal("snap-owner")
    wf_id, rev_id = _create_workflow(SessionFactory, owner.principal_id, "Snap WF")

    source = M1SnapshotSource(SessionFactory, principal=owner)
    snapshot = source.save_snapshot(wf_id, rev_id)
    assert isinstance(snapshot, WorkflowSnapshot)
    assert snapshot.workflow_id == wf_id and snapshot.revision_id == rev_id

    graph = json.loads(snapshot.graph_json)
    with SessionFactory() as db:
        rev = WorkflowService(db).get_revision(wf_id, rev_id)
        assert graph == rev.snapshot
        assert canonical_graph_digest(graph) == rev.graph_digest
    engine.dispose()


def test_snapshot_source_readback_after_database_restart(tmp_path):
    db_url, engine, SessionFactory = _setup_file_db(tmp_path, "restart.db")
    owner = make_test_principal("snap-owner")
    wf_id, rev_id = _create_workflow(SessionFactory, owner.principal_id, "Restart WF")
    before = M1SnapshotSource(SessionFactory, principal=owner).save_snapshot(wf_id, rev_id)
    engine.dispose()

    eng2 = create_engine(db_url, connect_args={"check_same_thread": False})
    Session2 = sessionmaker(autocommit=False, autoflush=False, bind=eng2)
    after = M1SnapshotSource(Session2, principal=owner).save_snapshot(wf_id, rev_id)
    assert after == before
    eng2.dispose()


def test_snapshot_source_denies_cross_user_access(tmp_path):
    _url, engine, SessionFactory = _setup_file_db(tmp_path, "deny.db")
    owner = make_test_principal("snap-owner")
    other_owner = make_test_principal("snap-other")
    wf_id, rev_id = _create_workflow(SessionFactory, other_owner.principal_id, "Other WF")

    source = M1SnapshotSource(SessionFactory, principal=owner)
    with pytest.raises(PermissionError):
        source.save_snapshot(wf_id, rev_id)

    # The owning principal and the internal service context still succeed.
    assert M1SnapshotSource(SessionFactory, principal=other_owner).save_snapshot(wf_id, rev_id) is not None
    assert M1SnapshotSource(SessionFactory).save_snapshot(wf_id, rev_id) is not None
    engine.dispose()


def test_snapshot_source_rejects_workflow_revision_mismatch_and_unknown_ids(tmp_path):
    _url, engine, SessionFactory = _setup_file_db(tmp_path, "mismatch.db")
    owner = make_test_principal("snap-owner")
    wf_a, rev_a = _create_workflow(SessionFactory, owner.principal_id, "WF A")
    wf_b, rev_b = _create_workflow(SessionFactory, owner.principal_id, "WF B")

    source = M1SnapshotSource(SessionFactory, principal=owner)
    # Revision of another workflow requested under the wrong workflow id.
    with pytest.raises(RevisionConflict):
        source.save_snapshot(wf_a, rev_b)
    # Unknown workflow and unknown revision yield None (unavailable snapshot).
    assert source.save_snapshot("00000000-0000-0000-0000-000000000000", rev_a) is None
    assert source.save_snapshot(wf_a, "00000000-0000-0000-0000-000000000000") is None
    assert source.save_snapshot(wf_b, rev_b) is not None
    engine.dispose()


def test_snapshot_source_rejects_graph_digest_and_identity_mismatch(tmp_path):
    _url, engine, SessionFactory = _setup_file_db(tmp_path, "digest.db")
    owner = make_test_principal("snap-owner")
    wf_id, rev_id = _create_workflow(SessionFactory, owner.principal_id, "Digest WF")
    source = M1SnapshotSource(SessionFactory, principal=owner)

    with SessionFactory() as db:
        rev = db.query(WorkflowRevisionModel).filter_by(id=rev_id).one()
        original_digest = rev.graph_digest
        original_snapshot = json.loads(json.dumps(rev.snapshot))
        rev.graph_digest = "0" * 64
        db.commit()
    with pytest.raises(RevisionConflict):
        source.save_snapshot(wf_id, rev_id)

    with SessionFactory() as db:
        rev = db.query(WorkflowRevisionModel).filter_by(id=rev_id).one()
        rev.graph_digest = original_digest
        snapshot_dict = dict(rev.snapshot)
        snapshot_dict["metadata"] = {"id": "00000000-0000-0000-0000-000000000000"}
        rev.snapshot = snapshot_dict
        db.commit()
    with pytest.raises(RevisionConflict):
        source.save_snapshot(wf_id, rev_id)

    with SessionFactory() as db:
        rev = db.query(WorkflowRevisionModel).filter_by(id=rev_id).one()
        rev.snapshot = original_snapshot
        db.commit()
    assert source.save_snapshot(wf_id, rev_id) is not None
    engine.dispose()


def test_snapshot_source_duplicate_calls_are_idempotent_immutable_copies(tmp_path):
    _url, engine, SessionFactory = _setup_file_db(tmp_path, "dup.db")
    owner = make_test_principal("snap-owner")
    wf_id, rev_id = _create_workflow(SessionFactory, owner.principal_id, "Dup WF")
    source = M1SnapshotSource(SessionFactory, principal=owner)

    with SessionFactory() as db:
        before_count = db.query(WorkflowRevisionModel).filter_by(workflow_id=wf_id).count()
        before_row = db.query(WorkflowRevisionModel).filter_by(id=rev_id).one()
        before_number = before_row.revision_number

    first = source.save_snapshot(wf_id, rev_id)
    second = source.save_snapshot(wf_id, rev_id)
    assert first == second and first is not second

    with SessionFactory() as db:
        after_count = db.query(WorkflowRevisionModel).filter_by(workflow_id=wf_id).count()
        after_row = db.query(WorkflowRevisionModel).filter_by(id=rev_id).one()
        assert after_count == before_count
        assert after_row.revision_number == before_number
        assert after_row.snapshot == before_row.snapshot
        assert after_row.graph_digest == before_row.graph_digest
    engine.dispose()


def test_snapshot_source_requires_no_schema_change_and_keeps_single_migration_head(tmp_path):
    db_file = tmp_path / "snap_mig.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", db_url)

    command.upgrade(cfg, "head")
    eng = create_engine(db_url)
    with eng.connect() as conn:
        head = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
        assert head == "008_recovery_verification_bindings"
    cols = {c["name"] for c in inspect(eng).get_columns("workflow_revisions")}
    assert {
        "id",
        "workflow_id",
        "revision_number",
        "snapshot",
        "graph_digest",
        "requirements_baseline",
        "is_candidate",
        "is_verified",
        "is_active",
    }.issubset(cols)
    eng.dispose()

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from app.database.session import init_db
from app.models.workflow import (
    WorkflowExecutionModel,
    WorkflowModel,
    WorkflowRevisionModel,
)


def test_sqlite_foreign_key_enforcement_and_cascade(db_session):
    """Verify PRAGMA foreign_keys=ON rejects orphan inserts and cascades workflow deletes."""
    fk_status = db_session.execute(text("PRAGMA foreign_keys")).scalar()
    assert fk_status == 1

    orphan_exec = WorkflowExecutionModel(
        workflow_id="missing-workflow-id",
        status="pending",
    )
    db_session.add(orphan_exec)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    wf = WorkflowModel(name="Cascade Test", nodes=[], edges=[], configuration={}, tags=[])
    db_session.add(wf)
    db_session.flush()

    rev = WorkflowRevisionModel(
        workflow_id=wf.id,
        revision_number=1,
        version="1.0.0",
        snapshot={"nodes": [], "edges": []},
    )
    db_session.add(rev)
    db_session.flush()

    exec_rec = WorkflowExecutionModel(
        workflow_id=wf.id,
        revision_id=rev.id,
        status="completed",
    )
    db_session.add(exec_rec)
    db_session.commit()

    db_session.delete(wf)
    db_session.commit()

    assert db_session.query(WorkflowRevisionModel).filter_by(workflow_id=wf.id).count() == 0
    assert db_session.query(WorkflowExecutionModel).filter_by(workflow_id=wf.id).count() == 0


def test_duplicate_revision_number_rejected(db_session):
    """Verify unique (workflow_id, revision_number) constraint is enforced by SQLite."""
    wf = WorkflowModel(name="Unique Rev Test", nodes=[], edges=[], configuration={}, tags=[])
    db_session.add(wf)
    db_session.flush()

    rev1 = WorkflowRevisionModel(
        workflow_id=wf.id,
        revision_number=1,
        version="1.0.0",
        snapshot={"nodes": [], "edges": []},
    )
    db_session.add(rev1)
    db_session.commit()

    rev_dup = WorkflowRevisionModel(
        workflow_id=wf.id,
        revision_number=1,
        version="1.0.1",
        snapshot={"nodes": [], "edges": []},
    )
    db_session.add(rev_dup)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_init_db_fails_closed_when_migration_fails_for_persistent_db(tmp_path, monkeypatch):
    """Verify init_db never silently falls back to create_all on persistent DB failure."""
    db_file = tmp_path / "fail closed.db"
    target_engine = create_engine(f"sqlite:///{db_file.as_posix()}")

    def boom(*args, **kwargs):
        raise RuntimeError("simulated alembic failure")

    monkeypatch.setattr("app.database.migration_runner.run_migrations", boom)

    with pytest.raises(RuntimeError, match="simulated alembic failure"):
        init_db(target_engine)

    # Ensure create_all was NOT used as a fallback
    with target_engine.connect() as conn:
        tables = conn.execute(
            text("SELECT name FROM sqlite_master WHERE type='table' AND name='workflows'")
        ).fetchall()
        assert tables == []
    target_engine.dispose()


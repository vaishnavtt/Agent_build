import os
import sqlite3
import pytest
from pathlib import Path
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from app.core import config as app_config
from app.core.config import BACKEND_DIR, PROJECT_ROOT, Settings, resolve_database_url
from app.database.migration_runner import get_alembic_config, run_migrations
from app.database.session import DATABASE_URL as RUNTIME_DATABASE_URL, engine as runtime_engine, init_db


def test_fresh_database_migration_to_head(tmp_path):
    """Verify that running migrations on a brand new database creates all required tables and indexes."""
    db_file = tmp_path / "fresh_test.db"
    db_url = f"sqlite:///{db_file.as_posix()}"

    # Run migration up to head
    run_migrations(target_url=db_url)

    engine = create_engine(db_url)
    inspector = inspect(engine)
    tables = inspector.get_table_names()

    # All 4 core tables plus alembic_version must exist
    assert "workflows" in tables
    assert "workflow_executions" in tables
    assert "workflow_revisions" in tables
    assert "workflow_recoveries" in tables
    assert "alembic_version" in tables

    # Verify workflows columns
    wf_cols = {c["name"] for c in inspector.get_columns("workflows")}
    assert {"id", "name", "status", "version", "is_active", "owner_id", "active_revision_id", "current_revision_number"}.issubset(wf_cols)

    # Verify workflow_executions columns
    exec_cols = {c["name"] for c in inspector.get_columns("workflow_executions")}
    assert {"id", "workflow_id", "status", "input_data", "output_data", "revision_id", "node_logs", "token_usage", "ai_provider", "ai_model", "estimated_cost"}.issubset(exec_cols)

    # Verify workflow_revisions columns
    rev_cols = {c["name"] for c in inspector.get_columns("workflow_revisions")}
    assert {"id", "workflow_id", "revision_number", "version", "snapshot", "is_active", "is_verified", "created_at"}.issubset(rev_cols)

    # Verify workflow_recoveries columns
    rec_cols = {c["name"] for c in inspector.get_columns("workflow_recoveries")}
    assert {"id", "workflow_id", "attempt_number", "status", "idempotency_key", "reserved_at", "completed_at"}.issubset(rec_cols)

    engine.dispose()


def test_migration_idempotence(tmp_path):
    """Verify that running migrations twice consecutively causes no errors and produces the same schema."""
    db_file = tmp_path / "idempotence_test.db"
    db_url = f"sqlite:///{db_file.as_posix()}"

    # First migration run
    run_migrations(target_url=db_url)

    # Second migration run immediately after
    run_migrations(target_url=db_url)

    engine = create_engine(db_url)
    inspector = inspect(engine)
    tables = inspector.get_table_names()
    assert "workflows" in tables
    assert "workflow_revisions" in tables
    engine.dispose()


def test_legacy_data_preservation_and_orphan_handling(tmp_path):
    """Verify that legacy workflows are preserved, initial revisions are backfilled, and orphaned executions are safely archived."""
    db_file = tmp_path / "legacy_test.db"
    conn = sqlite3.connect(str(db_file))
    cursor = conn.cursor()

    # Create pre-migration legacy tables
    cursor.execute("""
        CREATE TABLE workflows (
            id VARCHAR(36) PRIMARY KEY,
            name VARCHAR(120) NOT NULL,
            description TEXT,
            status VARCHAR(30) DEFAULT 'active',
            version VARCHAR(20) DEFAULT '1.0.0',
            is_active BOOLEAN DEFAULT 1,
            nodes JSON NOT NULL,
            edges JSON NOT NULL,
            configuration JSON NOT NULL,
            tags JSON NOT NULL,
            created_at TIMESTAMP NOT NULL,
            updated_at TIMESTAMP NOT NULL
        )
    """)

    cursor.execute("""
        CREATE TABLE workflow_executions (
            id VARCHAR(36) PRIMARY KEY,
            workflow_id VARCHAR(36) NOT NULL,
            status VARCHAR(30) DEFAULT 'pending',
            input_data JSON,
            output_data JSON,
            started_at TIMESTAMP NOT NULL
        )
    """)

    # Insert legacy workflow
    cursor.execute("""
        INSERT INTO workflows (id, name, description, status, version, is_active, nodes, edges, configuration, tags, created_at, updated_at)
        VALUES ('legacy-wf-1', 'Legacy Pipeline', 'A legacy workflow before revisions', 'active', '1.0.0', 1, '[]', '[]', '{}', '[]', '2026-01-01 00:00:00', '2026-01-01 00:00:00')
    """)

    # Insert valid execution for legacy workflow
    cursor.execute("""
        INSERT INTO workflow_executions (id, workflow_id, status, input_data, output_data, started_at)
        VALUES ('exec-1', 'legacy-wf-1', 'completed', '{"input": "test"}', '{"out": "ok"}', '2026-01-01 00:01:00')
    """)

    # Insert orphaned execution (workflow_id does not exist)
    cursor.execute("""
        INSERT INTO workflow_executions (id, workflow_id, status, input_data, output_data, started_at)
        VALUES ('orphan-exec-99', 'deleted-wf-404', 'failed', '{"error": "lost parent"}', NULL, '2026-01-01 00:02:00')
    """)

    conn.commit()
    conn.close()

    # Run migrations on the legacy database
    db_url = f"sqlite:///{db_file.as_posix()}"
    run_migrations(target_url=db_url)

    # Inspect results
    engine = create_engine(db_url)
    with engine.connect() as connection:
        # Verify legacy workflow still exists without fabricating synthetic revisions
        legacy_wf = connection.execute(
            text("SELECT id, name, owner_id, active_revision_id, current_revision_number FROM workflows WHERE id = 'legacy-wf-1'")
        ).fetchone()
        assert legacy_wf is not None
        assert legacy_wf.name == "Legacy Pipeline"
        assert legacy_wf.owner_id == "default-owner"
        assert legacy_wf.active_revision_id is None
        assert legacy_wf.current_revision_number == 1

        # Verify no synthetic historical revisions remain active or verified, and no execution link was invented
        verified_or_active_cnt = connection.execute(
            text(
                "SELECT COUNT(*) FROM workflow_revisions "
                "WHERE workflow_id = 'legacy-wf-1' AND (is_verified = 1 OR is_active = 1)"
            )
        ).scalar()
        assert verified_or_active_cnt == 0

        exec_row = connection.execute(
            text("SELECT id, workflow_id, revision_id, status FROM workflow_executions WHERE id = 'exec-1'")
        ).fetchone()
        assert exec_row is not None
        assert exec_row.revision_id is None
        assert exec_row.status == "completed"

        # Verify orphaned execution was not deleted, but preserved in archive container
        orphan_rec = connection.execute(
            text("SELECT id, workflow_id, status FROM workflow_executions WHERE id = 'orphan-exec-99'")
        ).fetchone()
        assert orphan_rec is not None
        assert orphan_rec.status == "failed"
        assert orphan_rec.workflow_id == "orphan-archive-workflow"

    engine.dispose()


def test_windows_paths_with_spaces_and_encodings(tmp_path):
    """Verify Windows absolute paths with spaces, backslashes, %3A/%20 encodings, and 4-slash URLs work with Alembic."""
    spaced_dir = tmp_path / "Dir With Spaces" / "Sub Folder"
    spaced_dir.mkdir(parents=True, exist_ok=True)
    db_file = spaced_dir / "agent forge.db"
    expected_posix = db_file.resolve().as_posix()

    raw_urls = [
        f"sqlite:///{expected_posix}",
        f"sqlite:///{str(db_file.resolve())}",
        f"sqlite:///{expected_posix.replace(':', '%3A').replace(' ', '%20')}",
        f"sqlite:////{expected_posix}",
    ]

    for raw_url in raw_urls:
        resolved = resolve_database_url(raw_url)
        assert make_url(resolved).database == expected_posix

        cfg = get_alembic_config(target_url=raw_url)
        assert make_url(cfg.get_main_option("sqlalchemy.url")).database == expected_posix
        assert make_url(cfg.attributes["sqlalchemy_url"]).database == expected_posix

    # Verify init_db works on an engine whose str(url) contains C%3A and spaces
    engine_url = f"sqlite:///{expected_posix}"
    test_eng = create_engine(engine_url)
    assert "%" in str(test_eng.url) or " " in str(test_eng.url)
    init_db(target_engine=test_eng)

    inspector = inspect(test_eng)
    assert {"workflows", "workflow_executions", "workflow_revisions", "workflow_recoveries", "alembic_version"}.issubset(
        set(inspector.get_table_names())
    )
    test_eng.dispose()


def test_relative_and_absolute_paths_resolve_consistently(tmp_path, monkeypatch):
    """Verify relative and absolute SQLite URLs resolve consistently regardless of working directory."""
    rel_url = "sqlite:///./agentforge.db"

    # Settings resolution must be identical from repo root, backend/, or any temp dir
    monkeypatch.chdir(PROJECT_ROOT)
    from_root = Settings(DATABASE_URL=rel_url).DATABASE_URL

    monkeypatch.chdir(BACKEND_DIR)
    from_backend = Settings(DATABASE_URL=rel_url).DATABASE_URL

    monkeypatch.chdir(tmp_path)
    from_tmp = Settings(DATABASE_URL=rel_url).DATABASE_URL

    expected_db = (PROJECT_ROOT / "agentforge.db").resolve().as_posix()
    assert make_url(from_root).database == expected_db
    assert make_url(from_backend).database == expected_db
    assert make_url(from_tmp).database == expected_db

    # Explicit relative target passed from a temp CWD must migrate the CWD file matching create_engine
    local_dir = tmp_path / "spaced dir"
    local_dir.mkdir(parents=True, exist_ok=True)
    local_rel_url = "sqlite:///./spaced dir/local.db"
    local_engine = create_engine(local_rel_url)
    init_db(target_engine=local_engine)

    expected_local = (tmp_path / "spaced dir" / "local.db").resolve()
    assert expected_local.exists()
    assert "workflows" in inspect(local_engine).get_table_names()
    local_engine.dispose()


def test_alembic_and_runtime_use_same_database_file(tmp_path, monkeypatch):
    """Verify Alembic CLI configs (root and backend) and runtime session engine target the exact same DB file."""
    runtime_db_path = Path(make_url(RUNTIME_DATABASE_URL).database).resolve()
    engine_db_path = Path(runtime_engine.url.database).resolve()
    assert runtime_db_path == engine_db_path

    # Check both from PROJECT_ROOT and BACKEND_DIR
    for cwd in (PROJECT_ROOT, BACKEND_DIR):
        monkeypatch.chdir(cwd)
        alembic_cfg = get_alembic_config()
        attr_db = Path(make_url(alembic_cfg.attributes["sqlalchemy_url"]).database).resolve()
        opt_db = Path(make_url(alembic_cfg.get_main_option("sqlalchemy.url")).database).resolve()
        assert attr_db == runtime_db_path
        assert opt_db == runtime_db_path

    # Verify root alembic.ini does not override with dummy driver:// URL
    root_cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    assert root_cfg.get_main_option("sqlalchemy.url") is None
    assert Path(root_cfg.get_main_option("script_location")).resolve() == (BACKEND_DIR / "alembic").resolve()


def test_init_db_preserves_historical_records_in_spaced_windows_path(tmp_path):
    """Verify init_db runs Alembic and preserves historical data in a Windows path with spaces."""
    db_dir = tmp_path / "Historical DB Folder"
    db_dir.mkdir(parents=True, exist_ok=True)
    db_file = db_dir / "historical.db"

    conn = sqlite3.connect(str(db_file))
    conn.execute(
        """
        CREATE TABLE workflows (
            id VARCHAR(36) PRIMARY KEY,
            name VARCHAR(120) NOT NULL,
            description TEXT,
            status VARCHAR(30) DEFAULT 'active',
            version VARCHAR(20) DEFAULT '1.0.0',
            is_active BOOLEAN DEFAULT 1,
            nodes JSON NOT NULL,
            edges JSON NOT NULL,
            configuration JSON NOT NULL,
            tags JSON NOT NULL,
            created_at TIMESTAMP NOT NULL,
            updated_at TIMESTAMP NOT NULL
        )
        """
    )
    conn.execute(
        """
        INSERT INTO workflows (id, name, description, status, version, is_active, nodes, edges, configuration, tags, created_at, updated_at)
        VALUES ('hist-1', 'Historical Flow', 'Keep me', 'active', '1.0.0', 1, '[]', '[]', '{}', '[]', '2026-11-22 10:00:00', '2026-11-22 10:00:00')
        """
    )
    conn.commit()
    conn.close()

    eng = create_engine(f"sqlite:///{db_file.resolve().as_posix()}")
    init_db(target_engine=eng)

    with eng.connect() as conn_check:
        row = conn_check.execute(
            text(
                "SELECT id, name, description, status, version, created_at, updated_at, active_revision_id "
                "FROM workflows WHERE id = 'hist-1'"
            )
        ).fetchone()
        assert row is not None
        assert row.name == "Historical Flow"
        assert row.description == "Keep me"
        assert row.status == "active"
        assert row.version == "1.0.0"
        assert str(row.created_at).startswith("2026-11-22 10:00:00")
        assert str(row.updated_at).startswith("2026-11-22 10:00:00")
        assert row.active_revision_id is None

        verified_or_active_cnt = conn_check.execute(
            text(
                "SELECT COUNT(*) FROM workflow_revisions "
                "WHERE workflow_id = 'hist-1' AND (is_verified = 1 OR is_active = 1)"
            )
        ).scalar()
        assert verified_or_active_cnt == 0
    eng.dispose()


def test_init_db_does_not_fallback_to_create_all_on_migration_failure(tmp_path, monkeypatch):
    """Verify that migration failures propagate from init_db without falling back to Base.metadata.create_all."""
    db_dir = tmp_path / "Fail Test Dir"
    db_dir.mkdir(parents=True, exist_ok=True)
    db_file = db_dir / "fail.db"
    eng = create_engine(f"sqlite:///{db_file.resolve().as_posix()}")

    def _boom(*args, **kwargs):
        raise RuntimeError("Simulated Alembic migration failure")

    monkeypatch.setattr("app.database.migration_runner.command.upgrade", _boom)

    with pytest.raises(RuntimeError, match="Simulated Alembic migration failure"):
        init_db(target_engine=eng)

    # Confirm Base.metadata.create_all was NOT invoked as a fallback
    assert inspect(eng).get_table_names() == []
    eng.dispose()


def test_alembic_cli_relative_ini_url_runs_real_env_py_with_spaced_paths(tmp_path, monkeypatch):
    """Run an actual Alembic migration through real env.py using a relative spaced SQLite URL."""
    temp_project = tmp_path / "Temp Project With Spaces"
    temp_backend = temp_project / "backend"
    temp_db_dir = temp_project / "DB Folder With Spaces"
    other_cwd = tmp_path / "Other Working Dir"
    temp_backend.mkdir(parents=True, exist_ok=True)
    temp_db_dir.mkdir(parents=True, exist_ok=True)
    other_cwd.mkdir(parents=True, exist_ok=True)

    temp_ini = temp_backend / "alembic.ini"
    alembic_scripts = (BACKEND_DIR / "alembic").resolve().as_posix()
    base_ini_text = (BACKEND_DIR / "alembic.ini").read_text(encoding="utf-8")
    updated_ini_text = base_ini_text.replace(
        "script_location = %(here)s/alembic",
        f"script_location = {alembic_scripts}\nsqlalchemy.url = sqlite:///./DB Folder With Spaces/cli_migrated.db",
    )
    temp_ini.write_text(updated_ini_text, encoding="utf-8")

    monkeypatch.setattr(app_config, "PROJECT_ROOT", temp_project)
    monkeypatch.chdir(other_cwd)

    command.upgrade(Config(str(temp_ini)), "head")

    expected_db = (temp_db_dir / "cli_migrated.db").resolve()
    assert expected_db.exists()

    # Verify exact database received the full schema via real env.py
    eng = create_engine(f"sqlite:///{expected_db.as_posix()}")
    tables = set(inspect(eng).get_table_names())
    assert {"workflows", "workflow_executions", "workflow_revisions", "workflow_recoveries", "alembic_version"}.issubset(
        tables
    )
    with eng.connect() as conn:
        ver = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
        assert ver == "009_baseline_authoritative_binding"
    eng.dispose()

    # Verify no unexpected database files were created in other_cwd or temp_backend
    assert not list(other_cwd.rglob("*.db"))
    assert not list(temp_backend.rglob("*.db"))


def test_migration_003_from_002_legacy_payloads_statuses_fks_and_parity(tmp_path):
    """Upgrade a populated 002 database to 003 and verify payload backfill, status normalization, FKs, and schema parity."""
    from alembic.config import Config as AlembicConfig
    from sqlalchemy.exc import IntegrityError

    # 1. Build a populated 002-stamped DB matching legacy agentforge.db defects (no exec FKs, legacy payload columns)
    upgraded_file = tmp_path / "upgraded_002_to_003.db"
    upgraded_url = f"sqlite:///{upgraded_file.resolve().as_posix()}"
    conn = sqlite3.connect(str(upgraded_file))
    conn.executescript(
        """
        CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY);
        INSERT INTO alembic_version (version_num) VALUES ('002_revisions_recovery_and_telemetry');

        CREATE TABLE workflows (
            id VARCHAR(36) PRIMARY KEY,
            name VARCHAR(120) NOT NULL,
            description TEXT,
            version VARCHAR(20) NOT NULL,
            is_active BOOLEAN NOT NULL,
            nodes JSON NOT NULL,
            edges JSON NOT NULL,
            configuration JSON NOT NULL,
            tags JSON NOT NULL,
            created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL,
            workflow_json JSON,
            status VARCHAR(30) DEFAULT 'active' NOT NULL,
            owner_id VARCHAR(100) DEFAULT 'default-owner' NOT NULL,
            active_revision_id VARCHAR(36),
            current_revision_number INTEGER DEFAULT 1 NOT NULL
        );

        CREATE TABLE workflow_revisions (
            id VARCHAR(36) PRIMARY KEY,
            workflow_id VARCHAR(36) NOT NULL,
            revision_number INTEGER NOT NULL,
            version VARCHAR(20) DEFAULT '1.0.0' NOT NULL,
            snapshot JSON NOT NULL,
            change_summary TEXT,
            created_by VARCHAR(100) DEFAULT 'default-owner' NOT NULL,
            is_active BOOLEAN DEFAULT 0 NOT NULL,
            is_verified BOOLEAN DEFAULT 0 NOT NULL,
            last_execution_id VARCHAR(36),
            created_at DATETIME NOT NULL,
            FOREIGN KEY(workflow_id) REFERENCES workflows(id) ON DELETE CASCADE
        );
        CREATE INDEX ix_revisions_workflow_num ON workflow_revisions (workflow_id, revision_number);

        CREATE TABLE workflow_executions (
            id VARCHAR(36) PRIMARY KEY,
            workflow_id VARCHAR(36) NOT NULL,
            status VARCHAR(30) NOT NULL,
            input_payload JSON,
            output_result JSON,
            error_message TEXT,
            repair_attempts INTEGER NOT NULL,
            started_at DATETIME NOT NULL,
            completed_at DATETIME,
            input_data JSON,
            output_data JSON,
            execution_duration FLOAT,
            revision_id VARCHAR(36),
            node_logs JSON,
            token_usage JSON,
            ai_provider VARCHAR(50),
            ai_model VARCHAR(100),
            estimated_cost FLOAT,
            reliability_report JSON,
            repair_report JSON
        );

        CREATE TABLE workflow_recoveries (
            id VARCHAR(36) PRIMARY KEY,
            workflow_id VARCHAR(36) NOT NULL,
            revision_id VARCHAR(36),
            execution_id VARCHAR(36),
            attempt_number INTEGER DEFAULT 1 NOT NULL,
            status VARCHAR(30) DEFAULT 'reserved' NOT NULL,
            idempotency_key VARCHAR(100),
            error_context JSON,
            proposed_patch JSON,
            reserved_at DATETIME NOT NULL,
            completed_at DATETIME,
            promoted_at DATETIME,
            rolled_back_at DATETIME,
            FOREIGN KEY(workflow_id) REFERENCES workflows(id) ON DELETE CASCADE,
            FOREIGN KEY(revision_id) REFERENCES workflow_revisions(id) ON DELETE SET NULL,
            FOREIGN KEY(execution_id) REFERENCES workflow_executions(id) ON DELETE SET NULL
        );

        -- Legacy inactive workflow with status='active' and NULL active_revision_id
        INSERT INTO workflows VALUES (
            'wf-legacy', 'Legacy Flow', 'Desc', '1.0.0', 0, '[]', '[]', '{}', '[]',
            '2026-11-22 10:00:00', '2026-11-22 10:05:00', NULL, 'active', 'default-owner', NULL, 1
        );

        -- Execution with legacy input_payload/output_result, SQL NULL vs JSON 'null', COMPLETED status
        INSERT INTO workflow_executions (
            id, workflow_id, status, input_payload, output_result, repair_attempts, started_at, completed_at, input_data, output_data
        ) VALUES (
            'exec-legacy-1', 'wf-legacy', 'COMPLETED', '{"ticket": "T-1"}', 'null', 0,
            '2026-11-22 10:01:00', '2026-11-22 10:02:00', NULL, NULL
        );

        -- Execution with unknown status & SQL NULL payloads
        INSERT INTO workflow_executions (
            id, workflow_id, status, input_payload, output_result, repair_attempts, started_at, input_data, output_data
        ) VALUES (
            'exec-unknown', 'wf-legacy', 'LEGACY_CUSTOM_STATE', NULL, NULL, 0,
            '2026-11-22 10:03:00', NULL, NULL
        );
        """
    )
    conn.commit()
    conn.close()

    run_migrations(target_url=upgraded_url)

    # 2. Fresh DB 001 -> 002 -> 003 for schema parity
    fresh_file = tmp_path / "fresh_003.db"
    fresh_url = f"sqlite:///{fresh_file.resolve().as_posix()}"
    run_migrations(target_url=fresh_url)

    up_eng = create_engine(upgraded_url)
    fr_eng = create_engine(fresh_url)

    with up_eng.connect() as c:
        c.exec_driver_sql("PRAGMA foreign_keys=ON")
        assert c.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []

        # Legacy workflow state preserved verbatim
        wf = c.execute(text("SELECT is_active, status, active_revision_id FROM workflows WHERE id = 'wf-legacy'")).fetchone()
        assert wf.is_active == 0
        assert wf.status == "active"
        assert wf.active_revision_id is None

        # Payload backfill & SQL NULL vs JSON 'null' fidelity
        ex1 = c.execute(text("SELECT status, input_data, output_data, started_at FROM workflow_executions WHERE id = 'exec-legacy-1'")).fetchone()
        assert ex1.status == "completed"
        assert ex1.input_data == '{"ticket": "T-1"}'
        assert ex1.output_data == "null"
        assert str(ex1.started_at).startswith("2026-11-22 10:01:00")

        ex_unk = c.execute(text("SELECT status, input_data, output_data FROM workflow_executions WHERE id = 'exec-unknown'")).fetchone()
        assert ex_unk.status == "LEGACY_CUSTOM_STATE"
        assert ex_unk.input_data is None
        assert ex_unk.output_data is None

        # Foreign key enforcement active after rebuild
        with pytest.raises(IntegrityError):
            c.execute(
                text(
                    "INSERT INTO workflow_executions (id, workflow_id, status, repair_attempts, started_at) "
                    "VALUES ('bad-orphan', 'no-such-wf', 'pending', 0, '2026-12-09 00:00:00')"
                )
            )
            c.commit()
        c.rollback()

    # Schema parity: foreign keys and unique constraints match
    up_insp = inspect(up_eng)
    fr_insp = inspect(fr_eng)
    assert {"workflows", "workflow_executions", "workflow_revisions", "workflow_recoveries", "orphaned_workflow_executions", "orphaned_workflow_recoveries"}.issubset(
        set(up_insp.get_table_names())
    )
    up_fks = {fk["referred_table"] for fk in up_insp.get_foreign_keys("workflow_executions")}
    fr_fks = {fk["referred_table"] for fk in fr_insp.get_foreign_keys("workflow_executions")}
    assert up_fks == fr_fks == {"workflows", "workflow_revisions"}

    up_uqs = {tuple(uq["column_names"]) for uq in up_insp.get_unique_constraints("workflow_revisions")}
    fr_uqs = {tuple(uq["column_names"]) for uq in fr_insp.get_unique_constraints("workflow_revisions")}
    assert ("workflow_id", "revision_number") in up_uqs
    assert ("workflow_id", "revision_number") in fr_uqs

    up_eng.dispose()
    fr_eng.dispose()


def test_migration_003_orphan_archival_preserves_recovery_links(tmp_path):
    """Verify orphaned executions archive with original workflow_id and workflow_recoveries.archived_execution_id stays linked."""
    db_file = tmp_path / "orphan_recovery.db"
    db_url = f"sqlite:///{db_file.resolve().as_posix()}"

    # Upgrade to 002 first
    cfg = get_alembic_config(target_url=db_url)
    command.upgrade(cfg, "002_revisions_recovery_and_telemetry")

    # Insert valid parent workflow + orphaned execution (simulating pre-FK legacy state) + recovery
    raw_conn = sqlite3.connect(str(db_file))
    raw_conn.execute("PRAGMA foreign_keys=OFF")
    raw_conn.execute(
        "INSERT INTO workflows (id, name, status, version, is_active, owner_id, nodes, edges, configuration, tags, created_at, updated_at) "
        "VALUES ('wf-valid', 'Valid WF', 'active', '1.0.0', 1, 'default-owner', '[]', '[]', '{}', '[]', '2026-11-22', '2026-11-22')"
    )
    raw_conn.execute(
        "INSERT INTO workflow_executions (id, workflow_id, status, input_data, error_message, repair_attempts, started_at) "
        "VALUES ('exec-orphan-1', 'deleted-wf-xyz', 'FAILED', '{\"k\": 1}', 'Original err', 1, '2026-11-22 12:00:00')"
    )
    raw_conn.execute(
        "INSERT INTO workflow_recoveries (id, workflow_id, execution_id, attempt_number, status, reserved_at) "
        "VALUES ('rec-1', 'wf-valid', 'exec-orphan-1', 1, 'completed', '2026-11-22 12:01:00')"
    )
    raw_conn.commit()
    raw_conn.close()

    eng = create_engine(db_url)

    run_migrations(target_url=db_url)

    with eng.connect() as conn:
        # Orphaned execution moved out of workflow_executions into orphaned_workflow_executions
        assert conn.execute(text("SELECT COUNT(*) FROM workflow_executions WHERE id = 'exec-orphan-1'")).scalar() == 0
        arch = conn.execute(
            text("SELECT id, original_workflow_id, status, error_message FROM orphaned_workflow_executions WHERE id = 'exec-orphan-1'")
        ).fetchone()
        assert arch is not None
        assert arch.original_workflow_id == "deleted-wf-xyz"
        assert arch.status == "FAILED"
        assert arch.error_message == "Original err"

        # Recovery record stays durably linked via archived_execution_id
        rec = conn.execute(
            text("SELECT execution_id, archived_execution_id FROM workflow_recoveries WHERE id = 'rec-1'")
        ).fetchone()
        assert rec.execution_id is None
        assert rec.archived_execution_id == "exec-orphan-1"
    eng.dispose()


def test_migration_003_synthetic_revision_provenance_and_duplicate_abort(tmp_path):
    """Verify synthetic 002 revision provenance rules and duplicate (workflow_id, revision_number) abort safety."""
    db_file = tmp_path / "synth_prov.db"
    db_url = f"sqlite:///{db_file.resolve().as_posix()}"
    cfg = get_alembic_config(target_url=db_url)
    command.upgrade(cfg, "002_revisions_recovery_and_telemetry")

    eng = create_engine(db_url)
    with eng.begin() as conn:
        for idx, wf_id in enumerate(("wf-unref", "wf-failed-exec", "wf-succeeded-exec"), start=1):
            rev_id = f"rev-synth-{idx}"
            conn.execute(
                text(
                    "INSERT INTO workflows (id, name, status, version, is_active, owner_id, active_revision_id, current_revision_number, nodes, edges, configuration, tags, created_at, updated_at) "
                    "VALUES (:wf_id, :name, 'active', '1.0.0', 1, 'default-owner', :rev_id, 1, '[]', '[]', '{}', '[]', '2026-11-22', '2026-11-22')"
                ),
                {"wf_id": wf_id, "name": wf_id, "rev_id": rev_id},
            )
            last_exec = "exec-fail" if wf_id == "wf-failed-exec" else ("exec-succ" if wf_id == "wf-succeeded-exec" else None)
            conn.execute(
                text(
                    "INSERT INTO workflow_revisions (id, workflow_id, revision_number, version, snapshot, change_summary, created_by, is_active, is_verified, last_execution_id, created_at) "
                    "VALUES (:rev_id, :wf_id, 1, '1.0.0', '{}', 'Initial baseline revision backfill', 'migration', 1, 1, :last_exec, '2026-11-22')"
                ),
                {"rev_id": rev_id, "wf_id": wf_id, "last_exec": last_exec},
            )

        conn.execute(
            text(
                "INSERT INTO workflow_executions (id, workflow_id, revision_id, status, repair_attempts, started_at) "
                "VALUES ('exec-fail', 'wf-failed-exec', 'rev-synth-2', 'FAILED', 0, '2026-11-22')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO workflow_executions (id, workflow_id, revision_id, status, repair_attempts, started_at) "
                "VALUES ('exec-succ', 'wf-succeeded-exec', 'rev-synth-3', 'SUCCEEDED', 0, '2026-11-22')"
            )
        )

    run_migrations(target_url=db_url)

    with eng.connect() as conn:
        # 1. Unreferenced -> unverified, deactivated, active_revision_id cleared
        r1 = conn.execute(text("SELECT is_verified, is_active FROM workflow_revisions WHERE id = 'rev-synth-1'")).fetchone()
        w1 = conn.execute(text("SELECT active_revision_id FROM workflows WHERE id = 'wf-unref'")).fetchone()
        assert r1.is_verified == 0 and r1.is_active == 0 and w1.active_revision_id is None

        # 2. Failed execution only -> unverified, but reference preserved
        r2 = conn.execute(text("SELECT is_verified, is_active FROM workflow_revisions WHERE id = 'rev-synth-2'")).fetchone()
        assert r2.is_verified == 0

        # 3. Valid SUCCEEDED execution -> remains verified
        r3 = conn.execute(text("SELECT is_verified, is_active FROM workflow_revisions WHERE id = 'rev-synth-3'")).fetchone()
        assert r3.is_verified == 1 and r3.is_active == 1
    eng.dispose()

    # Duplicate revision check aborts cleanly without leaving _alembic_tmp_* tables
    dup_file = tmp_path / "dup_revs.db"
    dup_url = f"sqlite:///{dup_file.resolve().as_posix()}"
    command.upgrade(get_alembic_config(target_url=dup_url), "002_revisions_recovery_and_telemetry")
    dup_eng = create_engine(dup_url)
    with dup_eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO workflows (id, name, status, version, is_active, owner_id, nodes, edges, configuration, tags, created_at, updated_at) "
                "VALUES ('wf-dup', 'Dup', 'active', '1.0.0', 1, 'default-owner', '[]', '[]', '{}', '[]', '2026-11-22', '2026-11-22')"
            )
        )
        for rid in ("r-a", "r-b"):
            conn.execute(
                text(
                    "INSERT INTO workflow_revisions (id, workflow_id, revision_number, version, snapshot, created_by, is_active, is_verified, created_at) "
                    "VALUES (:rid, 'wf-dup', 1, '1.0.0', '{}', 'user', 0, 0, '2026-11-22')"
                ),
                {"rid": rid},
            )

    with pytest.raises(RuntimeError, match="duplicate"):
        run_migrations(target_url=dup_url)

    assert not [t for t in inspect(dup_eng).get_table_names() if t.startswith("_alembic_tmp_")]
    dup_eng.dispose()

def test_migration_008_duplicate_scope_upgrade_is_safe_and_fail_closed(tmp_path):
    """Migration 008 safely upgrades nullable historical duplicate scopes:
    all rows stay intact, the ambiguous scope is marked fail-closed, and new
    rows for that scope are rejected."""
    from alembic import command as ac
    from alembic.config import Config as AC
    from sqlalchemy import inspect as si
    from sqlalchemy.exc import IntegrityError
    db_file = tmp_path / "dup_recovery.db"
    db_url = f"sqlite:///{db_file.resolve().as_posix()}"
    cfg = AC(); cfg.set_main_option("script_location","alembic"); cfg.set_main_option("sqlalchemy.url",db_url)
    ac.upgrade(cfg, "007_revision_graph_digest_and_candidate_registration")
    eng = create_engine(db_url)
    with eng.begin() as conn:
        conn.execute(text("INSERT INTO workflows (id,name,status,version,is_active,owner_id,nodes,edges,configuration,tags,created_at,updated_at) VALUES ('wf-dr','DR','active','1.0.0',1,'o1','[]','[]','{}','[]','2026-12-01','2026-12-01')"))
        for rid in ("r1","r2"):
            conn.execute(text("INSERT INTO workflow_recoveries (id,workflow_id,revision_id,execution_id,attempt_number,status,reserved_at) VALUES (:id,'wf-dr',NULL,NULL,1,'reserved','2026-12-01')"),{"id":rid})
    eng.dispose()
    ac.upgrade(cfg, "008_recovery_verification_bindings")
    eng2 = create_engine(db_url)
    cols = {c["name"] for c in si(eng2).get_columns("workflow_recoveries")}
    assert "candidate_revision_id" in cols and "recovery_budget_state" in cols
    assert not any(t.startswith("_alembic_tmp_") for t in si(eng2).get_table_names())
    with eng2.connect() as conn:
        rows = conn.execute(text("SELECT id, attempt_number, recovery_budget_state FROM workflow_recoveries WHERE workflow_id='wf-dr' ORDER BY id")).fetchall()
        assert [(r.id, r.attempt_number, r.recovery_budget_state) for r in rows] == [
            ("r1", 1, "ambiguous_fail_closed"),
            ("r2", 1, "ambiguous_fail_closed"),
        ]
    with pytest.raises(IntegrityError):
        with eng2.begin() as conn:
            conn.execute(text("INSERT INTO workflow_recoveries (id,workflow_id,revision_id,execution_id,attempt_number,status,reserved_at) VALUES ('r3','wf-dr',NULL,NULL,2,'reserved','2026-12-02')"))
    eng2.dispose()


def test_migration_008_succeeds_without_duplicates(tmp_path):
    """Migration 008 applies cleanly when no duplicate scopes exist."""
    from alembic import command as ac
    from alembic.config import Config as AC
    from sqlalchemy import inspect as si
    db_file = tmp_path / "clean_recovery.db"
    db_url = f"sqlite:///{db_file.resolve().as_posix()}"
    cfg = AC(); cfg.set_main_option("script_location","alembic"); cfg.set_main_option("sqlalchemy.url",db_url)
    ac.upgrade(cfg, "007_revision_graph_digest_and_candidate_registration")
    eng = create_engine(db_url)
    with eng.begin() as conn:
        conn.execute(text("INSERT INTO workflows (id,name,status,version,is_active,owner_id,nodes,edges,configuration,tags,created_at,updated_at) VALUES ('wf-cr','CR','active','1.0.0',1,'o1','[]','[]','{}','[]','2026-12-01','2026-12-01')"))
        for attempt, rid in ((1,"rc1"),(2,"rc2")):
            conn.execute(text("INSERT INTO workflow_recoveries (id,workflow_id,revision_id,execution_id,attempt_number,status,reserved_at) VALUES (:id,'wf-cr',NULL,NULL,:a,'reserved','2026-12-01')"),{"id":rid,"a":attempt})
    eng.dispose()
    ac.upgrade(cfg, "008_recovery_verification_bindings")
    eng2 = create_engine(db_url)
    cols = {c["name"] for c in si(eng2).get_columns("workflow_recoveries")}
    assert "candidate_revision_id" in cols and "verification_status" in cols
    with eng2.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM workflow_recoveries WHERE workflow_id='wf-cr'")).scalar() == 2
    eng2.dispose()


def test_migration_008_downgrade_after_duplicate_upgrade(tmp_path):
    """Downgrade after a safe duplicate upgrade preserves rows and removes only
    the additive migration 008 schema."""
    from alembic import command as ac
    from alembic.config import Config as AC
    from sqlalchemy import inspect as si
    db_file = tmp_path / "retry_recovery.db"
    db_url = f"sqlite:///{db_file.resolve().as_posix()}"
    cfg = AC(); cfg.set_main_option("script_location","alembic"); cfg.set_main_option("sqlalchemy.url",db_url)
    ac.upgrade(cfg, "007_revision_graph_digest_and_candidate_registration")
    eng = create_engine(db_url)
    with eng.begin() as conn:
        conn.execute(text("INSERT INTO workflows (id,name,status,version,is_active,owner_id,nodes,edges,configuration,tags,created_at,updated_at) VALUES ('wf-rr','RR','active','1.0.0',1,'o1','[]','[]','{}','[]','2026-12-01','2026-12-01')"))
        for rid in ("rr1","rr2"):
            conn.execute(text("INSERT INTO workflow_recoveries (id,workflow_id,revision_id,execution_id,attempt_number,status,reserved_at) VALUES (:id,'wf-rr',NULL,NULL,1,'reserved','2026-12-01')"),{"id":rid})
    eng.dispose()
    ac.upgrade(cfg, "008_recovery_verification_bindings")
    ac.downgrade(cfg, "007_revision_graph_digest_and_candidate_registration")
    eng3 = create_engine(db_url)
    cols = {c["name"] for c in si(eng3).get_columns("workflow_recoveries")}
    assert "candidate_revision_id" not in cols and "recovery_budget_state" not in cols
    assert not any(t.startswith("_alembic_tmp_") for t in si(eng3).get_table_names())
    with eng3.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM workflow_recoveries WHERE workflow_id='wf-rr'")).scalar() == 2
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == "007_revision_graph_digest_and_candidate_registration"
    eng3.dispose()


def _recovery_schema_snapshot(engine):
    insp = inspect(engine)
    return {
        "columns": sorted(c["name"] for c in insp.get_columns("workflow_recoveries")),
        "indexes": sorted(ix["name"] for ix in insp.get_indexes("workflow_recoveries")),
        "uniques": sorted(uq["name"] for uq in insp.get_unique_constraints("workflow_recoveries") if uq.get("name")),
        "fks": sorted(fk["name"] for fk in insp.get_foreign_keys("workflow_recoveries") if fk.get("name")),
    }


def _fk_signature(engine):
    insp = inspect(engine)
    sig = []
    for table in sorted(insp.get_table_names()):
        if table.startswith("_alembic_tmp_") or table == "alembic_version":
            continue
        for fk in insp.get_foreign_keys(table):
            sig.append((
                table,
                tuple(fk.get("constrained_columns") or ()),
                fk.get("referred_table"),
                tuple(fk.get("referred_columns") or ()),
                fk.get("name"),
                (fk.get("options") or {}).get("ondelete"),
            ))
    return sorted(sig, key=repr)


def test_migration_008_duplicate_scopes_safe_upgrade_preserve_history(tmp_path):
    """Historical 007 DB with duplicate recovery-attempt scopes upgrades safely:
    every original field and linked evidence survives, the ambiguous scope is
    fail-closed for new recoveries, and non-ambiguous new scopes stay unique."""
    from alembic import command as ac
    from alembic.config import Config as AC
    from sqlalchemy.exc import IntegrityError

    db_file = tmp_path / "dup_history.db"
    db_url = f"sqlite:///{db_file.resolve().as_posix()}"
    cfg = AC(); cfg.set_main_option("script_location", "alembic"); cfg.set_main_option("sqlalchemy.url", db_url)
    ac.upgrade(cfg, "007_revision_graph_digest_and_candidate_registration")

    eng = create_engine(db_url)
    with eng.begin() as conn:
        conn.execute(text(
            "INSERT INTO workflows (id,name,status,version,is_active,owner_id,nodes,edges,configuration,tags,created_at,updated_at) "
            "VALUES ('wf-hist','Historical','active','1.0.0',1,'owner-1','[]','[]','{}','[]','2026-12-01','2026-12-01')"
        ))
        conn.execute(text(
            "INSERT INTO workflows (id,name,status,version,is_active,owner_id,nodes,edges,configuration,tags,created_at,updated_at) "
            "VALUES ('wf-clean','Clean','active','1.0.0',1,'owner-2','[]','[]','{}','[]','2026-12-01','2026-12-01')"
        ))
        conn.execute(text(
            "INSERT INTO workflow_revisions (id,workflow_id,revision_number,version,snapshot,change_summary,created_by,is_active,is_verified,created_at) "
            "VALUES ('rev-hist','wf-hist',1,'1.0.0','{}','initial','tester',1,1,'2026-12-01')"
        ))
        conn.execute(text(
            "INSERT INTO workflow_executions (id,workflow_id,revision_id,status,repair_attempts,started_at) "
            "VALUES ('exec-hist','wf-hist','rev-hist','FAILED',0,'2026-12-01')"
        ))
        for rid, key in (("rec-dup-1", "key-1"), ("rec-dup-2", "key-2")):
            conn.execute(text(
                "INSERT INTO workflow_recoveries (id,workflow_id,revision_id,execution_id,attempt_number,status,idempotency_key,error_context,proposed_patch,reserved_at) "
                "VALUES (:id,'wf-hist','rev-hist','exec-hist',1,'FAILED',:key,'{\"evidence\":\"keep\"}','{\"patch\":\"kept\"}','2026-12-01')"
            ), {"id": rid, "key": key})
        conn.execute(text(
            "INSERT INTO workflow_recoveries (id,workflow_id,revision_id,execution_id,attempt_number,status,idempotency_key,reserved_at) "
            "VALUES ('rec-clean-1','wf-clean',NULL,NULL,1,'reserved','key-clean','2026-12-01')"
        ))
    eng.dispose()

    eng_before = create_engine(db_url)
    with eng_before.connect() as conn:
        rows_before = [
            tuple(r)
            for r in conn.execute(text(
                "SELECT id, workflow_id, revision_id, execution_id, attempt_number, status, idempotency_key, error_context, proposed_patch "
                "FROM workflow_recoveries ORDER BY id"
            )).fetchall()
        ]
        evidence_before = tuple(conn.execute(text(
            "SELECT id, workflow_id, revision_id, status, started_at FROM workflow_executions WHERE id='exec-hist'"
        )).fetchone())
    eng_before.dispose()

    ac.upgrade(cfg, "008_recovery_verification_bindings")

    eng_final = create_engine(db_url)
    tables = inspect(eng_final).get_table_names()
    assert not [t for t in tables if t.startswith("_alembic_tmp_")]
    triggers = {r[0] for r in eng_final.connect().execute(text("SELECT name FROM sqlite_master WHERE type='trigger'")).fetchall()}
    assert "trg_workflow_recoveries_ambiguous_scope_fail_closed" in triggers
    with eng_final.connect() as conn:
        rows_after = [
            tuple(r)
            for r in conn.execute(text(
                "SELECT id, workflow_id, revision_id, execution_id, attempt_number, status, idempotency_key, error_context, proposed_patch "
                "FROM workflow_recoveries ORDER BY id"
            )).fetchall()
        ]
        assert rows_after == rows_before
        assert [
            (r.id, r.recovery_budget_state)
            for r in conn.execute(text(
                "SELECT id, recovery_budget_state FROM workflow_recoveries ORDER BY id"
            )).fetchall()
        ] == [
            ("rec-clean-1", "active"),
            ("rec-dup-1", "ambiguous_fail_closed"),
            ("rec-dup-2", "ambiguous_fail_closed"),
        ]
        assert tuple(conn.execute(text(
            "SELECT id, workflow_id, revision_id, status, started_at FROM workflow_executions WHERE id='exec-hist'"
        )).fetchone()) == evidence_before

    # Further recovery of the ambiguous historical scope is rejected.
    with pytest.raises(IntegrityError):
        with eng_final.begin() as conn:
            conn.execute(text(
                "INSERT INTO workflow_recoveries (id,workflow_id,revision_id,execution_id,attempt_number,status,reserved_at) "
                "VALUES ('rec-dup-3','wf-hist','rev-hist','exec-hist',2,'reserved','2026-12-02')"
            ))

    # A conflicting new scope is rejected; a distinct scope is accepted.
    with eng_final.connect() as conn:
        conn.execute(text(
            "INSERT INTO workflow_recoveries (id,workflow_id,revision_id,execution_id,attempt_number,status,reserved_at) "
            "VALUES ('rec-clean-2','wf-clean',NULL,NULL,2,'reserved','2026-12-02')"
        ))
        conn.commit()
    with pytest.raises(IntegrityError):
        with eng_final.begin() as conn:
            conn.execute(text(
                "INSERT INTO workflow_recoveries (id,workflow_id,revision_id,execution_id,attempt_number,status,reserved_at) "
                "VALUES ('rec-clean-dup','wf-clean',NULL,NULL,1,'reserved','2026-12-02')"
            ))
    eng_final.dispose()


def _create_existing_m2_baseline_schema(engine):
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE requirement_baselines ("
            "baseline_id VARCHAR(64) PRIMARY KEY, baseline_digest VARCHAR(64) NOT NULL UNIQUE, "
            "source_text_digest VARCHAR(64) NOT NULL, clarification_fingerprint VARCHAR(64) NOT NULL, "
            "parent_baseline_id VARCHAR(64), original_text TEXT NOT NULL, project_objective TEXT NOT NULL, "
            "clarification_answers JSON NOT NULL, requirements_json JSON NOT NULL, "
            "acceptance_criteria_json JSON NOT NULL, edge_cases_json JSON NOT NULL, "
            "test_scenarios_json JSON NOT NULL, plan_snapshot_json JSON NOT NULL, "
            "created_at DATETIME NOT NULL)"
        ))
        conn.execute(text("CREATE INDEX ix_requirement_baselines_baseline_id ON requirement_baselines (baseline_id)"))
        conn.execute(text("CREATE INDEX ix_m2_custom_baseline_text ON requirement_baselines (source_text_digest)"))
        conn.execute(text(
            "CREATE TABLE workflow_baseline_bindings ("
            "id VARCHAR(36) PRIMARY KEY, workflow_id VARCHAR(64) NOT NULL, "
            "revision_id VARCHAR(64) NOT NULL, baseline_id VARCHAR(64) NOT NULL, "
            "baseline_digest VARCHAR(64) NOT NULL, bound_at DATETIME NOT NULL)"
        ))
        conn.execute(text("CREATE UNIQUE INDEX ix_wf_baseline_binding_unique ON workflow_baseline_bindings (workflow_id, revision_id)"))
        conn.execute(text(
            "INSERT INTO requirement_baselines VALUES ('bl-m2-1', :d, :d, :d, NULL, "
            "'Existing M2 text', 'Existing M2 objective', '{}', '{}', '[]', '[]', '[]', '{}', '2026-12-01')"
        ), {"d": "a" * 64})
        conn.execute(text(
            "INSERT INTO workflow_baseline_bindings VALUES ('bind-m2-1', 'wf-hist', 'rev-hist', 'bl-m2-1', :d, '2026-12-01')"
        ), {"d": "a" * 64})


def test_migration_009_populated_roundtrip_preserves_m2_data_indexes_and_fks(tmp_path):
    """Populated SQLite 009 downgrade must not fail with 'no such column:
    owner_principal_id'; M2 data, pre-existing indexes, revision data, and FKs
    survive upgrade + downgrade + re-upgrade with no temp tables."""
    from alembic import command as ac
    from alembic.config import Config as AC

    db_file = tmp_path / "populated_roundtrip.db"
    db_url = f"sqlite:///{db_file.resolve().as_posix()}"
    cfg = AC(); cfg.set_main_option("script_location", "alembic"); cfg.set_main_option("sqlalchemy.url", db_url)
    ac.upgrade(cfg, "007_revision_graph_digest_and_candidate_registration")

    eng = create_engine(db_url)
    with eng.begin() as conn:
        conn.execute(text(
            "INSERT INTO workflows (id,name,status,version,is_active,owner_id,nodes,edges,configuration,tags,created_at,updated_at) "
            "VALUES ('wf-hist','Historical','active','1.0.0',1,'owner-1','[]','[]','{}','[]','2026-12-01','2026-12-01')"
        ))
        conn.execute(text(
            "INSERT INTO workflow_revisions (id,workflow_id,revision_number,version,snapshot,change_summary,created_by,is_active,is_verified,created_at) "
            "VALUES ('rev-hist','wf-hist',1,'1.0.0','{\"rev\":\"hist\"}','initial','tester',1,1,'2026-12-01')"
        ))
        conn.execute(text(
            "INSERT INTO workflow_executions (id,workflow_id,revision_id,status,repair_attempts,started_at) "
            "VALUES ('exec-hist','wf-hist','rev-hist','FAILED',0,'2026-12-01')"
        ))
        conn.execute(text(
            "INSERT INTO workflow_recoveries (id,workflow_id,revision_id,execution_id,attempt_number,status,idempotency_key,reserved_at) "
            "VALUES ('rec-hist','wf-hist','rev-hist','exec-hist',1,'FAILED','key-hist','2026-12-01')"
        ))
    _create_existing_m2_baseline_schema(eng)
    eng.dispose()

    ac.upgrade(cfg, "008_recovery_verification_bindings")

    eng_pre = create_engine(db_url)
    insp_pre = inspect(eng_pre)
    pre_baseline_cols = {c["name"] for c in insp_pre.get_columns("requirement_baselines")}
    pre_binding_cols = {c["name"] for c in insp_pre.get_columns("workflow_baseline_bindings")}
    pre_baseline_indexes = {ix["name"] for ix in insp_pre.get_indexes("requirement_baselines")}
    pre_binding_indexes = {ix["name"] for ix in insp_pre.get_indexes("workflow_baseline_bindings")}
    pre_fks = _fk_signature(eng_pre)
    pre_baseline_select = "SELECT " + ", ".join(sorted(pre_baseline_cols)) + " FROM requirement_baselines ORDER BY baseline_id"
    pre_binding_select = "SELECT " + ", ".join(sorted(pre_binding_cols)) + " FROM workflow_baseline_bindings ORDER BY id"
    with eng_pre.connect() as conn:
        pre_baseline_rows = [tuple(r) for r in conn.execute(text(pre_baseline_select)).fetchall()]
        pre_binding_rows = [tuple(r) for r in conn.execute(text(pre_binding_select)).fetchall()]
        pre_revision_row = tuple(conn.execute(text(
            "SELECT id, workflow_id, revision_number, version, snapshot, change_summary, created_by, is_active, is_verified, created_at "
            "FROM workflow_revisions WHERE id='rev-hist'"
        )).fetchone())
    eng_pre.dispose()

    ac.upgrade(cfg, "head")

    eng_up = create_engine(db_url)
    insp_up = inspect(eng_up)
    assert "owner_principal_id" in {c["name"] for c in insp_up.get_columns("requirement_baselines")}
    assert "owner_principal_id" in {c["name"] for c in insp_up.get_columns("workflow_baseline_bindings")}
    rev_cols_up = {c["name"] for c in insp_up.get_columns("workflow_revisions")}
    assert {"baseline_id", "baseline_digest"}.issubset(rev_cols_up)
    assert {"ix_workflow_revisions_baseline_id", "ix_workflow_revisions_baseline_digest"}.issubset(
        {ix["name"] for ix in insp_up.get_indexes("workflow_revisions")}
    )
    assert not [t for t in insp_up.get_table_names() if t.startswith("_alembic_tmp_")]
    expected_binding_fks = {
        (
            "workflow_baseline_bindings",
            ("workflow_id",),
            "workflows",
            ("id",),
            "fk_wf_baseline_bindings_workflow",
            "CASCADE",
        ),
        (
            "workflow_baseline_bindings",
            ("baseline_id",),
            "requirement_baselines",
            ("baseline_id",),
            "fk_wf_baseline_bindings_baseline",
            "RESTRICT",
        ),
        (
            "workflow_baseline_bindings",
            ("revision_id", "workflow_id"),
            "workflow_revisions",
            ("id", "workflow_id"),
            "fk_wf_baseline_bindings_revision_workflow",
            "CASCADE",
        ),
    }
    up_fks = _fk_signature(eng_up)
    assert set(up_fks) - set(pre_fks) == expected_binding_fks
    assert set(pre_fks).issubset(set(up_fks))
    with eng_up.connect() as conn:
        assert conn.execute(text("PRAGMA foreign_key_check")).fetchall() == []
        assert [tuple(r) for r in conn.execute(text(pre_baseline_select)).fetchall()] == pre_baseline_rows
        assert [tuple(r) for r in conn.execute(text(pre_binding_select)).fetchall()] == pre_binding_rows
        conn.execute(text("UPDATE workflow_revisions SET baseline_id='bl-m2-1', baseline_digest=:d WHERE id='rev-hist'"), {"d": "b" * 64})
        conn.execute(text("UPDATE requirement_baselines SET owner_principal_id='owner-1' WHERE baseline_id='bl-m2-1'"))
        conn.execute(text("UPDATE workflow_baseline_bindings SET owner_principal_id='owner-1' WHERE id='bind-m2-1'"))
        conn.commit()
    eng_up.dispose()

    ac.downgrade(cfg, "008_recovery_verification_bindings")

    eng_down = create_engine(db_url)
    insp_down = inspect(eng_down)
    tables_down = set(insp_down.get_table_names())
    assert {"requirement_baselines", "workflow_baseline_bindings", "workflow_revisions", "alembic_version"}.issubset(tables_down)
    assert "alembic_baseline_009_created" not in tables_down
    assert not [t for t in tables_down if t.startswith("_alembic_tmp_")]
    assert {c["name"] for c in insp_down.get_columns("requirement_baselines")} == pre_baseline_cols
    assert {c["name"] for c in insp_down.get_columns("workflow_baseline_bindings")} == pre_binding_cols
    assert {ix["name"] for ix in insp_down.get_indexes("requirement_baselines")} == pre_baseline_indexes
    assert {ix["name"] for ix in insp_down.get_indexes("workflow_baseline_bindings")} == pre_binding_indexes
    rev_cols_down = {c["name"] for c in insp_down.get_columns("workflow_revisions")}
    assert "baseline_id" not in rev_cols_down and "baseline_digest" not in rev_cols_down
    assert not ({"ix_workflow_revisions_baseline_id", "ix_workflow_revisions_baseline_digest"} & {ix["name"] for ix in insp_down.get_indexes("workflow_revisions")})
    assert _fk_signature(eng_down) == pre_fks
    with eng_down.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == "008_recovery_verification_bindings"
        assert [tuple(r) for r in conn.execute(text(pre_baseline_select)).fetchall()] == pre_baseline_rows
        assert [tuple(r) for r in conn.execute(text(pre_binding_select)).fetchall()] == pre_binding_rows
        assert tuple(conn.execute(text(
            "SELECT id, workflow_id, revision_number, version, snapshot, change_summary, created_by, is_active, is_verified, created_at "
            "FROM workflow_revisions WHERE id='rev-hist'"
        )).fetchone()) == pre_revision_row
        assert conn.execute(text("SELECT COUNT(*) FROM workflow_recoveries WHERE id='rec-hist'")).scalar() == 1
        assert conn.execute(text("PRAGMA foreign_key_check")).fetchall() == []
    eng_down.dispose()

    ac.upgrade(cfg, "009_baseline_authoritative_binding")

    eng_re = create_engine(db_url)
    insp_re = inspect(eng_re)
    assert "owner_principal_id" in {c["name"] for c in insp_re.get_columns("requirement_baselines")}
    assert "owner_principal_id" in {c["name"] for c in insp_re.get_columns("workflow_baseline_bindings")}
    assert {"baseline_id", "baseline_digest"}.issubset({c["name"] for c in insp_re.get_columns("workflow_revisions")})
    assert not [t for t in insp_re.get_table_names() if t.startswith("_alembic_tmp_")]
    re_fks = _fk_signature(eng_re)
    assert set(re_fks) - set(pre_fks) == expected_binding_fks
    assert set(pre_fks).issubset(set(re_fks))
    with eng_re.connect() as conn:
        assert conn.execute(text("PRAGMA foreign_key_check")).fetchall() == []
        assert conn.execute(text("SELECT COUNT(*) FROM requirement_baselines")).scalar() == 1
        assert conn.execute(text("SELECT COUNT(*) FROM workflow_baseline_bindings")).scalar() == 1
        assert conn.execute(text("SELECT COUNT(*) FROM workflow_recoveries WHERE id='rec-hist'")).scalar() == 1
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == "009_baseline_authoritative_binding"
    eng_re.dispose()


def test_migration_009_preserves_existing_m2_baseline_schema_and_data(tmp_path):
    """Migration 009 must add to an existing M2 baseline schema without duplicates."""
    from alembic import command as ac
    from alembic.config import Config as AC

    db_file = tmp_path / "m2_existing.db"
    db_url = f"sqlite:///{db_file.resolve().as_posix()}"
    cfg = AC()
    cfg.set_main_option("script_location", "alembic")
    cfg.set_main_option("sqlalchemy.url", db_url)
    ac.upgrade(cfg, "008_recovery_verification_bindings")

    eng = create_engine(db_url)
    with eng.begin() as conn:
        conn.execute(text(
            "CREATE TABLE requirement_baselines ("
            "baseline_id VARCHAR(64) PRIMARY KEY, baseline_digest VARCHAR(64) NOT NULL UNIQUE, "
            "source_text_digest VARCHAR(64) NOT NULL, clarification_fingerprint VARCHAR(64) NOT NULL, "
            "parent_baseline_id VARCHAR(64), original_text TEXT NOT NULL, project_objective TEXT NOT NULL, "
            "clarification_answers JSON NOT NULL, requirements_json JSON NOT NULL, "
            "acceptance_criteria_json JSON NOT NULL, edge_cases_json JSON NOT NULL, "
            "test_scenarios_json JSON NOT NULL, plan_snapshot_json JSON NOT NULL, "
            "created_at DATETIME NOT NULL)"
        ))
        conn.execute(text(
            "CREATE INDEX ix_requirement_baselines_baseline_id ON requirement_baselines (baseline_id)"
        ))
        conn.execute(text(
            "CREATE TABLE workflow_baseline_bindings ("
            "id VARCHAR(36) PRIMARY KEY, workflow_id VARCHAR(64) NOT NULL, "
            "revision_id VARCHAR(64) NOT NULL, baseline_id VARCHAR(64) NOT NULL, "
            "baseline_digest VARCHAR(64) NOT NULL, bound_at DATETIME NOT NULL)"
        ))
        conn.execute(text(
            "CREATE UNIQUE INDEX ix_wf_baseline_binding_unique ON workflow_baseline_bindings (workflow_id, revision_id)"
        ))
        conn.execute(text(
            "INSERT INTO requirement_baselines VALUES ('bl-1111111111111111', :d, :d, :d, NULL, "
            "'Existing text', 'Existing objective', '{}', '{}', '[]', '[]', '[]', '{}', '2026-12-01')"
        ), {"d": "a" * 64})
        conn.execute(text(
            "INSERT INTO workflow_baseline_bindings VALUES "
            "('bind-1', 'wf-existing', 'rev-existing', 'bl-1111111111111111', :d, '2026-12-01')"
        ), {"d": "a" * 64})
    eng.dispose()

    ac.upgrade(cfg, "head")
    eng2 = create_engine(db_url)
    cols = {c["name"] for c in inspect(eng2).get_columns("requirement_baselines")}
    assert "owner_principal_id" in cols
    with eng2.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM requirement_baselines")).scalar() == 1
        assert conn.execute(text("SELECT COUNT(*) FROM workflow_baseline_bindings")).scalar() == 1
    eng2.dispose()

    ac.downgrade(cfg, "008_recovery_verification_bindings")
    eng3 = create_engine(db_url)
    tables = set(inspect(eng3).get_table_names())
    assert {"requirement_baselines", "workflow_baseline_bindings"}.issubset(tables)
    assert "owner_principal_id" not in {
        c["name"] for c in inspect(eng3).get_columns("requirement_baselines")
    }
    with eng3.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM requirement_baselines")).scalar() == 1
        assert conn.execute(text("SELECT COUNT(*) FROM workflow_baseline_bindings")).scalar() == 1
    eng3.dispose()

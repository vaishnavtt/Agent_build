"""Automatic authoritative baseline registrar startup integration (Member 2).

These tests require Alan's published DB-backed provider (RequirementBaselineService
+ M1AuthorizedPlanReader) and migration 009 to be present on the integrated common
branch. This file contains no provider implementation and does not copy Alan's code.
They prove automatic app startup composition without explicit per-test provider injection.
When the M1 provider/migration is absent, these acceptance tests skip with an explicit
BLOCKED reason rather than claiming pass or substituting a fake store.
"""

from __future__ import annotations

import copy
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.database.session import engine as app_engine, init_db
from app.main import app as module_app, create_app
from app.services.baseline_payload import BaselineRegistrationError, build_authoritative_registration_envelope
from app.services.official_plan_assembly import analyze_offline, preflight, register_authoritative_baseline
from tests.test_security import _sign_jwt, supabase_auth_env  # noqa: F401 (fixture)

requirement_baseline_service = pytest.importorskip(
    "app.services.requirement_baseline_service",
    reason="BLOCKED: Member 1 authoritative RequirementBaselineService provider is not integrated.",
)
RequirementBaselineService = requirement_baseline_service.RequirementBaselineService


ECHO_PROMPT = (
    "Build an echo workflow for pasted text in raw_text format with no Document Reader, "
    "no LLM, no tools, no Human Approval, and no external effects."
)


def _auth_headers(supabase_auth_env, sub: str = "alice") -> dict[str, str]:
    token = _sign_jwt(supabase_auth_env["priv1"], sub=sub)
    return {"Authorization": f"Bearer {token}"}


def _configure_sqlite(tmp_path: Path, monkeypatch, name: str):
    db_file = tmp_path / name
    db_url = f"sqlite:///{db_file.as_posix()}"
    import app.database.session as session_mod
    import app.core.config as config_mod

    monkeypatch.setattr(config_mod.settings, "DATABASE_URL", db_url)
    monkeypatch.setattr(session_mod, "DATABASE_URL", db_url)
    monkeypatch.setattr(session_mod, "_resolved_database_url", db_url)
    session_mod.engine.dispose()
    session_mod.engine = session_mod.create_engine(
        db_url, connect_args={"check_same_thread": False}, echo=False
    )
    session_mod.SessionLocal.configure(bind=session_mod.engine)
    return db_file, db_url, session_mod


def _require_migration_009():
    """Verify migration 009 (requirement_baselines table) is on the integrated migration path."""
    from app.core.config import BACKEND_DIR

    migration_file = BACKEND_DIR / "alembic" / "versions" / "009_baseline_authoritative_binding.py"
    if not migration_file.is_file():
        pytest.skip(
            "BLOCKED: migration 009_baseline_authoritative_binding is not integrated into the common branch."
        )


def _count_baselines(db_file: Path, baseline_id: str) -> int:
    conn = sqlite3.connect(str(db_file))
    try:
        row = conn.execute(
            "SELECT COUNT(*) FROM requirement_baselines WHERE baseline_id = ?",
            (baseline_id,),
        ).fetchone()
        return int(row[0]) if row else 0
    finally:
        conn.close()


def _fetch_baseline_row(db_file: Path, baseline_id: str):
    conn = sqlite3.connect(str(db_file))
    try:
        return conn.execute(
            """
            SELECT baseline_digest, owner_principal_id, original_text
            FROM requirement_baselines WHERE baseline_id = ?
            """,
            (baseline_id,),
        ).fetchone()
    finally:
        conn.close()


def test_automatic_startup_mounts_real_reader_and_registrar_and_generate_registers_without_injection(tmp_path, monkeypatch, supabase_auth_env):
    """Automatic startup (no explicit reader/registrar injection): register+generate persists to real DB."""
    _require_migration_009()
    db_file, db_url, session_mod = _configure_sqlite(tmp_path, monkeypatch, "auto_startup.db")
    try:
        init_db(session_mod.engine)  # real app migration/init path for sqlite
        plan = analyze_offline(ECHO_PROMPT)
        payload = plan.model_dump(mode="json")

        app = create_app()  # no authorized_plan_reader / no authorized_baseline_registrar injection
        assert type(app.state.authorized_plan_reader).__name__ == "M1AuthorizedPlanReader"
        assert type(app.state.authorized_baseline_registrar).__name__ == "M1AuthoritativeBaselineRegistrar"
        # Real DB session factory is the app SessionLocal (same object used by app/database/session)
        assert app.state.authorized_plan_reader._session_factory is None
        assert app.state.authorized_baseline_registrar._session_factory is None

        with TestClient(app) as client:
            # Proves actual startup/lifespan ran on this app instance.
            assert client.get("/api/v1/health").status_code == 200
            resp = client.post("/api/v1/workflows/generate", json=payload, headers=_auth_headers(supabase_auth_env, "alice"))
            assert resp.status_code == 201
            wf = resp.json()
            assert [n["type"] for n in wf["nodes"]] == ["Input", "Output"]
            assert wf["requirements_baseline"] == {
                "baseline_id": plan.baseline_id,
                "baseline_digest": plan.baseline_digest,
            }

        # Actual DB persistence (real SQLite DB file) and exact digest/owner/original text.
        row = _fetch_baseline_row(db_file, plan.baseline_id)
        assert row is not None
        stored_digest, owner_id, original_text = row
        assert stored_digest == plan.baseline_digest
        assert owner_id == "alice"
        assert original_text == plan.original_text
        assert _count_baselines(db_file, plan.baseline_id) == 1

        # Authorized readback via Alan's real provider against the same DB.
        db = session_mod.SessionLocal()
        try:
            svc = RequirementBaselineService(db)
            lookup = svc.authoritative_baseline_lookup(
                baseline_id=plan.baseline_id,
                baseline_digest=plan.baseline_digest,
                principal=type("P", (), {"principal_id": "alice", "subject": "alice", "is_admin": False, "is_service_principal": False})(),
            )
            assert lookup is not None
            assert lookup.baseline_id == plan.baseline_id
            assert lookup.baseline_digest == plan.baseline_digest
            assert lookup.original_text == plan.original_text
            assert [ac.id for ac in lookup.acceptance_criteria] == [ac.criterion_id for ac in plan.acceptance_criteria]
            snapshot = svc.read_authorized_plan_snapshot(
                baseline_id=plan.baseline_id,
                baseline_digest=plan.baseline_digest,
                principal=type("P", (), {"principal_id": "alice", "subject": "alice", "is_admin": False, "is_service_principal": False})(),
            )
            assert snapshot is not None
            assert snapshot.baseline_id == plan.baseline_id
            assert snapshot.baseline_digest == plan.baseline_digest
        finally:
            db.close()
    finally:
        session_mod.engine.dispose()


def test_automatic_startup_restart_persistence_cross_owner_denial_and_missing_provider_fail_closed(tmp_path, monkeypatch, supabase_auth_env):
    """Automatic startup across restart + cross-owner denial + missing-provider fail-closed."""
    _require_migration_009()
    db_file, db_url, session_mod = _configure_sqlite(tmp_path, monkeypatch, "auto_restart.db")
    try:
        init_db(session_mod.engine)
        plan = analyze_offline(ECHO_PROMPT)
        payload = plan.model_dump(mode="json")

        app1 = create_app()  # boot 1, no injection
        with TestClient(app1) as client1:
            r1 = client1.post("/api/v1/workflows/generate", json=payload, headers=_auth_headers(supabase_auth_env, "alice"))
            assert r1.status_code == 201
            # cross-owner readback denial through actual endpoint/auth context
            denied = client1.post("/api/v1/workflows/generate", json=payload, headers=_auth_headers(supabase_auth_env, "bob"))
            assert denied.status_code == 403
            assert denied.json()["detail"]["code"] == "PLAN_ACCESS_DENIED"

        # Restart: fresh app instance over same persisted DB file.
        session_mod.engine.dispose()
        session_mod.engine = session_mod.create_engine(
            db_url, connect_args={"check_same_thread": False}, echo=False
        )
        session_mod.SessionLocal.configure(bind=session_mod.engine)
        app2 = create_app()  # boot 2, no injection
        assert type(app2.state.authorized_plan_reader).__name__ == "M1AuthorizedPlanReader"
        assert type(app2.state.authorized_baseline_registrar).__name__ == "M1AuthoritativeBaselineRegistrar"
        with TestClient(app2) as client2:
            r2 = client2.post("/api/v1/workflows/generate", json=payload, headers=_auth_headers(supabase_auth_env, "alice"))
            assert r2.status_code == 201
            wf2 = r2.json()
            assert wf2["requirements_baseline"]["baseline_id"] == plan.baseline_id
            assert wf2["requirements_baseline"]["baseline_digest"] == plan.baseline_digest

        # Still exactly one persisted baseline row (idempotent registration on same identity).
        assert _count_baselines(db_file, plan.baseline_id) == 1
        row = _fetch_baseline_row(db_file, plan.baseline_id)
        assert row is not None and row[0] == plan.baseline_digest and row[1] == "alice"

        # Missing-provider fail-closed (automatic resolver cannot find provider) - no fake fallback.
        import app.main as main_mod

        monkeypatch.setattr(main_mod, "_resolve_m1_authorized_plan_reader", lambda: None)
        monkeypatch.setattr(main_mod, "_resolve_m1_authoritative_baseline_registrar", lambda: None)
        app_missing = create_app()  # no explicit injection
        assert app_missing.state.authorized_plan_reader is None
        assert app_missing.state.authorized_baseline_registrar is None
        with TestClient(app_missing) as client_missing:
            missing = client_missing.post("/api/v1/workflows/generate", json=payload, headers=_auth_headers(supabase_auth_env, "alice"))
            assert missing.status_code == 503
            assert missing.json()["detail"]["code"] == "BASELINE_VERIFICATION_UNAVAILABLE"
    finally:
        session_mod.engine.dispose()


def test_invalid_prerequisite_rejected_before_registrar_invocation(monkeypatch, supabase_auth_env):
    """Invalid plan must fail preflight/validation before registrar is invoked (automatic app path)."""

    class ExplodingRegistrar:
        def register(self, envelope):
            raise AssertionError("registrar must not be invoked for invalid prerequisites")

    # malformed/invalid prerequisite (bad digest) should be rejected at preflight (422) before registration.
    bad = analyze_offline(ECHO_PROMPT).model_dump(mode="json")
    bad["baseline_digest"] = "not-a-valid-sha256"
    app = create_app(authorized_baseline_registrar=ExplodingRegistrar())
    with TestClient(app) as client:
        resp = client.post("/api/v1/workflows/generate", json=bad, headers=_auth_headers(supabase_auth_env, "alice"))
        assert resp.status_code == 422
        assert resp.json()["detail"]["code"] == "EXECUTION_PLAN_REJECTED"

    # non-ready plan also fails before registrar.
    not_ready = analyze_offline("Echo user text without LLM and also use LLM to summarize it.").model_dump(mode="json")
    with TestClient(app) as client:
        resp2 = client.post("/api/v1/workflows/generate", json=not_ready, headers=_auth_headers(supabase_auth_env, "alice"))
        assert resp2.status_code == 422
        assert resp2.json()["detail"]["code"] == "EXECUTION_PLAN_REJECTED"

import pytest
from fastapi.testclient import TestClient
from app.main import app

client = TestClient(app)


def test_health_check_endpoint():
    """Verify GET /api/v1/health returns 200 OK and valid health schema."""
    response = client.get("/api/v1/health")
    assert response.status_code == 200

    data = response.json()
    assert data["status"] == "ok"
    assert data["service"] == "AgentForge AI"
    assert data["version"] == "1.0.0"
    assert data["database"] == "connected"
    assert "timestamp" in data
    assert data["details"]["supported_nodes_count"] == 7


def test_root_redirects_to_docs():
    """Verify GET / redirects to /docs."""
    response = client.get("/", follow_redirects=False)
    assert response.status_code in (307, 302)
    assert response.headers["location"] == "/docs"


def test_liveness_succeeds_without_database_query(monkeypatch):
    """Verify /api/v1/health/live returns 200 without querying the database."""
    res = client.get("/api/v1/health/live")
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "alive"
    assert data["database"] == "not_checked"


def test_readiness_returns_503_on_db_failure(client, db_session, monkeypatch):
    """Verify /health/ready and /health return 503 when database connectivity fails."""
    def fail_execute(*args, **kwargs):
        raise RuntimeError("db unavailable")

    monkeypatch.setattr(db_session, "execute", fail_execute)
    for path in ("/api/v1/health/ready", "/api/v1/health"):
        res = client.get(path)
        assert res.status_code == 503
        body = res.json()
        assert body["status"] == "degraded"
        assert body["database"] == "unhealthy"


def test_readiness_checks_alembic_head_on_persistent_sqlite(tmp_path):
    """Verify persistent file SQLite DB returns 503 until migrated to head, then 200."""
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from app.database.migration_runner import run_migrations
    from app.database.session import get_db

    db_file = tmp_path / "readiness check.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    file_engine = create_engine(db_url, connect_args={"check_same_thread": False})
    FileSession = sessionmaker(autocommit=False, autoflush=False, bind=file_engine)

    def override_file_db():
        db = FileSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_file_db
    try:
        with TestClient(app) as tc:
            # Missing alembic_version -> 503
            res_uninit = tc.get("/api/v1/health/ready")
            assert res_uninit.status_code == 503
            assert res_uninit.json()["database"] == "schema_not_ready"

            # Migrate to head -> 200
            run_migrations(target_url=db_url)
            res_ready = tc.get("/api/v1/health/ready")
            assert res_ready.status_code == 200
            assert res_ready.json()["status"] == "ok"
            assert res_ready.json()["details"]["schema_readiness"] == "at_head"
    finally:
        app.dependency_overrides.clear()
        file_engine.dispose()


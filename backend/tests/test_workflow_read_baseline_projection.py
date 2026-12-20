from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.security import get_current_principal
from app.database.session import get_db
from app.main import create_app
from tests.test_baseline_persistence import _offline_plan, _register, _setup_file_db
from tests.test_security import _sign_jwt, supabase_auth_env


def test_workflow_read_projects_the_bound_baseline(tmp_path, supabase_auth_env):
    _, engine, sessions = _setup_file_db(tmp_path)
    key = supabase_auth_env["priv1"]
    headers = {"Authorization": "Bearer " + _sign_jwt(key, sub="projection-owner")}
    outsider = {"Authorization": "Bearer " + _sign_jwt(key, sub="projection-outsider")}
    principal = get_current_principal(headers["Authorization"])
    baseline_id, digest = _register(sessions, _offline_plan(), principal=principal)
    pair = {"baseline_id": baseline_id, "baseline_digest": digest}

    def isolated_db():
        with Session(engine) as db:
            yield db

    app = create_app()
    app.dependency_overrides[get_db] = isolated_db
    try:
        with TestClient(app) as client:
            route = "/api/v1/workflows"
            created = client.post(route, headers=headers, json={
                "name": "Bound", "tags": ["preserved"], "requirements_baseline": pair,
            })
            assert created.status_code == 201, created.text
            workflow = created.json()
            path = f"{route}/{workflow['id']}"
            assert workflow.get("requirements_baseline") == pair
            updated = client.put(path, headers=headers, json={"description": "Edited"})
            assert updated.status_code == 200, updated.text
            assert updated.json()["requirements_baseline"] == pair
            assert updated.json()["active_revision_id"] != workflow["active_revision_id"]
            loaded = client.get(path, headers=headers)
            assert loaded.json()["requirements_baseline"] == pair
            assert loaded.json()["tags"] == ["preserved"]
            assert client.get(path, headers=outsider).status_code in (403, 404)
            legacy = client.post(route, headers=headers, json={"name": "Legacy"})
            assert legacy.status_code == 201
            assert "requirements_baseline" not in legacy.json()
            rows = {row["id"]: row for row in client.get(route, headers=headers).json()}
            assert rows[workflow["id"]]["requirements_baseline"] == pair
            assert "requirements_baseline" not in rows[legacy.json()["id"]]
    finally:
        engine.dispose()

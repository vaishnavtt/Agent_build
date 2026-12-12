"""The foundation does not expose revision actions that require recovery evidence."""

from fastapi.testclient import TestClient

from app.main import create_app


def test_unverified_revision_lifecycle_has_no_public_routes():
    app = create_app()
    with TestClient(app) as client:
        for action in ("promote", "restore"):
            path = f"/api/v1/workflows/workflow/revisions/revision/{action}"
            assert client.post(path, json={}).status_code == 404

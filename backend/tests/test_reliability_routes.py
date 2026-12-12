from app.core.security import get_current_principal
from app.main import app
from tests.conftest import make_test_principal


def _workflow(client):
    response = client.post('/api/v1/workflows', json={'name': 'Reliable', 'nodes': [{'id': 'input'}], 'edges': []})
    assert response.status_code == 201
    return response.json()


def test_reliability_routes_authorize_exact_scope_and_fail_closed(client):
    workflow = _workflow(client)
    body = {'workflow_revision_id': workflow['active_revision_id']}
    for suffix in ('reliability/scenarios', 'reliability/run', 'regression/compare'):
        response = client.post(f"/api/v1/workflows/{workflow['id']}/{suffix}", json=body)
        assert response.status_code == 503
        assert response.json()['detail'].startswith('RELIABILITY_EVIDENCE_UNAVAILABLE:')


def test_reliability_routes_reject_missing_scope_evidence_and_cross_user(client):
    workflow = _workflow(client)
    path = f"/api/v1/workflows/{workflow['id']}/reliability/run"
    assert client.post(path, json={}).status_code == 422
    assert client.post(path, json={'workflow_revision_id': workflow['active_revision_id'], 'scenario_results': []}).status_code == 422
    assert client.post(path, json={'workflow_revision_id': 'wrong-revision'}).status_code == 404
    app.dependency_overrides[get_current_principal] = lambda: make_test_principal('other-user')
    assert client.post(path, json={'workflow_revision_id': workflow['active_revision_id']}).status_code == 403

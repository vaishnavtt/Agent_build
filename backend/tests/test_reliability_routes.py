import pytest

from app.services.member4_execution_adapter import _input_digest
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


def test_registered_scenario_response_matches_frontend_consumer(client):
    from types import SimpleNamespace
    workflow = _workflow(client)
    scenario = SimpleNamespace(case_id="registered-case", definition_digest="a" * 64,
        input_digest=_input_digest({"text": "hello"}), input_payload={"text": "hello"}, typed_assertions=(),
        category="normal", baseline_id="baseline", baseline_digest="b" * 64, status="NOT_RUN")
    app.state.reliability_orchestrator = SimpleNamespace(scenarios=lambda principal, scope: (scenario,))
    try:
        response = client.post(f"/api/v1/workflows/{workflow['id']}/reliability/scenarios",
            json={"workflow_revision_id": workflow['active_revision_id']})
        assert response.status_code == 200
        data = response.json()
        ids = [item['scenario_id'] for group in data['scenarios_by_category'].values() for item in group]
        assert data['workflow_id'] == workflow['id']
        assert data['workflow_revision_id'] == workflow['active_revision_id']
        assert data['total_scenarios'] == len(ids) == len(set(ids)) == 1
        assert ids == ['registered-case']
        item = data['scenarios_by_category']['normal'][0]
        assert item['case_id'] == 'registered-case' and item['status'] == 'NOT_RUN'
        assert item['definition_digest'] == 'a' * 64 and item['input_digest'] == _input_digest({'text': 'hello'})
    finally:
        del app.state.reliability_orchestrator


def test_scenario_route_rejects_duplicate_identity_and_unsupported_category(client):
    from types import SimpleNamespace
    workflow = _workflow(client)
    base = dict(case_id='same', definition_digest='a' * 64, input_digest=_input_digest({}),
                input_payload={}, typed_assertions=(), category='normal', baseline_id='baseline', baseline_digest='b' * 64, status='NOT_RUN')
    scenario = SimpleNamespace(**base)
    path = f"/api/v1/workflows/{workflow['id']}/reliability/scenarios"
    body = {'workflow_revision_id': workflow['active_revision_id']}
    try:
        for items in ((scenario, scenario), (SimpleNamespace(**{**base, 'category': 'unsupported'}),),
                      (SimpleNamespace(**{**base, 'status': 'PASSED'}),),
                      (SimpleNamespace(**{**base, 'case_id': ''}),),
                      (SimpleNamespace(**{**base, 'input_digest': '0' * 64}),)):
            app.state.reliability_orchestrator = SimpleNamespace(scenarios=lambda *_: items)
            assert client.post(path, json=body).status_code == 503
    finally:
        del app.state.reliability_orchestrator


def test_registered_response_schema_rejects_tampering():
    from pydantic import ValidationError
    from app.schemas.reliability import RegisteredReliabilityScenarioResponse
    item = {"scenario_id": "case", "case_id": "case", "definition_digest": "a" * 64,
            "input_digest": "b" * 64, "sample_input": {}, "typed_assertions": [], "status": "NOT_RUN"}
    data = {"kind": "registered_scenarios", "workflow_id": "workflow", "workflow_revision_id": "revision",
            "baseline_id": "baseline", "baseline_digest": "c" * 64, "validation_evidence": None,
            "total_scenarios": 1, "scenarios_by_category": {"normal": [item], "robustness": [], "edge": []}}
    assert RegisteredReliabilityScenarioResponse.model_validate(data).total_scenarios == 1
    for patch in ({"baseline_digest": "A" * 64}, {"baseline_digest": "0" * 63},
                  {"scenarios_by_category": {"normal": [{**item, "definition_digest": "z" * 64}], "robustness": [], "edge": []}},
                  {"scenarios_by_category": {"normal": [{**item, "input_digest": "f" * 65}], "robustness": [], "edge": []}},
                  {"total_scenarios": 2}, {"validation_evidence": True},
                  {"scenarios_by_category": {"normal": [item]}},
                  {"scenarios_by_category": {"normal": [{**item, "case_id": "other"}], "robustness": [], "edge": []}},
                  {"scenarios_by_category": {"normal": [{**item, "status": "PASSED"}], "robustness": [], "edge": []}}):
        with pytest.raises(ValidationError):
            RegisteredReliabilityScenarioResponse.model_validate({**data, **patch})

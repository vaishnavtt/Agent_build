import pytest

from app.services.member4_execution_adapter import _input_digest
from app.services.testing.definition_digest import compute_test_definition_digest
from dataclasses import replace
from app.core.security import get_current_principal
from app.main import app
from tests.conftest import make_test_principal
from tests.test_receipt_verification import setup
from app.services.reliability.revision_scenarios import RevisionScenarioService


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


def test_registered_scenario_response_matches_frontend_consumer(client, setup, monkeypatch):
    from types import SimpleNamespace
    workflow = _workflow(client)
    calls = []
    class Baselines:
        def read_revision_baseline(self, principal, *, workflow_id, workflow_revision_id):
            calls.append((principal.principal_id, workflow_id, workflow_revision_id))
            return setup.readers.baseline.requirements_reference
    class Definitions:
        def read_registered_definitions(self, principal, **kwargs):
            assert set(kwargs) == {"workflow_id", "workflow_revision_id", "baseline_id", "baseline_digest"}
            return (setup.failed,)
    monkeypatch.setattr(app.state, "revision_scenario_service", RevisionScenarioService(Baselines(), Definitions()), raising=False)
    response = client.post(f"/api/v1/workflows/{workflow['id']}/reliability/scenarios",
        json={"workflow_revision_id": workflow['active_revision_id']})
    assert response.status_code == 200
    data = response.json()
    assert data['total_scenarios'] == 1
    item, = data['scenarios_by_category']['normal']
    assert item['scenario_id'] == setup.failed.case.test_case_id
    assert item['definition_revision_id'] == setup.failed.reference.definition_revision_id
    assert item['definition_digest'] == setup.failed.digest
    assert item['input_digest'] == _input_digest(setup.failed.case.sample_input)
    assert item['status'] == 'NOT_RUN' and data['validation_evidence'] is None
    assert calls == [(make_test_principal().principal_id, workflow['id'], workflow['active_revision_id'])]


def test_scenario_route_rejects_duplicate_identity_and_unsupported_category(client, setup, monkeypatch):
    workflow = _workflow(client)
    class Baselines:
        def read_revision_baseline(self, *args, **kwargs): return setup.readers.baseline.requirements_reference
    class Definitions:
        items = ()
        def read_registered_definitions(self, *args, **kwargs): return self.items
    source = Definitions()
    monkeypatch.setattr(app.state, 'revision_scenario_service', RevisionScenarioService(Baselines(), source), raising=False)
    path = f"/api/v1/workflows/{workflow['id']}/reliability/scenarios"
    body = {'workflow_revision_id': workflow['active_revision_id']}
    source.items = (setup.failed, setup.failed)
    assert client.post(path, json=body).status_code == 503
    source.items = (None,)
    assert client.post(path, json=body).status_code == 503
    bad_category = setup.failed.case.model_copy(update={"category": "unsupported"})
    source.items = (replace(setup.failed, case=bad_category, digest=compute_test_definition_digest(bad_category)),)
    assert client.post(path, json=body).status_code == 503
    bad_status = setup.failed.case.model_copy(update={"status": "PASSED"})
    source.items = (replace(setup.failed, case=bad_status),)
    assert client.post(path, json=body).status_code == 503
    bad_input = setup.failed.case.model_copy(update={"sample_input": {"text": float("nan")}})
    source.items = (replace(setup.failed, case=bad_input),)
    assert client.post(path, json=body).status_code == 503


def test_registered_response_schema_rejects_tampering():
    from pydantic import ValidationError
    from app.schemas.reliability import RegisteredReliabilityScenarioResponse
    item = {"scenario_id": "case", "case_id": "case", "definition_revision_id": "def-1", "definition_digest": "a" * 64,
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


def test_authoritative_empty_scenarios_are_distinct_from_unavailable(client, setup, monkeypatch):
    workflow = _workflow(client)
    class Baselines:
        def read_revision_baseline(self, principal, **kwargs):
            return setup.readers.baseline.requirements_reference
    class Definitions:
        def read_registered_definitions(self, principal, **kwargs): return ()
    monkeypatch.setattr(app.state, "revision_scenario_service", RevisionScenarioService(Baselines(), Definitions()), raising=False)
    path = f"/api/v1/workflows/{workflow['id']}/reliability/scenarios"
    response = client.post(path, json={"workflow_revision_id": workflow["active_revision_id"]})
    assert response.status_code == 200
    data = response.json()
    assert data['total_scenarios'] == 0 and data['validation_evidence'] is None
    assert all(not items for items in data['scenarios_by_category'].values())
    assert client.post(f"/api/v1/workflows/{workflow['id']}/reliability/run",
        json={"workflow_revision_id": workflow["active_revision_id"]}).status_code == 503
    app.dependency_overrides[get_current_principal] = lambda: make_test_principal("other-user")
    assert client.post(path, json={"workflow_revision_id": workflow["active_revision_id"]}).status_code == 403


def test_revision_scenario_provider_denial_and_missing_pair_fail_closed(client, monkeypatch):
    workflow = _workflow(client)
    path = f"/api/v1/workflows/{workflow['id']}/reliability/scenarios"
    class Baselines:
        def read_revision_baseline(self, principal, **kwargs): return None
    class Definitions:
        def read_registered_definitions(self, principal, **kwargs):
            pytest.fail("Missing authoritative baseline must stop before definitions")
    monkeypatch.setattr(app.state, "revision_scenario_service", RevisionScenarioService(Baselines(), Definitions()), raising=False)
    assert client.post(path, json={"workflow_revision_id": workflow["active_revision_id"]}).status_code == 503

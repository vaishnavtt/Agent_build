import pytest

from app.services.member4_execution_adapter import _input_digest
from app.core.security import get_current_principal
from app.main import app
from tests.conftest import make_test_principal
from tests.test_receipt_verification import setup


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
    from dataclasses import replace
    from app.services.repair.recovery_contracts import BaselineTest
    from app.services.reliability.revision_scenarios import RevisionDefinitionInventory, RevisionScenarioService
    from app.services.testing.definition_digest import compute_test_definition_digest
    workflow = _workflow(client)
    case = setup.failed.case.model_copy(deep=True, update={
        'test_case_id': 'registered-case', 'sample_input': {'text': 'hello'}})
    definition = replace(setup.failed,
                         reference=BaselineTest(test_id='registered-case', definition_revision_id=setup.failed.reference.definition_revision_id),
                         case=case, digest=compute_test_definition_digest(case))
    class Baselines:
        def read_revision_baseline(self, principal, *, workflow_id, workflow_revision_id):
            return setup.readers.baseline.requirements_reference
    class Definitions:
        def read_registered_definitions(self, principal, *, workflow_id, workflow_revision_id, baseline_id, baseline_digest):
            return RevisionDefinitionInventory(principal.principal_id, workflow_id, workflow_revision_id,
                                               baseline_id, baseline_digest, (definition,), True)
    monkeypatch.setattr(app.state, 'revision_scenario_service', RevisionScenarioService(Baselines(), Definitions()), raising=False)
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
    assert item['definition_digest'] == compute_test_definition_digest(case) and item['input_digest'] == _input_digest({'text': 'hello'})


def test_scenario_route_rejects_duplicate_identity_and_unsupported_category(client, setup, monkeypatch):
    from dataclasses import replace
    from app.services.repair.recovery_contracts import BaselineTest
    from app.services.reliability.revision_scenarios import RevisionDefinitionInventory, RevisionScenarioService
    from app.services.testing.definition_digest import compute_test_definition_digest

    workflow = _workflow(client)
    original = setup.failed
    class Baselines:
        def read_revision_baseline(self, principal, *, workflow_id, workflow_revision_id):
            return setup.readers.baseline.requirements_reference
    class Definitions:
        items = ()
        calls = 0
        def read_registered_definitions(self, principal, *, workflow_id, workflow_revision_id, baseline_id, baseline_digest):
            self.calls += 1
            return RevisionDefinitionInventory(principal.principal_id, workflow_id, workflow_revision_id,
                                               baseline_id, baseline_digest, self.items, True)

    provider = Definitions()
    monkeypatch.setattr(app.state, 'revision_scenario_service', RevisionScenarioService(Baselines(), provider), raising=False)
    unsupported_case = original.case.model_copy(deep=True, update={'category': 'invalid'})
    unsupported = replace(original, case=unsupported_case, digest=compute_test_definition_digest(unsupported_case))
    executed = replace(original, case=original.case.model_copy(deep=True, update={'status': 'PASSED'}))
    empty_case = original.case.model_copy(deep=True, update={'test_case_id': ''})
    empty = replace(original, case=empty_case, digest=compute_test_definition_digest(empty_case),
                    reference=BaselineTest.model_construct(test_id='', definition_revision_id=original.reference.definition_revision_id))
    substituted_digest = replace(original, digest='0' * 64)
    invalid_input = replace(original, case=original.case.model_copy(deep=True, update={'sample_input': {'value': float('nan')}}))
    path = f"/api/v1/workflows/{workflow['id']}/reliability/scenarios"
    body = {'workflow_revision_id': workflow['active_revision_id']}
    for items in ((original, original), (unsupported,), (executed,), (empty,), (substituted_digest,), (invalid_input,)):
        provider.items = items
        response = client.post(path, json=body)
        assert response.status_code == 503
        assert response.json()['detail'] == 'SCENARIO_EVIDENCE_INVALID'
    assert provider.calls == 6


def test_registered_response_schema_rejects_tampering():
    from pydantic import ValidationError
    from app.schemas.reliability import RegisteredReliabilityScenarioResponse
    item = {"scenario_id": "case", "case_id": "case", "definition_revision_id": "revision-1", "definition_digest": "a" * 64,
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

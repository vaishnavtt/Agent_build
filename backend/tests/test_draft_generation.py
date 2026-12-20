from app.core.security import get_current_principal
from app.main import app
from tests.conftest import make_test_principal
from tests.test_structural_validator import _valid_nodes, _valid_edges

def create_workflow(client):
    response = client.post('/api/v1/workflows', json={'name': 'Draft fixture', 'description': 'Keep the original requirement', 'nodes': _valid_nodes(), 'edges': _valid_edges()})
    assert response.status_code == 201
    return response.json()

def test_generate_unregistered_drafts_and_scenarios(client):
    wf = create_workflow(client)
    response = client.post(f"/api/v1/workflows/{wf['id']}/tests/generate", json={'workflow_revision_id': wf['active_revision_id']})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['kind'] == 'unregistered_drafts'
    assert body['workflow_revision_id'] == wf['active_revision_id']
    assert body['requirement_used'] == 'Keep the original requirement'
    assert body['authoritative_requirement_binding'] is False
    assert {'normal', 'invalid', 'edge'} <= {case['category'] for case in body['test_cases']}
    assert all(case['status'] == 'NOT_RUN' for case in body['test_cases'])
    assert set(body['scenarios_by_category']) == {'normal', 'robustness', 'edge'}
    assert all(case['status'] == 'NOT_RUN' for group in body['scenarios_by_category'].values() for case in group)

def test_structured_requirements_and_typed_assertions(client):
    wf = create_workflow(client)
    criteria = {'id': 'AC1', 'requirement_id': 'REQ-1', 'criteria': 'Score between zero and 100', 'min_value': 0, 'max_value': 100}
    request = {'workflow_revision_id': wf['active_revision_id'], 'structured_requirements': {'project_objective': 'Keep this objective', 'acceptance_criteria': [criteria]}}
    response = client.post(f"/api/v1/workflows/{wf['id']}/tests/generate", json=request)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['requirement_source'] == 'caller_provided_structured'
    assert body['requirement_used'] == 'Keep the original requirement'
    case = next(case for case in body['test_cases'] if case['criterion_id'] == 'AC1')
    assert case['requirement_id'] == 'REQ-1'
    assert any(a['assertion_type'] == 'numeric_range' and a['min_value'] == 0 and a['max_value'] == 100 for a in case['typed_assertions'])

def test_scope_validation_and_registered_route_unchanged(client):
    wf = create_workflow(client)
    url = f"/api/v1/workflows/{wf['id']}/tests/generate"
    assert client.post(url, json={'workflow_revision_id': 'missing'}).status_code == 404
    assert client.post(url, json={}).status_code == 422
    assert client.post(f"/api/v1/workflows/{wf['id']}/reliability/scenarios", json={'workflow_revision_id': wf['active_revision_id']}).status_code == 503
    app.dependency_overrides[get_current_principal] = lambda: make_test_principal('other-user')
    assert client.post(url, json={'workflow_revision_id': wf['active_revision_id']}).status_code == 403

def test_invalid_graph_and_malformed_criteria_are_rejected(client):
    bad = client.post('/api/v1/workflows', json={'name': 'invalid', 'nodes': [], 'edges': []}).json()
    assert client.post(f"/api/v1/workflows/{bad['id']}/tests/generate", json={'workflow_revision_id': bad['active_revision_id']}).status_code == 400
    wf = create_workflow(client)
    crit = {'id': 'AC1', 'criteria': 'same'}
    body = {'workflow_revision_id': wf['active_revision_id'], 'structured_requirements': {'acceptance_criteria': [crit, crit]}}
    assert client.post(f"/api/v1/workflows/{wf['id']}/tests/generate", json=body).status_code == 400



def test_test_case_schema_rejects_malformed_category():
    import pytest
    from pydantic import ValidationError
    from app.schemas.testing import TestCaseSchema

    with pytest.raises(ValidationError) as exc:
        TestCaseSchema.model_validate({
            "test_case_id": "case-1",
            "name": "Malformed category",
            "description": "Checks schema validation.",
            "category": "not-a-category",
            "sample_input": {},
            "expected_behavior": "No execution is performed.",
            "status": "NOT_RUN",
        })
    assert [error['loc'] for error in exc.value.errors()] == [('category',)]


def test_draft_api_rejects_generated_passed_status(client, monkeypatch):
    import pytest
    from pydantic import ValidationError
    from app.services.testing.test_case_generator import TestCaseGenerator

    original = TestCaseGenerator.generate_detailed

    def generated_case_with_passed_status(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        result['test_cases'][0] = result['test_cases'][0].model_copy(
            update={'status': 'PASSED'}
        )
        return result

    monkeypatch.setattr(TestCaseGenerator, 'generate_detailed', generated_case_with_passed_status)
    workflow = create_workflow(client)
    with pytest.raises(ValidationError) as exc:
        client.post(
            f"/api/v1/workflows/{workflow['id']}/tests/generate",
            json={'workflow_revision_id': workflow['active_revision_id']},
        )
    assert [error['loc'] for error in exc.value.errors()] == [('status',)]



def test_scenario_drafts_preserve_original_category_and_stable_id_expectations(client):
    for input_type in ('text', 'json', 'file_url'):
        nodes = _valid_nodes()
        nodes[0]['data']['config']['inputType'] = input_type
        created = client.post('/api/v1/workflows', json={
            'name': 'Scenario fixture', 'nodes': nodes, 'edges': _valid_edges(),
        })
        assert created.status_code == 201
        workflow = created.json()
        path = f"/api/v1/workflows/{workflow['id']}/tests/generate"
        request = {'workflow_revision_id': workflow['active_revision_id']}
        first = client.post(path, json=request)
        second = client.post(path, json=request)
        assert first.status_code == second.status_code == 200
        groups = first.json()['scenarios_by_category']
        assert set(groups) == {'normal', 'robustness', 'edge'}
        assert len(groups['normal']) >= 1
        assert len(groups['robustness']) >= 2
        assert len(groups['edge']) >= 2
        ids = [case['scenario_id'] for group in groups.values() for case in group]
        ids_again = [case['scenario_id'] for group in second.json()['scenarios_by_category'].values() for case in group]
        assert ids == ids_again
        assert len(ids) == len(set(ids))
        handling = {'normal': 'SUCCESS', 'robustness': 'SAFE_REJECTION', 'edge': 'GRACEFUL_HANDLING'}
        for category, cases in groups.items():
            for case in cases:
                assert case['category'] == category
                assert case['status'] == 'NOT_RUN'
                assert case['stress_vector']
                assert case['expected_handling'] == handling[category]

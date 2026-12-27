"""Ordinary read-only scenario export with controlled revision-scoped readers."""

from dataclasses import replace
import hashlib
import json

import pytest

from app.main import app
from app.services.repair.recovery_contracts import BaselineTest
from app.services.reliability.revision_scenarios import RevisionDefinitionInventory, RevisionScenarioService
from app.services.testing.definition_digest import compute_test_definition_digest
from tests.test_receipt_verification import setup


class Baselines:
    def __init__(self, value):
        self.value = value
        self.calls = []

    def read_revision_baseline(self, principal, *, workflow_id, workflow_revision_id):
        self.calls.append((workflow_id, workflow_revision_id))
        return self.value


class Definitions:
    def __init__(self, value, *, complete=True):
        self.value = value
        self.complete = complete
        self.calls = []

    def read_registered_definitions(self, principal, *, workflow_id, workflow_revision_id,
                                    baseline_id, baseline_digest):
        self.calls.append((workflow_id, workflow_revision_id, baseline_id, baseline_digest))
        return RevisionDefinitionInventory(principal.principal_id, workflow_id, workflow_revision_id,
                                           baseline_id, baseline_digest, self.value, self.complete)


def test_route_exports_revision_scoped_not_run_definitions(client, setup, monkeypatch):
    workflow = client.post('/api/v1/workflows', json={
        'name': 'Revision scenarios', 'nodes': [{'id': 'input'}], 'edges': []}).json()
    pair = setup.readers.baseline.requirements_reference
    baselines, definitions = Baselines(pair), Definitions(setup.readers.baseline.definitions)
    monkeypatch.setattr(app.state, 'revision_scenario_service',
                        RevisionScenarioService(baselines, definitions), raising=False)
    response = client.post(f"/api/v1/workflows/{workflow['id']}/reliability/scenarios",
                           json={'workflow_revision_id': workflow['active_revision_id']})
    assert response.status_code == 200
    data = response.json()
    cases = [item for group in data['scenarios_by_category'].values() for item in group]
    assert data['total_scenarios'] == len(cases) == 2
    assert data['validation_evidence'] is None
    assert {case['definition_revision_id'] for case in cases} == {
        definition.reference.definition_revision_id for definition in definitions.value}
    assert all(case['status'] == 'NOT_RUN' for case in cases)
    authoritative_inputs = {definition.reference.test_id: definition.case.sample_input
                            for definition in definitions.value}
    for case in cases:
        authoritative_input = authoritative_inputs[case['case_id']]
        canonical = json.dumps(authoritative_input, sort_keys=True, separators=(',', ':'),
                               ensure_ascii=False, allow_nan=False).encode('utf-8')
        assert case['sample_input'] == authoritative_input
        assert case['input_digest'] == hashlib.sha256(canonical).hexdigest()
    assert baselines.calls == [(workflow['id'], workflow['active_revision_id'])]
    assert definitions.calls == [(workflow['id'], workflow['active_revision_id'], *pair)]


@pytest.mark.parametrize('kind', ['missing', 'incomplete', 'unattested', 'duplicate', 'invalid', 'digest'])
def test_unavailable_or_malformed_inventory_returns_503(client, setup, monkeypatch, kind):
    workflow = client.post('/api/v1/workflows', json={
        'name': 'Revision scenarios', 'nodes': [{'id': 'input'}], 'edges': []}).json()
    pair = setup.readers.baseline.requirements_reference
    items = setup.readers.baseline.definitions
    if kind == 'duplicate': items = (items[0], items[0])
    if kind == 'invalid': items = (None,)
    if kind == 'digest': items = (replace(items[0], digest='0' * 64),)
    service = None if kind == 'missing' else RevisionScenarioService(Baselines(pair), Definitions(items, complete=kind != 'incomplete'))
    if kind == 'unattested':
        class Unattested:
            def read_registered_definitions(self, principal, **kwargs):
                return ()
        service = RevisionScenarioService(Baselines(pair), Unattested())
    monkeypatch.setattr(app.state, 'revision_scenario_service', service, raising=False)
    response = client.post(f"/api/v1/workflows/{workflow['id']}/reliability/scenarios",
                           json={'workflow_revision_id': workflow['active_revision_id']})
    assert response.status_code == 503
    if kind == 'missing':
        assert response.json()['detail'].startswith('RELIABILITY_EVIDENCE_UNAVAILABLE:')
    if kind == 'incomplete':
        assert response.json()['detail'] == 'SCENARIO_INVENTORY_INCOMPLETE'
    if kind in {'unattested', 'duplicate', 'invalid', 'digest'}:
        assert response.json()['detail'] == 'SCENARIO_EVIDENCE_INVALID'


@pytest.mark.parametrize('kind', ['unsupported_category', 'response_model'])
def test_projection_and_response_validation_failures_are_invalid(client, setup, monkeypatch, kind):
    workflow = client.post('/api/v1/workflows', json={
        'name': 'Revision scenarios', 'nodes': [{'id': 'input'}], 'edges': []}).json()
    pair = setup.readers.baseline.requirements_reference
    definition = setup.failed
    if kind == 'unsupported_category':
        case = definition.case.model_copy(deep=True, update={'category': 'invalid'})
        definition = replace(definition, case=case, digest=compute_test_definition_digest(case))
    else:
        # The shared identifier accepts an interior newline, whereas the response
        # model's revision-ID pattern rejects it during real model validation.
        definition = replace(definition, reference=BaselineTest(
            test_id=definition.reference.test_id, definition_revision_id='revision\nnext'))
    monkeypatch.setattr(app.state, 'revision_scenario_service',
                        RevisionScenarioService(Baselines(pair), Definitions((definition,))), raising=False)
    response = client.post(f"/api/v1/workflows/{workflow['id']}/reliability/scenarios",
                           json={'workflow_revision_id': workflow['active_revision_id']})
    assert response.status_code == 503
    assert response.json()['detail'] == 'SCENARIO_EVIDENCE_INVALID'


@pytest.mark.parametrize('revision', ['', ' padded ', 'x' * 129])
def test_invalid_definition_revision_is_not_normalized(client, setup, monkeypatch, revision):
    workflow = client.post('/api/v1/workflows', json={
        'name': 'Revision scenarios', 'nodes': [{'id': 'input'}], 'edges': []}).json()
    pair = setup.readers.baseline.requirements_reference
    definition = replace(setup.failed, reference=BaselineTest.model_construct(
        test_id=setup.failed.reference.test_id, definition_revision_id=revision))
    monkeypatch.setattr(app.state, 'revision_scenario_service',
                        RevisionScenarioService(Baselines(pair), Definitions((definition,))), raising=False)
    response = client.post(f"/api/v1/workflows/{workflow['id']}/reliability/scenarios",
                           json={'workflow_revision_id': workflow['active_revision_id']})
    assert response.status_code == 503
    assert response.json()['detail'] == 'SCENARIO_EVIDENCE_INVALID'


def test_confirmed_empty_inventory_keeps_response_envelope(client, setup, monkeypatch):
    workflow = client.post('/api/v1/workflows', json={
        'name': 'Empty revision scenarios', 'nodes': [{'id': 'input'}], 'edges': []}).json()
    pair = setup.readers.baseline.requirements_reference
    monkeypatch.setattr(app.state, 'revision_scenario_service',
                        RevisionScenarioService(Baselines(pair), Definitions(())), raising=False)
    response = client.post(f"/api/v1/workflows/{workflow['id']}/reliability/scenarios",
                           json={'workflow_revision_id': workflow['active_revision_id']})
    assert response.status_code == 200
    data = response.json()
    assert data['total_scenarios'] == 0
    assert data['validation_evidence'] is None
    assert data['scenarios_by_category'] == {'normal': [], 'robustness': [], 'edge': []}


def test_service_isolates_nested_input_and_assertions(setup):
    record = setup.readers.baseline
    case = record.definitions[0].case
    service = RevisionScenarioService(Baselines(record.requirements_reference), Definitions(record.definitions))
    result = service.scenarios(setup.principal, workflow_id=setup.scope.workflow_id,
                               workflow_revision_id=setup.scope.workflow_revision_id)
    assert result is not None
    result.definitions[0].case.sample_input['text'] = 'changed'
    result.definitions[0].case.typed_assertions[0].required_fields.append('changed')
    assert case.sample_input['text'] == 'echo'
    assert 'changed' not in case.typed_assertions[0].required_fields


def test_unconfigured_readers_are_unavailable(setup):
    assert RevisionScenarioService(None, None).scenarios(
        setup.principal, workflow_id=setup.scope.workflow_id,
        workflow_revision_id=setup.scope.workflow_revision_id) is None

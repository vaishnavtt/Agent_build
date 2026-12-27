"""Ordinary M5 composition tests with controlled M1/M4 interface doubles."""

from types import SimpleNamespace

from app.services.reliability.revision_baseline_adapter import RevisionBaselineAdapter
from app.services.reliability.revision_scenarios import RevisionDefinitionInventory, RevisionScenarioService
from tests.test_receipt_verification import setup


class Revisions:
    def __init__(self, pair):
        self.pair = pair

    def get_authorized_revision(self, principal, workflow_id, revision_id):
        return SimpleNamespace(id=revision_id, workflow_id=workflow_id, is_candidate=False,
                               requirements_baseline={'baseline_id': self.pair[0], 'baseline_digest': self.pair[1]})


class Baselines:
    def __init__(self, pair):
        self.pair = pair
        self.principal = None

    def get_revision_bound_pair(self, workflow_id, revision_id):
        return self.pair

    def authoritative_baseline_lookup(self, *, baseline_id, baseline_digest, principal):
        self.principal = principal
        return SimpleNamespace(baseline_id=baseline_id, baseline_digest=baseline_digest)


def test_existing_revision_and_baseline_read_interfaces_compose(setup):
    pair = setup.readers.baseline.requirements_reference
    baselines = Baselines(pair)
    reader = RevisionBaselineAdapter(Revisions(pair), baselines)
    assert reader.read_revision_baseline(
        setup.principal, workflow_id=setup.scope.workflow_id,
        workflow_revision_id=setup.scope.workflow_revision_id) == pair
    assert baselines.principal is setup.principal


def test_missing_baseline_binding_remains_unavailable(setup):
    pair = setup.readers.baseline.requirements_reference
    reader = RevisionBaselineAdapter(Revisions(pair), Baselines(None))
    assert reader.read_revision_baseline(
        setup.principal, workflow_id=setup.scope.workflow_id,
        workflow_revision_id=setup.scope.workflow_revision_id) is None


def test_composed_reader_supplies_existing_scenario_service(setup):
    pair = setup.readers.baseline.requirements_reference
    reader = RevisionBaselineAdapter(Revisions(pair), Baselines(pair))

    class Definitions:
        def read_registered_definitions(self, principal, *, workflow_id, workflow_revision_id,
                                        baseline_id, baseline_digest):
            return RevisionDefinitionInventory(principal.principal_id, workflow_id, workflow_revision_id,
                                               baseline_id, baseline_digest,
                                               setup.readers.baseline.definitions, True)

    result = RevisionScenarioService(reader, Definitions()).scenarios(
        setup.principal, workflow_id=setup.scope.workflow_id,
        workflow_revision_id=setup.scope.workflow_revision_id)
    assert result is not None
    assert (result.baseline_id, result.baseline_digest) == pair
    assert len(result.definitions) == 2

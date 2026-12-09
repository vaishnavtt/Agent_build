"""Member 3 graph transformations preserve an unverified producer baseline reference."""

import json

import pytest

from app.schemas.workflow import WorkflowCreate
from app.services.workflow.generator import workflow_generator as generator
from app.services.workflow.member2_ingress import prepare_official_plan
from app.services.workflow.modifier import workflow_modifier as modifier
from app.services.workflow.repair import apply_repair
from app.services.workflow.versioning import compare_workflows, rollback_to_version
from tests.test_member2_public_generation import isolated_client, producer_body
from tests.test_repair_policy import _base_patch


@pytest.fixture
def generated():
    plan = json.loads(producer_body())
    pair = {key: plan[key] for key in ("baseline_id", "baseline_digest")}
    prepared, connections = prepare_official_plan(plan)
    assert prepared["requirements_baseline"] == pair
    return generator.generate(prepared, explicit_connections=connections), pair


def test_serialization_and_graph_round_trips_keep_producer_reference(generated):
    workflow, pair = generated
    canonical = generator.to_workflow_definition(workflow)
    assert canonical["metadata"]["requirements_baseline"] == pair
    assert generator.from_workflow_definition(canonical).requirements_baseline.model_dump() == pair
    assert json.loads(workflow.model_dump_json())["requirements_baseline"] == pair

    for graph in (workflow, workflow.model_dump(), canonical):
        payload = generator.to_react_flow(graph)
        assert payload["requirements_baseline"] == pair
        payload["nodes"][0]["position"]["x"] += 10
        restored = generator.from_react_flow(payload)
        assert restored.requirements_baseline.model_dump() == pair
        assert restored.edges == workflow.edges
        assert restored.nodes[0].position.x == workflow.nodes[0].position.x + 10


@pytest.mark.parametrize("canonical", [False, True])
def test_react_flow_http_round_trip(isolated_client, generated, canonical):
    client, _ = isolated_client
    workflow, pair = generated
    body = generator.to_workflow_definition(workflow) if canonical else workflow.model_dump()
    response = client.post("/api/v1/workflows/to-react-flow", json=body)
    assert response.status_code == 200
    payload = response.json()
    assert payload["requirements_baseline"] == pair
    response = client.post("/api/v1/workflows/from-react-flow", json=payload)
    assert response.status_code == 200
    assert response.json()["requirements_baseline"] == pair


def test_graph_edits_and_controlled_repair_keep_reference(generated):
    workflow, pair = generated
    original = workflow.model_dump()
    updated = modifier.update_node_config(workflow, "node_T2", {"temperature": 0.1})
    layout = modifier.update_node(updated, "node_T2", position=(80, 90))
    extra = dict(updated.edges[0].model_dump(), id="context-link", targetHandle="context")
    connected = modifier.add_edge(layout, extra)
    restored = modifier.remove_edge(connected, "context-link")
    repaired = apply_repair(_base_patch(workflow), modifier)
    for candidate in (updated, layout, connected, restored, repaired):
        assert candidate.requirements_baseline.model_dump() == pair
    assert workflow.model_dump() == original


def test_comparison_and_rollback_keep_target_reference(generated):
    current, pair = generated
    # Synthetic digest change for comparison. No authoritative lookup is implied.
    changed = dict(pair, baseline_digest="a" * 64)
    target = WorkflowCreate.model_validate(dict(current.model_dump(), requirements_baseline=changed))
    assert compare_workflows(current, target).metadata_changes["requirements_baseline"] == {
        "before": pair, "after": changed,
    }
    restored, _ = rollback_to_version(current, target)
    assert restored.requirements_baseline.model_dump() == changed
    assert current.requirements_baseline.model_dump() == pair


@pytest.mark.parametrize("value", [None, {"baseline_id": "bl-0123456789abcdef"}, {
    "baseline_id": "bl-0123456789abcdef", "baseline_digest": "a" * 64
}])
def test_patch_cannot_inject_replace_or_remove_reference(generated, value):
    workflow, _ = generated
    historical = WorkflowCreate.model_validate(workflow.model_dump(exclude={"requirements_baseline"}))
    for source in (workflow, historical):
        original = source.model_dump()
        with pytest.raises(ValueError, match="baseline"):
            modifier.apply_patch(source, {"requirements_baseline": value})
        with pytest.raises(ValueError):
            apply_repair(_base_patch(source, requirements_baseline=value), modifier)
        assert source.model_dump() == original


def test_historical_graph_serializes_without_reference(generated):
    workflow, _ = generated
    historical = WorkflowCreate.model_validate(workflow.model_dump(exclude={"requirements_baseline"}))
    assert "requirements_baseline" not in historical.model_dump()
    assert "requirements_baseline" not in generator.to_workflow_definition(historical)["metadata"]
    assert "requirements_baseline" not in generator.to_react_flow(historical)
    assert generator.from_react_flow(generator.to_react_flow(historical)).requirements_baseline is None


def test_controlled_repair_rejects_modifier_that_drops_reference(generated):
    workflow, _ = generated
    original = workflow.model_dump()

    class BaselineDroppingModifier:
        def apply_patch(self, candidate, patch):
            modified, diff = modifier.apply_patch(candidate, patch)
            return WorkflowCreate.model_validate(modified.model_dump(exclude={"requirements_baseline"})), diff

    with pytest.raises(ValueError, match="requirements_baseline"):
        apply_repair(_base_patch(workflow), BaselineDroppingModifier())
    assert workflow.model_dump() == original


@pytest.mark.parametrize("value", [None, {}, {"baseline_digest": "a" * 64}])
def test_import_rejects_incomplete_reference(generated, value):
    workflow, _ = generated
    canonical = generator.to_workflow_definition(workflow)
    canonical["metadata"]["requirements_baseline"] = value
    with pytest.raises(ValueError):
        generator.from_workflow_definition(canonical)
    payload = generator.to_react_flow(workflow)
    payload["requirements_baseline"] = value
    with pytest.raises(ValueError):
        generator.from_react_flow(payload)

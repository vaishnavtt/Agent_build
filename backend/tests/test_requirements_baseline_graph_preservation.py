"""Member 2 Requirements Baseline & Graph Preservation Regression Tests (Integration Branch)."""

import copy

import pytest

from app.schemas.requirement_analysis import BaselineReference
from app.services.baseline_payload import (
    BaselineMutationError,
    BaselineReferenceError,
    assert_baseline_preserved_across_stages,
    extract_baseline_reference_from_canonical_graph,
    extract_baseline_reference_from_flat_dto,
    extract_baseline_reference_from_react_flow,
    validate_baseline_reference,
)
from app.services.requirement_analysis_service import RequirementAnalysisService
from app.services.workflow.generator import WorkflowGenerator
from app.services.workflow.member2_ingress import prepare_official_plan


SYNTHETIC_TEST_BASELINE = {
    "baseline_id": "test-baseline-id-01",
    "baseline_digest": "test-baseline-digest-01",
}

PUBLISHED_TEST_BASELINE = {
    "baseline_id": "bl-0123456789abcdef",
    "baseline_digest": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
}


def test_1_flat_dto_validation_accepts_approved_structure():
    flat_dto = {
        "name": "Echo Workflow",
        "nodes": [],
        "edges": [],
        "requirements_baseline": dict(PUBLISHED_TEST_BASELINE),
    }
    ref = extract_baseline_reference_from_flat_dto(flat_dto, strict_published_format=True)
    assert ref is not None
    assert ref.model_dump() == PUBLISHED_TEST_BASELINE


@pytest.mark.parametrize(
    "bad_ref",
    [
        None,
        {},
        {"baseline_id": "", "baseline_digest": "x" * 64},
        {"baseline_id": "   ", "baseline_digest": "x" * 64},
        {"baseline_id": "bl-0123456789abcdef"},
        {"baseline_digest": "0" * 64},
        {"baseline_id": "bl-0123456789abcdef", "baseline_digest": "0" * 64, "extra": "forbidden"},
    ],
)
def test_2_mandatory_fields_reject_missing_empty_and_extra_keys(bad_ref):
    with pytest.raises(BaselineReferenceError):
        validate_baseline_reference(bad_ref, require_presence=True)


def test_3_published_format_enforcement_matches_confirmed_m2_patterns():
    with pytest.raises(BaselineReferenceError):
        validate_baseline_reference(SYNTHETIC_TEST_BASELINE, strict_published_format=True)

    valid = validate_baseline_reference(PUBLISHED_TEST_BASELINE, strict_published_format=True)
    assert valid.model_dump() == PUBLISHED_TEST_BASELINE


def test_4_canonical_graph_placement_forbids_root_and_enforces_metadata():
    valid_canonical = {
        "schemaVersion": "1.0.0",
        "metadata": {
            "id": "wf-1",
            "name": "Echo",
            "requirements_baseline": dict(PUBLISHED_TEST_BASELINE),
        },
        "nodes": [],
        "edges": [],
    }
    ref = extract_baseline_reference_from_canonical_graph(valid_canonical, strict_published_format=True)
    assert ref.model_dump() == PUBLISHED_TEST_BASELINE

    invalid_root_canonical = copy.deepcopy(valid_canonical)
    invalid_root_canonical["requirements_baseline"] = dict(PUBLISHED_TEST_BASELINE)
    with pytest.raises(BaselineReferenceError, match="never at root"):
        extract_baseline_reference_from_canonical_graph(invalid_root_canonical)


def test_5_transformation_pipeline_preserves_reference_without_regeneration_or_replacement():
    flat_dto = {"name": "Echo", "requirements_baseline": dict(PUBLISHED_TEST_BASELINE)}
    react_flow = {"name": "Echo", "requirements_baseline": dict(PUBLISHED_TEST_BASELINE), "nodes": [], "edges": []}
    canonical = {"schemaVersion": "1.0.0", "metadata": {"requirements_baseline": dict(PUBLISHED_TEST_BASELINE)}}
    reloaded = copy.deepcopy(canonical)

    preserved = assert_baseline_preserved_across_stages(
        flat_dto=flat_dto,
        react_flow=react_flow,
        canonical_graph=canonical,
        reloaded_graph=reloaded,
        strict_published_format=True,
    )
    assert isinstance(preserved, BaselineReference)
    assert preserved.model_dump() == PUBLISHED_TEST_BASELINE

    mutated_canonical = copy.deepcopy(canonical)
    mutated_canonical["metadata"]["requirements_baseline"]["baseline_digest"] = "f" * 64
    with pytest.raises(BaselineMutationError):
        assert_baseline_preserved_across_stages(
            flat_dto=flat_dto,
            react_flow=react_flow,
            canonical_graph=mutated_canonical,
            reloaded_graph=reloaded,
            strict_published_format=True,
        )


def test_6_execution_plan_1_1_0_and_integrated_member3_generator_preservation():
    svc = RequirementAnalysisService()
    plan = svc.analyze_requirements(
        "Build an echo workflow for pasted text in raw_text format with no Document Reader, "
        "no LLM, no tools, no Human Approval, and no external effects.",
        offline=True,
    )
    assert plan.schema_version == "1.1.0"
    assert plan.contract_version == "1.1.0"
    published_pair = {"baseline_id": plan.baseline_id, "baseline_digest": plan.baseline_digest}
    validate_baseline_reference(published_pair, strict_published_format=True)

    prepared, explicit_connections = prepare_official_plan(plan.model_dump(mode="json"))
    gen = WorkflowGenerator()
    wf_flat = gen.generate(prepared, explicit_connections=explicit_connections)
    wf_rf = gen.to_react_flow(wf_flat)
    wf_canon = gen.to_workflow_definition(wf_flat)
    wf_reloaded = gen.from_workflow_definition(wf_canon).model_dump(mode="json")

    preserved = assert_baseline_preserved_across_stages(
        flat_dto=wf_flat.model_dump(mode="json"),
        react_flow=wf_rf,
        canonical_graph=wf_canon,
        reloaded_graph=wf_reloaded,
        strict_published_format=True,
    )
    assert preserved.model_dump() == published_pair


@pytest.mark.parametrize("placement", ["nested", "duplicate", "conflicting"])
def test_react_flow_import_rejects_noncanonical_baseline_placement(placement):
    from app.services.workflow.generator import workflow_generator

    payload = {"metadata": {"requirements_baseline": dict(PUBLISHED_TEST_BASELINE)}}
    if placement != "nested":
        payload["requirements_baseline"] = dict(PUBLISHED_TEST_BASELINE)
    if placement == "conflicting":
        payload["requirements_baseline"]["baseline_digest"] = "f" * 64

    with pytest.raises(ValueError, match="React Flow baseline must appear only at the top level"):
        workflow_generator.from_react_flow(payload)


@pytest.mark.parametrize(
    ("node_type", "inputs", "outputs"),
    [
        ("Input", [], ["output"]),
        ("LLM", ["prompt", "context"], ["response", "tokens"]),
        ("Document Reader", ["filePath"], ["content", "metadata"]),
        ("Tool", ["params"], ["result", "error"]),
        ("Condition", ["input"], ["true", "false"]),
        ("Human Approval", ["payload"], ["approved", "rejected"]),
        ("Output", ["input"], []),
    ],
)
def test_component_registry_ports_survive_react_flow_export(node_type, inputs, outputs):
    from app.schemas.canonical_workflow import WorkflowCreate, WorkflowNodeSchema
    from app.services.workflow.components import component_library

    component = component_library.get(node_type)
    assert component is not None
    assert component.defaultInputs == inputs
    assert component.defaultOutputs == outputs
    node = WorkflowNodeSchema(
        id="stable-node",
        type=node_type,
        name=node_type,
        position={"x": 0, "y": 0},
        config=component.validate_config(component.defaultConfig),
        inputHandles=inputs,
        outputHandles=outputs,
    )
    canvas = WorkflowGenerator().to_react_flow(WorkflowCreate(name=node_type, nodes=[node]))
    rendered = canvas["nodes"][0]
    assert rendered["id"] == node.id
    assert rendered["data"]["inputHandles"] == inputs
    assert rendered["data"]["outputHandles"] == outputs
    assert rendered["data"]["config"] == node.config

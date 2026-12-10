"""Regression tests for baseline reference validation & graph preservation (Phases 5 & 6)."""

import copy
import json
import subprocess
import sys
import types
from pathlib import Path

import pytest

from app.schemas.requirement_analysis import BaselineReference
from app.services.baseline_service import (
    BaselineMutationError,
    BaselineReferenceError,
    assert_baseline_preserved_across_stages,
    extract_baseline_reference_from_canonical_graph,
    extract_baseline_reference_from_flat_dto,
    extract_baseline_reference_from_react_flow,
    validate_baseline_reference,
)
from app.services.requirement_analysis_service import RequirementAnalysisService


# Explicitly synthetic test reference (NOT a real authoritative Member 1 baseline)
SYNTHETIC_TEST_BASELINE = {
    "baseline_id": "test-baseline-id",
    "baseline_digest": "test-baseline-digest",
}


def test_1_flat_dto_validation_accepts_approved_structure():
    flat_dto = {
        "name": "Echo Workflow",
        "nodes": [],
        "edges": [],
        "requirements_baseline": dict(SYNTHETIC_TEST_BASELINE),
    }
    ref = extract_baseline_reference_from_flat_dto(flat_dto)
    assert isinstance(ref, BaselineReference)
    assert ref.model_dump() == SYNTHETIC_TEST_BASELINE


@pytest.mark.parametrize(
    "bad_ref",
    [
        None,
        {},
        {"baseline_id": "test-baseline-id"},
        {"baseline_digest": "test-baseline-digest"},
        {"baseline_id": "", "baseline_digest": "test-baseline-digest"},
        {"baseline_id": "   ", "baseline_digest": "test-baseline-digest"},
        {"baseline_id": "test-baseline-id", "baseline_digest": ""},
        {"baseline_id": "test-baseline-id", "baseline_digest": "   "},
        {"baseline_id": " test-baseline-id ", "baseline_digest": "test-baseline-digest"},
        {"baseline_id": "test-baseline-id", "baseline_digest": "test-baseline-digest", "extra": "bad"},
    ],
)
def test_2_mandatory_fields_reject_missing_empty_and_extra_keys(bad_ref):
    with pytest.raises(BaselineReferenceError):
        validate_baseline_reference(bad_ref, require_presence=True)


def test_3_published_format_enforcement_matches_confirmed_m2_patterns():
    # Synthetic non-hex test reference fails strict published format check
    with pytest.raises(BaselineReferenceError):
        validate_baseline_reference(SYNTHETIC_TEST_BASELINE, strict_published_format=True)

    # Actual published Member 2 echo format passes strict check
    valid_published = {
        "baseline_id": "bl-cfcce7d439f725a5",
        "baseline_digest": "cfcce7d439f725a5a315a03369d4c3814c0ba5f8892450b7f4fa3f1afebf9959",
    }
    ref = validate_baseline_reference(valid_published, strict_published_format=True)
    assert ref.baseline_id == valid_published["baseline_id"]
    assert ref.baseline_digest == valid_published["baseline_digest"]


def test_4_canonical_graph_placement_forbids_root_and_enforces_metadata():
    valid_canonical = {
        "schemaVersion": "1.0.0",
        "metadata": {
            "id": "wf-1",
            "name": "Echo Workflow",
            "requirements_baseline": dict(SYNTHETIC_TEST_BASELINE),
        },
        "nodes": [],
        "edges": [],
    }
    canon_ref = extract_baseline_reference_from_canonical_graph(valid_canonical)
    assert canon_ref.model_dump() == SYNTHETIC_TEST_BASELINE

    invalid_root_canonical = copy.deepcopy(valid_canonical)
    invalid_root_canonical["requirements_baseline"] = dict(SYNTHETIC_TEST_BASELINE)
    with pytest.raises(BaselineReferenceError, match="metadata"):
        extract_baseline_reference_from_canonical_graph(invalid_root_canonical)


def test_5_transformation_pipeline_preserves_reference_without_regeneration_or_replacement():
    flat_dto = {"name": "Echo", "requirements_baseline": dict(SYNTHETIC_TEST_BASELINE)}
    react_flow = {"name": "Echo", "requirements_baseline": dict(SYNTHETIC_TEST_BASELINE), "nodes": [], "edges": []}
    canonical = {"schemaVersion": "1.0.0", "metadata": {"requirements_baseline": dict(SYNTHETIC_TEST_BASELINE)}}
    reloaded = copy.deepcopy(canonical)

    preserved = assert_baseline_preserved_across_stages(
        flat_dto=flat_dto,
        react_flow=react_flow,
        canonical_graph=canonical,
        reloaded_graph=reloaded,
    )
    assert preserved.model_dump() == SYNTHETIC_TEST_BASELINE

    # Mutated digest MUST fail with BaselineMutationError
    mutated_canonical = copy.deepcopy(canonical)
    mutated_canonical["metadata"]["requirements_baseline"]["baseline_digest"] = "mutated-digest"
    with pytest.raises(BaselineMutationError, match="digest mismatch"):
        assert_baseline_preserved_across_stages(
            flat_dto=flat_dto,
            react_flow=react_flow,
            canonical_graph=mutated_canonical,
        )

    # Silent identity replacement MUST fail with BaselineMutationError
    replaced_rf = copy.deepcopy(react_flow)
    replaced_rf["requirements_baseline"]["baseline_id"] = "silently-replaced-id"
    with pytest.raises(BaselineMutationError, match="silently replaced"):
        assert_baseline_preserved_across_stages(
            flat_dto=flat_dto,
            react_flow=replaced_rf,
            canonical_graph=canonical,
        )


def test_6_execution_plan_1_1_0_and_member3_carrier_compatibility():
    svc = RequirementAnalysisService()
    plan = svc.analyze_requirements(
        "Build an echo workflow for pasted text in raw_text format with no Document Reader, "
        "no LLM, no tools, no Human Approval, and no external effects."
    )
    assert plan.schema_version == "1.1.0"
    assert plan.contract_version == "1.1.0"
    published_pair = {"baseline_id": plan.baseline_id, "baseline_digest": plan.baseline_digest}
    validate_baseline_reference(published_pair, strict_published_format=True)

    # Check against Member 3 published 4995afc implementation if reachable in git objects
    repo_root = Path(__file__).resolve().parents[2]
    rev_check = subprocess.run(
        ["git", "rev-parse", "--verify", "origin/feat/member-3-workflow-generation"],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    if rev_check.returncode != 0:
        pytest.skip("origin/feat/member-3-workflow-generation not present in local git cache")

    m3_sha = rev_check.stdout.strip()
    orig_modules = dict(sys.modules)
    try:
        wf_pkg = types.ModuleType("app.services.workflow")
        wf_pkg.__path__ = []
        sys.modules["app.services.workflow"] = wf_pkg
        for mod_name, path in [
            ("app.schemas.workflow", "backend/app/schemas/workflow.py"),
            ("app.services.workflow.components", "backend/app/services/workflow/components.py"),
            ("app.services.workflow.validator", "backend/app/services/workflow/validator.py"),
            ("app.services.workflow.generator", "backend/app/services/workflow/generator.py"),
            ("app.services.workflow.versioning", "backend/app/services/workflow/versioning.py"),
            ("app.services.workflow.modifier", "backend/app/services/workflow/modifier.py"),
        ]:
            src = subprocess.check_output(["git", "show", f"{m3_sha}:{path}"], cwd=repo_root, text=True)
            mod = types.ModuleType(mod_name)
            exec(src, mod.__dict__)
            sys.modules[mod_name] = mod

        WorkflowGenerator = sys.modules["app.services.workflow.generator"].WorkflowGenerator
        gen = WorkflowGenerator()
        plan_dict = plan.model_dump()
        plan_dict["requirements_baseline"] = dict(published_pair)
        edges = [
            {
                "id": c.id,
                "source": c.source,
                "target": c.target,
                "sourceHandle": c.source_handle,
                "targetHandle": c.target_handle,
                "condition": c.condition,
            }
            for c in plan.connections
        ]
        wf_flat = gen.generate(plan_dict, explicit_connections=edges)
        wf_rf = gen.to_react_flow(wf_flat)
        wf_canon = gen.to_workflow_definition(wf_flat)
        wf_reloaded = gen.from_workflow_definition(wf_canon).model_dump()

        preserved = assert_baseline_preserved_across_stages(
            flat_dto=wf_flat.model_dump(),
            react_flow=wf_rf,
            canonical_graph=wf_canon,
            reloaded_graph=wf_reloaded,
            strict_published_format=True,
        )
        assert preserved.model_dump() == published_pair
    finally:
        # Restore Member 2 modules cleanly
        for k in list(sys.modules.keys()):
            if k not in orig_modules:
                sys.modules.pop(k, None)
            elif sys.modules[k] is not orig_modules[k]:
                sys.modules[k] = orig_modules[k]

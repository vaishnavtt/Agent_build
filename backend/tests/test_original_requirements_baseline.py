"""Regression tests for Member 2 Original Requirements Baseline Producer Contract (Phase 10)."""

import copy
import json
import re
from pathlib import Path

import jsonschema
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database.base import Base
from app.schemas.requirement_analysis import (
    BASELINE_SCHEMA_VERSION,
    EXECUTION_PLAN_COMPATIBILITY_VERSION,
    OriginalRequirementsBaselinePayload,
)
from app.services.baseline_service import (
    BaselineMutationError,
    CanonicalSerializationError,
    RequirementBaselineService,
    build_original_requirements_baseline_payload,
    canonical_json,
    compute_baseline_digests,
    compute_sha256,
)
from app.services.requirement_analysis_service import RequirementAnalysisService


@pytest.fixture
def analyzer():
    return RequirementAnalysisService()


def test_exact_original_prompt_and_exclusions_preserved(analyzer):
    prompt = (
        "Build an echo workflow for pasted text in raw_text format with no Document Reader, "
        "no LLM, no tools, no Human Approval, and no external effects."
    )
    plan = analyzer.analyze_requirements(prompt)
    assert plan.status == "ready"
    assert plan.plan_state == "ready"
    assert plan.is_valid is True
    assert plan.original_text == prompt
    assert plan.source_text_digest == compute_sha256(" ".join(prompt.split()))

    payload = build_original_requirements_baseline_payload(plan)
    assert payload.baseline_schema_version == BASELINE_SCHEMA_VERSION
    assert payload.execution_plan_schema_version == EXECUTION_PLAN_COMPATIBILITY_VERSION
    assert payload.baseline_authority == "local_compatibility_only"
    assert payload.original_requirements.original_text == prompt
    assert payload.original_requirements.requested_output_format == "raw_text"
    assert set(payload.original_requirements.exclusions) >= {
        "document_reader",
        "llm",
        "tools",
        "human_approval",
    }
    assert re.match(r"^bl-[0-9a-f]{16}$", payload.baseline_id or "")
    assert re.match(r"^[0-9a-f]{64}$", payload.baseline_digest or "")


def test_structured_req_ids_and_ac_mapping_independent_of_task_order(analyzer):
    prompt = "Filter uploaded CSV rows where amount > 120 and return the results."
    plan = analyzer.analyze_requirements(prompt)
    payload_orig = build_original_requirements_baseline_payload(plan)

    # Permute tasks in a synthetic copy; requirement & AC IDs and baseline_digest must stay identical
    plan_dict = plan.model_dump()
    plan_dict["tasks"] = list(reversed(plan_dict["tasks"]))
    plan_dict["steps"] = list(reversed(plan_dict["steps"]))
    payload_perm = build_original_requirements_baseline_payload(plan_dict)

    assert [r.requirement_id for r in payload_orig.structured_requirements] == [
        r.requirement_id for r in payload_perm.structured_requirements
    ]
    assert [ac.criterion_id for ac in payload_orig.acceptance_criteria] == [
        ac.criterion_id for ac in payload_perm.acceptance_criteria
    ]
    assert payload_orig.baseline_id == payload_perm.baseline_id
    assert payload_orig.baseline_digest == payload_perm.baseline_digest

    req_id_set = {r.requirement_id for r in payload_orig.structured_requirements}
    assert all(ac.requirement_id in req_id_set for ac in payload_orig.acceptance_criteria)


def test_contradiction_preserves_original_and_blocks_readiness(analyzer):
    prompt = "Echo user text without LLM and also use LLM to summarize it."
    plan = analyzer.analyze_requirements(prompt)
    assert plan.status == "needs_clarification"
    assert plan.plan_state == "needs_clarification"
    assert plan.is_valid is False
    assert plan.tasks == []
    assert plan.connections == []

    payload = build_original_requirements_baseline_payload(plan)
    assert payload.original_requirements.original_text == prompt
    assert len(payload.original_requirements.contradictions) >= 1


def test_canonical_serialization_determinism_and_strict_validation():
    a = {"b": 2, "a": "café", "nested": {"z": True, "m": [1, 2, 3]}}
    b = {"nested": {"m": [1, 2, 3], "z": True}, "a": "café", "b": 2}
    assert canonical_json(a) == canonical_json(b)
    assert compute_sha256(a) == compute_sha256(b)

    with pytest.raises(CanonicalSerializationError):
        canonical_json({"bad": float("nan")})
    with pytest.raises(CanonicalSerializationError):
        canonical_json({123: "non-string-key"})


def test_digest_changes_on_req_ac_or_constraint_mutation(analyzer):
    plan = analyzer.analyze_requirements("Summarize pasted text as JSON with title, summary and action_items.")
    base_kwargs = dict(
        original_text=plan.original_text,
        clarification_answers=plan.clarification_answers,
        requirements=plan.requirements.model_dump(),
        acceptance_criteria=[ac.model_dump() for ac in plan.acceptance_criteria],
        edge_cases=[ec.model_dump() for ec in plan.edge_cases],
        test_scenarios=[ts.model_dump() for ts in plan.test_scenarios],
    )
    d_base = compute_baseline_digests(**base_kwargs)
    d_repeat = compute_baseline_digests(**copy.deepcopy(base_kwargs))
    assert d_base == d_repeat

    # Mutate requirement
    req_mut = copy.deepcopy(base_kwargs)
    req_mut["requirements"]["functional"][0] += " MUTATED"
    assert compute_baseline_digests(**req_mut)["baseline_digest"] != d_base["baseline_digest"]

    # Mutate acceptance criterion
    ac_mut = copy.deepcopy(base_kwargs)
    ac_mut["acceptance_criteria"][0]["criteria"] += " MUTATED"
    assert compute_baseline_digests(**ac_mut)["baseline_digest"] != d_base["baseline_digest"]

    # Mutate constraint
    con_mut = copy.deepcopy(base_kwargs)
    con_mut["requirements"]["constraints"].append("Extra synthetic constraint")
    assert compute_baseline_digests(**con_mut)["baseline_digest"] != d_base["baseline_digest"]


def test_baseline_immutability_and_no_ac_regeneration_across_repair(tmp_path, analyzer):
    engine = create_engine(f"sqlite:///{tmp_path / 'bl.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    plan = analyzer.analyze_requirements(
        "Build an echo workflow for pasted text in raw_text format with no Document Reader, no LLM, no tools, no Human Approval, and no external effects."
    )
    assert [t.component for t in plan.tasks] == ["Input", "Output"]
    assert len(plan.connections) == 1 and plan.connections[0].source_handle == "output"

    db = SessionLocal()
    try:
        svc = RequirementBaselineService(db)
        saved = svc.save_immutable_baseline(
            original_text=plan.original_text,
            project_objective=plan.project_objective,
            clarification_answers=plan.clarification_answers,
            requirements=plan.requirements.model_dump(),
            acceptance_criteria=[ac.model_dump() for ac in plan.acceptance_criteria],
            edge_cases=[ec.model_dump() for ec in plan.edge_cases],
            test_scenarios=[ts.model_dump() for ts in plan.test_scenarios],
            plan_snapshot=plan.model_dump(),
        )
        svc.bind_workflow_revision(
            saved.baseline_id,
            workflow_id="wf-echo",
            revision_id="rev-2",
            expected_digest=saved.baseline_digest,
        )
        with pytest.raises(BaselineMutationError):
            svc.assert_immutable_identity(saved.baseline_id, "0" * 64)

        orig_r1 = svc.get_original_requirements("wf-echo", "rev-2")
        orig_r2 = svc.get_original_requirements("wf-echo", "rev-2")
        assert orig_r1 == orig_r2
        assert tuple(c.criterion_id for c in orig_r1.acceptance_criteria) == tuple(
            ac.criterion_id or ac.id for ac in plan.acceptance_criteria
        )
    finally:
        db.close()
    engine.dispose()


def test_baseline_payload_matches_exported_json_schema(analyzer):
    schema = OriginalRequirementsBaselinePayload.model_json_schema()
    plan = analyzer.analyze_requirements(
        "Build an echo workflow for pasted text in raw_text format with no Document Reader, no LLM, no tools, no Human Approval, and no external effects."
    )
    payload = build_original_requirements_baseline_payload(plan)
    jsonschema.validate(instance=payload.model_dump(), schema=schema)

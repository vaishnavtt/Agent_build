"""Pure Member 2 baseline serialization; storage and authorization stay with the host."""

import hashlib
import json
import math
from typing import Any, Dict, List, Literal, Optional

from app.schemas.requirement_analysis import (
    AcceptanceCriterion, BASELINE_SCHEMA_VERSION, BaselineStructuredRequirementItem,
    BaselineTypedCriterionItem, EdgeCaseScenario, OriginalRequirementsBaselinePayload,
    OriginalRequirementsSummary, TestScenario,
)


class CanonicalSerializationError(ValueError):
    """Raised when a baseline payload contains non-JSON, non-finite, or non-string-keyed values."""


def _canonical_value(value: Any) -> Any:
    """Recursively validate and sort keys so canonical JSON serialization is deterministic."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise CanonicalSerializationError("Baseline values must not contain NaN or infinity.")
        return value
    if isinstance(value, (list, tuple)):
        return [_canonical_value(item) for item in value]
    if isinstance(value, dict):
        if not all(isinstance(k, str) for k in value):
            raise CanonicalSerializationError("Baseline dictionaries must use string keys only.")
        return {k: _canonical_value(value[k]) for k in sorted(value)}
    return str(value)


def canonical_json(obj: Any) -> str:
    """Produces deterministic canonical UTF-8 JSON representation for digest calculation."""
    normalized = _canonical_value(obj)
    return json.dumps(normalized, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def compute_sha256(obj: Any) -> str:
    """Computes deterministic SHA-256 hex digest over canonicalized payload."""
    text = obj if isinstance(obj, str) else canonical_json(obj)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def build_original_requirements_baseline_payload(
    plan: Any,
    *,
    authority: Literal["local_compatibility_only", "member1_authoritative"] = "local_compatibility_only",
) -> OriginalRequirementsBaselinePayload:
    """
    Constructs a strictly typed, versioned OriginalRequirementsBaselinePayload (schema v1.0.0)
    from a Member 2 ExecutionPlanResponse or dictionary without mutating execution-plan 1.1.0 fields.
    """
    data = plan.model_dump() if hasattr(plan, "model_dump") else dict(plan)
    original_text = (data.get("original_text") or data.get("project_objective") or "").strip()
    answers = {
        str(k).strip(): str(v).strip()
        for k, v in (data.get("clarification_answers") or {}).items()
        if str(v).strip()
    }
    reqs = data.get("requirements") or {}
    acs = data.get("acceptance_criteria") or []
    ecs = data.get("edge_cases") or []
    tss = data.get("test_scenarios") or []

    digests = compute_baseline_digests(
        original_text=original_text,
        clarification_answers=answers,
        requirements=reqs,
        acceptance_criteria=acs,
        edge_cases=ecs,
        test_scenarios=tss,
    )

    typed_constraints = reqs.get("typed_constraints") or []
    exclusions: List[str] = []
    prohibited_tools: List[str] = list(data.get("unsupported_capabilities") or [])
    explicit_conditions: List[Dict[str, Any]] = []
    requested_output_format: Optional[str] = None
    inclusions: List[str] = []

    for tc in typed_constraints:
        ctype = tc.get("constraint_type")
        tf = tc.get("target_field")
        if ctype == "output_format":
            requested_output_format = str(tc.get("value")) if tc.get("value") is not None else None
        elif ctype == "output_fields":
            inclusions.extend(str(v) for v in (tc.get("values") or []))
        elif tf == "excluded_capabilities":
            exclusions.extend(str(v) for v in (tc.get("values") or []))
        elif ctype in ("numeric_threshold", "restriction") and tf not in ("contract_references", "excluded_capabilities"):
            explicit_conditions.append({
                "field": tf,
                "operator": tc.get("operator"),
                "value": tc.get("value"),
                "description": tc.get("description"),
            })

    req_items: List[BaselineStructuredRequirementItem] = []
    for rec in reqs.get("requirement_records") or []:
        req_id = str(rec.get("requirement_id") or "")
        if not req_id:
            continue
        req_items.append(
            BaselineStructuredRequirementItem(
                requirement_id=req_id,
                category=rec.get("category") or "processing",
                description=rec.get("description") or "",
                source_reference="original_text",
                explicit_constraints=list(reqs.get("constraints") or []),
                required_behavior=rec.get("description") or "",
                expected_outcome=(
                    f"{rec.get('target_field')} {rec.get('operator')} {rec.get('threshold_value')}"
                    if rec.get("target_field")
                    else rec.get("description") or ""
                ),
                target_field=rec.get("target_field"),
                operator=rec.get("operator"),
                value=rec.get("threshold_value"),
                values=list(rec.get("fields") or []),
                required=bool(rec.get("required", True)),
            )
        )

    ac_items: List[BaselineTypedCriterionItem] = []
    for idx, ac in enumerate(acs, start=1):
        cid = str(ac.get("criterion_id") or ac.get("id") or f"AC{idx}")
        rid = str(ac.get("requirement_id") or (req_items[0].requirement_id if req_items else "REQ-01"))
        ac_items.append(
            BaselineTypedCriterionItem(
                criterion_id=cid,
                requirement_id=rid,
                description=ac.get("description") or ac.get("criteria") or cid,
                assertion=ac.get("assertion") or ac.get("criteria") or cid,
                operator=ac.get("operator"),
                expected_value=ac.get("expected_value"),
                expected=ac.get("expected") or {},
                verification_intent=ac.get("pass_condition") or ac.get("criteria") or cid,
                example_type=ac.get("example_type") or "positive",
            )
        )

    summary = OriginalRequirementsSummary(
        original_text=original_text,
        source_text_digest=digests["source_text_digest"],
        project_objective=data.get("project_objective") or original_text,
        clarification_answers=answers,
        clarification_fingerprint=digests["clarification_fingerprint"],
        inclusions=inclusions,
        exclusions=exclusions,
        requested_output_format=requested_output_format,
        explicit_conditions=explicit_conditions,
        thresholds_and_constraints=list(reqs.get("constraints") or []),
        required_tools=list(reqs.get("tools") or []),
        prohibited_tools=prohibited_tools,
        ambiguities=[q.get("question", "") for q in (data.get("clarification_questions") or []) if q.get("category") != "contradiction"],
        contradictions=list(data.get("contradictions") or []),
    )

    return OriginalRequirementsBaselinePayload(
        baseline_schema_version=BASELINE_SCHEMA_VERSION,
        execution_plan_schema_version=str(data.get("schema_version") or "1.1.0"),
        baseline_authority=authority,
        baseline_id=data.get("baseline_id") or digests["baseline_id"],
        baseline_digest=data.get("baseline_digest") or digests["baseline_digest"],
        original_requirements=summary,
        structured_requirements=req_items,
        acceptance_criteria=ac_items,
        edge_cases=[EdgeCaseScenario(**ec) for ec in ecs],
        test_scenarios=[TestScenario(**ts) for ts in tss],
    )


def compute_baseline_digests(
    original_text: str,
    clarification_answers: Dict[str, str],
    requirements: Dict[str, Any],
    acceptance_criteria: List[Dict[str, Any]],
    edge_cases: Optional[List[Dict[str, Any]]] = None,
    test_scenarios: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, str]:
    """Computes source_text_digest, clarification_fingerprint, baseline_digest, and baseline_id."""
    normalized_text = " ".join((original_text or "").strip().split())
    source_digest = compute_sha256(normalized_text)

    clean_answers = {
        str(k).strip(): str(v).strip()
        for k, v in (clarification_answers or {}).items()
        if str(v).strip()
    }
    clarification_fp = compute_sha256(clean_answers)

    canonical_payload = {
        "original_text": normalized_text,
        "clarification_answers": clean_answers,
        "requirements": requirements or {},
        "acceptance_criteria": acceptance_criteria or [],
        "edge_cases": edge_cases or [],
        "test_scenarios": test_scenarios or [],
    }
    baseline_digest = compute_sha256(canonical_payload)
    baseline_id = f"bl-{baseline_digest[:16]}"
    return {
        "source_text_digest": source_digest,
        "clarification_fingerprint": clarification_fp,
        "baseline_digest": baseline_digest,
        "baseline_id": baseline_id,
    }

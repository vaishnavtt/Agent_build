"""Pure Member 2 baseline serialization and integration contracts; storage and authorization stay with the host."""

from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
import json
import math
import re
from typing import Any, Callable, Dict, List, Literal, Optional, Protocol, Tuple, runtime_checkable

from fastapi import Request
from pydantic import ValidationError

from app.schemas.requirement_analysis import (
    AcceptanceCriterion,
    BASELINE_SCHEMA_VERSION,
    BaselineReference,
    BaselineStructuredRequirementItem,
    BaselineTypedCriterionItem,
    EdgeCaseScenario,
    ExecutionPlanResponse,
    OriginalRequirementsBaselinePayload,
    OriginalRequirementsSummary,
    PUBLISHED_BASELINE_DIGEST_PATTERN,
    PUBLISHED_BASELINE_ID_PATTERN,
    TestScenario,
)


class CanonicalSerializationError(ValueError):
    """Raised when a baseline payload contains non-JSON, non-finite, or non-string-keyed values."""


class BaselineMutationError(ValueError):
    """Raised when attempting to mutate an existing immutable baseline, criterion ID, or digest."""


class BaselineReferenceError(ValueError):
    """Raised when a baseline reference or plan readiness state is missing, malformed, or invalid."""


_PUBLISHED_ID_RE = re.compile(PUBLISHED_BASELINE_ID_PATTERN)
_PUBLISHED_DIGEST_RE = re.compile(PUBLISHED_BASELINE_DIGEST_PATTERN)


@dataclass(frozen=True)
class OriginalCriterionRecord:
    """Member 6 compatible AcceptanceCriterion record."""

    criterion_id: str
    description: str


@dataclass(frozen=True)
class OriginalRequirementsRecord:
    """Member 6 compatible OriginalRequirements record."""

    description: str
    acceptance_criteria: Tuple[OriginalCriterionRecord, ...]
    baseline_id: str = ""
    baseline_digest: str = ""


@runtime_checkable
class AuthorizedPlanSource(Protocol):
    """
    Agreed Member 1 <-> Member 2 <-> Member 3 readback integration seam.
    Structurally compatible with official_generation.AuthorizedPlanReader.
    """

    def read(self, request: Request, baseline_id: str, baseline_digest: str) -> Optional[ExecutionPlanResponse]:
        """Return the immutable approved plan only for the authenticated requesting principal."""
        ...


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


def validate_baseline_reference(
    reference: Any,
    *,
    strict_published_format: bool = False,
    expected_reference: Optional[Any] = None,
    require_presence: bool = True,
) -> Optional[BaselineReference]:
    """
    Validate a shared {baseline_id, baseline_digest} object without regenerating digests.
    Enforces non-empty strings, optional published Member 2 format patterns,
    and invariant matching against expected_reference across transformations.
    """
    if reference is None:
        if require_presence:
            raise BaselineReferenceError("Mandatory 'requirements_baseline' reference is missing.")
        return None

    try:
        validated = BaselineReference.model_validate(
            reference.model_dump() if isinstance(reference, BaselineReference) else reference
        )
    except Exception as exc:
        raise BaselineReferenceError(f"Invalid 'requirements_baseline' reference: {exc}") from exc

    if strict_published_format:
        if not _PUBLISHED_ID_RE.match(validated.baseline_id):
            raise BaselineReferenceError(
                f"baseline_id '{validated.baseline_id}' does not match published pattern {PUBLISHED_BASELINE_ID_PATTERN}."
            )
        if not _PUBLISHED_DIGEST_RE.match(validated.baseline_digest):
            raise BaselineReferenceError(
                f"baseline_digest '{validated.baseline_digest}' does not match published pattern {PUBLISHED_BASELINE_DIGEST_PATTERN}."
            )

    if expected_reference is not None:
        expected_obj = validate_baseline_reference(
            expected_reference, strict_published_format=False, require_presence=True
        )
        if validated.baseline_id != expected_obj.baseline_id:
            raise BaselineMutationError(
                f"Baseline identity cannot be silently replaced: expected '{expected_obj.baseline_id}', got '{validated.baseline_id}'."
            )
        if validated.baseline_digest != expected_obj.baseline_digest:
            raise BaselineMutationError(
                f"Baseline digest mismatch for '{validated.baseline_id}': expected '{expected_obj.baseline_digest}', got '{validated.baseline_digest}'."
            )

    return validated


def extract_baseline_reference_from_flat_dto(
    payload: Dict[str, Any], *, strict_published_format: bool = False, require_presence: bool = True
) -> Optional[BaselineReference]:
    """Extract and validate top-level requirements_baseline from a flat workflow DTO."""
    if not isinstance(payload, dict):
        raise BaselineReferenceError("Flat workflow DTO must be a dictionary.")
    if "requirements_baseline" not in payload or payload["requirements_baseline"] is None:
        if require_presence:
            raise BaselineReferenceError("Flat workflow DTO is missing required 'requirements_baseline'.")
        return None
    return validate_baseline_reference(
        payload["requirements_baseline"], strict_published_format=strict_published_format, require_presence=True
    )


def extract_baseline_reference_from_react_flow(
    payload: Dict[str, Any], *, strict_published_format: bool = False, require_presence: bool = True
) -> Optional[BaselineReference]:
    """Extract and validate top-level requirements_baseline from a React Flow payload."""
    if not isinstance(payload, dict):
        raise BaselineReferenceError("React Flow payload must be a dictionary.")
    if "requirements_baseline" not in payload or payload["requirements_baseline"] is None:
        if require_presence:
            raise BaselineReferenceError("React Flow payload is missing required 'requirements_baseline'.")
        return None
    return validate_baseline_reference(
        payload["requirements_baseline"], strict_published_format=strict_published_format, require_presence=True
    )


def extract_baseline_reference_from_canonical_graph(
    graph: Dict[str, Any], *, strict_published_format: bool = False, require_presence: bool = True
) -> Optional[BaselineReference]:
    """Extract and validate metadata.requirements_baseline from a canonical graph (forbidding root placement)."""
    if not isinstance(graph, dict):
        raise BaselineReferenceError("Canonical graph must be a dictionary.")
    if "requirements_baseline" in graph:
        raise BaselineReferenceError("Canonical graph must store 'requirements_baseline' only under 'metadata', never at root.")
    metadata = graph.get("metadata")
    if not isinstance(metadata, dict) or "requirements_baseline" not in metadata or metadata["requirements_baseline"] is None:
        if require_presence:
            raise BaselineReferenceError("Canonical graph metadata is missing required 'requirements_baseline'.")
        return None
    return validate_baseline_reference(
        metadata["requirements_baseline"], strict_published_format=strict_published_format, require_presence=True
    )


def assert_baseline_preserved_across_stages(
    *,
    flat_dto: Dict[str, Any],
    react_flow: Dict[str, Any],
    canonical_graph: Dict[str, Any],
    reloaded_graph: Optional[Dict[str, Any]] = None,
    strict_published_format: bool = False,
) -> BaselineReference:
    """Assert identical immutable (baseline_id, baseline_digest) across flat DTO -> React Flow -> canonical -> reloaded stages."""
    flat_ref = extract_baseline_reference_from_flat_dto(flat_dto, strict_published_format=strict_published_format)
    rf_ref = extract_baseline_reference_from_react_flow(react_flow, strict_published_format=strict_published_format)
    validate_baseline_reference(rf_ref, expected_reference=flat_ref)

    canon_ref = extract_baseline_reference_from_canonical_graph(
        canonical_graph, strict_published_format=strict_published_format
    )
    validate_baseline_reference(canon_ref, expected_reference=flat_ref)

    if reloaded_graph is not None:
        if isinstance(reloaded_graph.get("metadata"), dict):
            reload_ref = extract_baseline_reference_from_canonical_graph(
                reloaded_graph, strict_published_format=strict_published_format
            )
        else:
            reload_ref = extract_baseline_reference_from_flat_dto(
                reloaded_graph, strict_published_format=strict_published_format
            )
        validate_baseline_reference(reload_ref, expected_reference=flat_ref)

    return flat_ref


def verify_plan_digest_integrity(plan: Any) -> Dict[str, str]:
    """
    Recompute canonical digests from an ExecutionPlanResponse/dict and verify without mutating
    that baseline_id, baseline_digest, source_text_digest, and clarification_fingerprint match.
    """
    data = plan.model_dump(mode="json") if hasattr(plan, "model_dump") else dict(plan)
    validate_baseline_reference(
        {"baseline_id": data.get("baseline_id"), "baseline_digest": data.get("baseline_digest")},
        strict_published_format=True,
    )
    computed = compute_baseline_digests(
        original_text=str(data.get("original_text") or ""),
        clarification_answers=dict(data.get("clarification_answers") or {}),
        requirements=dict(data.get("requirements") or {}),
        acceptance_criteria=list(data.get("acceptance_criteria") or []),
        edge_cases=list(data.get("edge_cases") or []),
        test_scenarios=list(data.get("test_scenarios") or []),
    )
    if computed["baseline_digest"] != data.get("baseline_digest"):
        raise BaselineMutationError(
            f"Execution plan baseline_digest mismatch: expected '{computed['baseline_digest']}', got '{data.get('baseline_digest')}'."
        )
    if computed["baseline_id"] != data.get("baseline_id"):
        raise BaselineMutationError(
            f"Execution plan baseline_id mismatch: expected '{computed['baseline_id']}', got '{data.get('baseline_id')}'."
        )
    if data.get("source_text_digest") and computed["source_text_digest"] != data.get("source_text_digest"):
        raise BaselineMutationError("Execution plan source_text_digest mismatch.")
    if data.get("clarification_fingerprint") and computed["clarification_fingerprint"] != data.get("clarification_fingerprint"):
        raise BaselineMutationError("Execution plan clarification_fingerprint mismatch.")
    return computed


def build_authoritative_registration_envelope(plan: Any) -> Dict[str, Any]:
    """
    Build the exact registration payload for Member 1's authoritative store (POST /api/v1/baselines).
    Preserves the untouched official 1.1.0 ExecutionPlanResponse, 1.0.0 baseline payload,
    and original requirement/acceptance-criterion IDs while blocking unready/contradictory plans.
    """
    validated_plan = (
        plan if isinstance(plan, ExecutionPlanResponse) else ExecutionPlanResponse.model_validate(plan)
    )
    if (
        validated_plan.schema_version != "1.1.0"
        or validated_plan.contract_version != "1.1.0"
        or validated_plan.status != "ready"
        or validated_plan.plan_state != "ready"
        or validated_plan.is_valid is not True
    ):
        raise BaselineReferenceError(
            "Only valid 'ready' official v1.1.0 execution plans can be registered as authoritative baselines."
        )
    if validated_plan.contradictions or not validated_plan.tasks:
        raise BaselineReferenceError("Contradictory or task-empty plans cannot be registered.")

    verify_plan_digest_integrity(validated_plan)
    snapshot = validated_plan.model_dump(mode="json")
    baseline_v1 = build_original_requirements_baseline_payload(
        validated_plan, authority="member1_authoritative"
    )
    return {
        "baseline_schema_version": BASELINE_SCHEMA_VERSION,
        "execution_plan_schema_version": "1.1.0",
        "baseline_id": validated_plan.baseline_id,
        "baseline_digest": validated_plan.baseline_digest,
        "source_text_digest": validated_plan.source_text_digest,
        "clarification_fingerprint": validated_plan.clarification_fingerprint,
        "original_text": validated_plan.original_text,
        "project_objective": validated_plan.project_objective,
        "clarification_answers": dict(validated_plan.clarification_answers or {}),
        "requirements": snapshot.get("requirements") or {},
        "acceptance_criteria": snapshot.get("acceptance_criteria") or [],
        "edge_cases": snapshot.get("edge_cases") or [],
        "test_scenarios": snapshot.get("test_scenarios") or [],
        "original_requirements": baseline_v1.original_requirements.model_dump(mode="json"),
        "structured_requirements": [item.model_dump(mode="json") for item in baseline_v1.structured_requirements],
        "plan_snapshot": snapshot,
    }


def verify_authorized_plan_readback(submitted_plan: Any, authorized_plan: Any) -> ExecutionPlanResponse:
    """
    Confirm that an authorized readback matches the exact submitted plan identity, digest,
    requirements, and original acceptance criterion IDs without mutating or regenerating criteria.
    """
    submitted_dict = (
        submitted_plan.model_dump(mode="json")
        if hasattr(submitted_plan, "model_dump")
        else dict(submitted_plan)
    )
    auth_model = (
        authorized_plan
        if isinstance(authorized_plan, ExecutionPlanResponse)
        else ExecutionPlanResponse.model_validate(
            authorized_plan.model_dump(mode="json")
            if hasattr(authorized_plan, "model_dump")
            else dict(authorized_plan)
        )
    )
    verify_plan_digest_integrity(auth_model)
    validate_baseline_reference(
        {"baseline_id": submitted_dict.get("baseline_id"), "baseline_digest": submitted_dict.get("baseline_digest")},
        strict_published_format=True,
        expected_reference={"baseline_id": auth_model.baseline_id, "baseline_digest": auth_model.baseline_digest},
    )
    if auth_model.model_dump(mode="json") != submitted_dict:
        raise BaselineMutationError("Authorized readback plan does not exactly match submitted plan.")
    sub_ac_ids = [ac.get("criterion_id") or ac.get("id") for ac in (submitted_dict.get("acceptance_criteria") or [])]
    auth_ac_ids = [ac.criterion_id or ac.id for ac in auth_model.acceptance_criteria]
    if sub_ac_ids != auth_ac_ids:
        raise BaselineMutationError("Authorized readback altered or regenerated acceptance criterion IDs.")
    return auth_model


def project_member5_structured_requirements(plan_or_payload: Any) -> Dict[str, Any]:
    """Extract Member 5's immutable structured requirements input preserving exact REQ-* and AC* IDs."""
    data = (
        plan_or_payload.model_dump(mode="json")
        if hasattr(plan_or_payload, "model_dump")
        else dict(plan_or_payload)
    )
    baseline_id = data.get("baseline_id")
    baseline_digest = data.get("baseline_digest")
    validate_baseline_reference(
        {"baseline_id": baseline_id, "baseline_digest": baseline_digest},
        strict_published_format=True,
    )
    return {
        "baseline_id": baseline_id,
        "baseline_digest": baseline_digest,
        "original_text": data.get("original_text") or "",
        "project_objective": data.get("project_objective") or "",
        "requirements": data.get("requirements") or {},
        "acceptance_criteria": list(data.get("acceptance_criteria") or []),
        "edge_cases": list(data.get("edge_cases") or []),
        "test_scenarios": list(data.get("test_scenarios") or []),
    }


def project_member6_original_requirements(plan_or_payload: Any) -> OriginalRequirementsRecord:
    """Extract Member 6's OriginalRequirements record preserving exact criterion IDs without regeneration."""
    data = (
        plan_or_payload.model_dump(mode="json")
        if hasattr(plan_or_payload, "model_dump")
        else dict(plan_or_payload)
    )
    baseline_id = str(data.get("baseline_id") or "")
    baseline_digest = str(data.get("baseline_digest") or "")
    criteria = tuple(
        OriginalCriterionRecord(
            criterion_id=str(ac.get("criterion_id") or ac.get("id") or f"AC{idx}"),
            description=str(ac.get("description") or ac.get("criteria") or ac.get("assertion") or ""),
        )
        for idx, ac in enumerate(data.get("acceptance_criteria") or [], start=1)
    )
    return OriginalRequirementsRecord(
        description=str(data.get("original_text") or data.get("project_objective") or ""),
        acceptance_criteria=criteria,
        baseline_id=baseline_id,
        baseline_digest=baseline_digest,
    )


def to_member5_structured_requirements_input(plan_or_payload: Any):
    """
    Construct Member 5's `StructuredRequirementsInput` from an official v1.1.0 ExecutionPlanResponse
    or v1.0.0 OriginalRequirementsBaselinePayload, preserving exact REQ-* and AC* IDs without regeneration.
    """
    from app.schemas.testing import StructuredRequirementsInput

    data = (
        plan_or_payload.model_dump(mode="json")
        if hasattr(plan_or_payload, "model_dump")
        else dict(plan_or_payload)
    )
    validate_baseline_reference(
        {"baseline_id": data.get("baseline_id"), "baseline_digest": data.get("baseline_digest")},
        strict_published_format=True,
    )

    if isinstance(data.get("original_requirements"), dict) and "structured_requirements" in data:
        orig_req = data["original_requirements"]
        objective = str(orig_req.get("project_objective") or orig_req.get("original_text") or "")
        structured_reqs = list(data.get("structured_requirements") or [])
        requirements_dict = {
            "inputs": list(orig_req.get("inclusions") or []),
            "processing": [
                str(r.get("description") or "") for r in structured_reqs if r.get("category") == "processing"
            ],
            "outputs": [orig_req["requested_output_format"]] if orig_req.get("requested_output_format") else [],
            "tools": list(orig_req.get("required_tools") or []),
            "constraints": list(orig_req.get("thresholds_and_constraints") or []),
            "requirement_records": structured_reqs,
        }
        raw_ac = list(data.get("acceptance_criteria") or [])
        normalized_ac = [
            {
                "id": str(ac.get("id") or ac.get("criterion_id") or f"AC{idx}"),
                "requirement_id": ac.get("requirement_id"),
                "criteria": str(ac.get("criteria") or ac.get("assertion") or ac.get("description") or ""),
                "description": str(ac.get("description") or ""),
                "pass_condition": ac.get("pass_condition") or ac.get("verification_intent"),
                "expected_value": ac.get("expected_value"),
                "operator": ac.get("operator"),
                "expected_type": (ac.get("expected") or {}).get("type") if isinstance(ac.get("expected"), dict) else None,
            }
            for idx, ac in enumerate(raw_ac, start=1)
        ]
    else:
        objective = str(data.get("project_objective") or data.get("original_text") or "")
        requirements_dict = dict(data.get("requirements") or {})
        normalized_ac = [
            {
                **dict(ac),
                "id": str(ac.get("id") or ac.get("criterion_id") or f"AC{idx}"),
                "criteria": str(ac.get("criteria") or ac.get("assertion") or ac.get("description") or ""),
            }
            for idx, ac in enumerate(list(data.get("acceptance_criteria") or []), start=1)
        ]

    normalized_ts = [
        {
            **dict(ts),
            "test_description": str(ts.get("test_description") or ts.get("description") or ts.get("test_id") or ""),
            "pass_fail_condition": str(ts.get("pass_fail_condition") or ts.get("description") or ""),
        }
        for ts in list(data.get("test_scenarios") or [])
    ]
    normalized_ec = [
        {
            **dict(ec),
            "input_condition": str(ec.get("input_condition") or ec.get("description") or ""),
        }
        for ec in list(data.get("edge_cases") or [])
    ]

    return StructuredRequirementsInput.model_validate(
        {
            "project_objective": objective,
            "requirements": requirements_dict,
            "acceptance_criteria": normalized_ac,
            "edge_cases": normalized_ec,
            "test_scenarios": normalized_ts,
        }
    )


def to_member6_original_requirements(plan_or_payload: Any):
    """
    Construct Member 6's `app.services.repair.diagnosis.OriginalRequirements` dataclass directly
    from an immutable plan/baseline payload without regenerating acceptance criterion IDs.
    """
    from app.services.repair.diagnosis import (
        AcceptanceCriterion as M6AcceptanceCriterion,
        OriginalRequirements as M6OriginalRequirements,
    )

    rec = project_member6_original_requirements(plan_or_payload)
    data = (
        plan_or_payload.model_dump(mode="json")
        if hasattr(plan_or_payload, "model_dump")
        else dict(plan_or_payload)
    )
    if not rec.description and isinstance(data.get("original_requirements"), dict):
        desc = str(
            data["original_requirements"].get("original_text")
            or data["original_requirements"].get("project_objective")
            or ""
        )
    else:
        desc = rec.description

    return M6OriginalRequirements(
        description=desc,
        acceptance_criteria=tuple(
            M6AcceptanceCriterion(criterion_id=c.criterion_id, description=c.description)
            for c in rec.acceptance_criteria
        ),
    )


class Member1AuthorizedPlanAdapter:
    """
    Fail-closed `AuthorizedPlanSource` / `AuthorizedPlanReader` adapter connecting Member 2's
    official generation boundary (`POST /api/v1/workflows/generate`) to Member 1's authoritative
    baseline lookup service/store without creating a duplicate Member 2 database store.
    """

    def __init__(
        self,
        lookup_fn: Optional[Callable[[Request, str, str], Optional[Any]]] = None,
    ) -> None:
        self._lookup_fn = lookup_fn

    @staticmethod
    def _extract_snapshot_dict(stored: Any) -> Dict[str, Any]:
        """Decode a stored baseline/snapshot object safely without silently repairing corruption."""
        if isinstance(stored, str):
            try:
                decoded = json.loads(stored)
            except json.JSONDecodeError as exc:
                raise PermissionError("Stored baseline snapshot is malformed JSON.") from exc
            if not isinstance(decoded, Mapping):
                raise PermissionError("Stored baseline JSON snapshot must be an object.")
            payload: Dict[str, Any] = dict(decoded)
        elif isinstance(stored, ExecutionPlanResponse):
            return stored.model_dump(mode="json")
        elif hasattr(stored, "model_dump"):
            dumped = stored.model_dump(mode="json")
            if not isinstance(dumped, Mapping):
                raise PermissionError("Stored baseline model did not serialize to an object.")
            payload = dict(dumped)
        elif isinstance(stored, Mapping):
            payload = dict(stored)
        else:
            raise PermissionError(f"Unsupported stored baseline snapshot type '{type(stored).__name__}'.")

        if "plan_snapshot" in payload and payload["plan_snapshot"] is not None:
            raw_snapshot = payload["plan_snapshot"]
            if isinstance(raw_snapshot, str):
                try:
                    raw_snapshot = json.loads(raw_snapshot)
                except json.JSONDecodeError as exc:
                    raise PermissionError("Stored plan_snapshot string is malformed JSON.") from exc
            if not isinstance(raw_snapshot, Mapping):
                raise PermissionError("Stored plan_snapshot must be a JSON object.")
            return dict(raw_snapshot)
        return payload

    def read(self, request: Request, baseline_id: str, baseline_digest: str) -> Optional[ExecutionPlanResponse]:
        try:
            validate_baseline_reference(
                {"baseline_id": baseline_id, "baseline_digest": baseline_digest},
                strict_published_format=True,
            )
        except BaselineReferenceError as exc:
            raise PermissionError(str(exc)) from exc
        if self._lookup_fn is None:
            raise PermissionError("Member 1 authoritative baseline storage is unavailable.")

        # Allow DB outages / genuine lookup programming errors to propagate rather than masking them.
        stored = self._lookup_fn(request, baseline_id, baseline_digest)
        if stored is None:
            return None

        snapshot = self._extract_snapshot_dict(stored)
        # Validate raw envelope readiness fields BEFORE Pydantic defaults/alias sync can repair missing values
        if (
            snapshot.get("schema_version") != "1.1.0"
            or snapshot.get("contract_version") != "1.1.0"
            or snapshot.get("status") != "ready"
            or snapshot.get("plan_state") != "ready"
            or snapshot.get("is_valid") is not True
            or bool(snapshot.get("contradictions"))
            or bool(snapshot.get("validation_errors"))
            or bool(snapshot.get("unsupported_capabilities"))
            or not isinstance(snapshot.get("tasks"), list)
            or not snapshot["tasks"]
            or not isinstance(snapshot.get("project_objective"), str)
            or not snapshot["project_objective"].strip()
        ):
            raise PermissionError("Stored execution plan snapshot is incomplete or not in an executable ready state.")

        try:
            plan = ExecutionPlanResponse.model_validate(snapshot)
        except (ValidationError, TypeError, ValueError) as exc:
            raise PermissionError(f"Stored execution plan snapshot failed schema validation: {exc}") from exc

        if (
            plan.schema_version != "1.1.0"
            or plan.contract_version != "1.1.0"
            or plan.status != "ready"
            or plan.plan_state != "ready"
            or plan.is_valid is not True
            or bool(plan.contradictions)
            or bool(plan.validation_errors)
            or bool(plan.unsupported_capabilities)
            or not plan.tasks
        ):
            raise PermissionError("Stored execution plan snapshot is not in an executable ready state.")

        if plan.baseline_id != baseline_id or plan.baseline_digest != baseline_digest:
            raise PermissionError("Stored baseline identity or digest does not match requested reference.")
        try:
            verify_plan_digest_integrity(plan)
        except (BaselineReferenceError, BaselineMutationError) as exc:
            raise PermissionError(str(exc)) from exc
        return plan

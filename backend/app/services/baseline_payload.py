"""Pure Member 2 baseline serialization and integration contracts; storage and authorization stay with the host."""

from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
import json
import math
import re
from typing import Any, Callable, Dict, List, Literal, Optional, Protocol, Tuple, Union, runtime_checkable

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


class BaselineRegistrationError(ValueError):
    """Raised when authoritative baseline registration is unavailable or returns an unverified receipt."""


@runtime_checkable
class AuthoritativeBaselineRegistrar(Protocol):
    """Agreed Member 2 -> Member 1 authoritative baseline registration boundary."""

    def register(self, envelope: Dict[str, Any]) -> Optional[Any]:
        """Persist the immutable baseline envelope and return its verified identity/digest receipt."""
        ...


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


def _extract_req_ids(requirements: Optional[Mapping[str, Any]]) -> List[str]:
    if not isinstance(requirements, Mapping):
        return []
    records = requirements.get("requirement_records") or []
    ids: List[str] = []
    for item in records:
        if isinstance(item, Mapping):
            rid = str(item.get("requirement_id") or "").strip()
        else:
            rid = str(getattr(item, "requirement_id", "") or "").strip()
        if not rid:
            raise BaselineReferenceError("Every requirement record must carry an explicit non-empty requirement_id.")
        ids.append(rid)
    return ids


def _extract_ac_ids(acceptance_criteria: Optional[List[Any]]) -> List[str]:
    ids: List[str] = []
    for item in acceptance_criteria or []:
        if isinstance(item, Mapping):
            raw_cid = str(item.get("criterion_id") or "").strip()
            raw_id = str(item.get("id") or "").strip()
        else:
            raw_cid = str(getattr(item, "criterion_id", None) or "").strip()
            raw_id = str(getattr(item, "id", None) or "").strip()
        # Reject conflicting aliases — both must agree when both are present.
        if raw_cid and raw_id and raw_cid != raw_id:
            raise BaselineMutationError(
                f"Acceptance criterion has conflicting acceptance criterion IDs: "
                f"'id' ('{raw_id}') and 'criterion_id' ('{raw_cid}') must be identical."
            )
        cid = raw_cid or raw_id
        if not cid:
            raise BaselineReferenceError("Every acceptance criterion must preserve an explicit criterion_id/id.")
        ids.append(cid)
    return ids


def _assert_unique_identifiers(ids: List[str], *, label: str) -> None:
    if len(ids) != len(set(ids)):
        raise BaselineMutationError(f"Duplicate {label} identifiers detected in baseline payload.")


def _assert_ready_plan_fields(data: Mapping[str, Any], *, error_cls: type[Exception] = BaselineReferenceError) -> None:
    """Validate strict v1.1.0 ready-plan invariants before registration, readback, or generation."""
    tasks = data.get("tasks")
    objective = data.get("project_objective")
    if (
        data.get("schema_version") != "1.1.0"
        or data.get("contract_version") != "1.1.0"
        or data.get("status") != "ready"
        or data.get("plan_state") != "ready"
        or data.get("is_valid") is not True
        or bool(data.get("contradictions"))
        or bool(data.get("validation_errors"))
        or bool(data.get("unsupported_capabilities"))
        or not isinstance(tasks, list)
        or not tasks
        or not isinstance(objective, str)
        or not objective.strip()
    ):
        raise error_cls("Execution plan snapshot is incomplete or not in an executable ready state.")


def _verify_snapshot_digest_if_full_plan(data: Mapping[str, Any]) -> None:
    """When a full v1.1.0 execution plan or attached plan_snapshot is supplied, verify its canonical SHA-256."""
    if isinstance(data.get("plan_snapshot"), Mapping):
        verify_plan_digest_integrity(dict(data["plan_snapshot"]))
        return
    if data.get("schema_version") == "1.1.0" and isinstance(data.get("tasks"), list):
        verify_plan_digest_integrity(dict(data))


def build_authoritative_registration_envelope(plan: Any) -> Dict[str, Any]:
    """
    Build the exact registration payload for Member 1's authoritative store (POST /api/v1/baselines).
    Preserves the untouched official 1.1.0 ExecutionPlanResponse, 1.0.0 baseline payload,
    and original requirement/acceptance-criterion IDs while blocking unready/contradictory plans.
    """
    validated_plan = (
        plan if isinstance(plan, ExecutionPlanResponse) else ExecutionPlanResponse.model_validate(plan)
    )
    snapshot = validated_plan.model_dump(mode="json")
    _assert_ready_plan_fields(snapshot, error_cls=BaselineReferenceError)
    if not str(validated_plan.original_text or "").strip():
        raise BaselineReferenceError("Authoritative registration requires non-empty original requirement text.")

    req_ids = _extract_req_ids(snapshot.get("requirements"))
    _assert_unique_identifiers(req_ids, label="REQ-*")
    ac_ids = _extract_ac_ids(snapshot.get("acceptance_criteria"))
    _assert_unique_identifiers(ac_ids, label="AC*")

    verify_plan_digest_integrity(validated_plan)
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


def register_authoritative_baseline(
    plan: Any,
    *,
    registrar: Optional[Union[AuthoritativeBaselineRegistrar, Callable[[Dict[str, Any]], Optional[Any]]]] = None,
) -> BaselineReference:
    """
    Validate a ready execution plan, build its authoritative registration envelope, submit it
    to Member 1's registrar boundary, and return (baseline_id, baseline_digest) ONLY after
    confirmed authoritative persistence matching the canonical digest and identifiers.
    """
    envelope = build_authoritative_registration_envelope(plan)
    if registrar is None:
        raise BaselineRegistrationError(
            "Authoritative baseline registrar is unavailable; local baseline identifiers cannot be treated as registered."
        )

    register_fn = registrar.register if hasattr(registrar, "register") else registrar
    receipt = register_fn(envelope)
    if receipt is None:
        raise BaselineRegistrationError("Authoritative baseline registrar returned no registration receipt.")

    if isinstance(receipt, Mapping):
        receipt_dict: Dict[str, Any] = dict(receipt)
    elif hasattr(receipt, "model_dump"):
        dumped = receipt.model_dump(mode="json")
        if not isinstance(dumped, Mapping):
            raise BaselineRegistrationError("Authoritative registration receipt did not serialize to an object.")
        receipt_dict = dict(dumped)
    else:
        receipt_dict = {
            "baseline_id": getattr(receipt, "baseline_id", None),
            "baseline_digest": getattr(receipt, "baseline_digest", None),
        }

    verified = validate_baseline_reference(
        {
            "baseline_id": receipt_dict.get("baseline_id"),
            "baseline_digest": receipt_dict.get("baseline_digest"),
        },
        strict_published_format=True,
        expected_reference={
            "baseline_id": envelope["baseline_id"],
            "baseline_digest": envelope["baseline_digest"],
        },
    )
    if "acceptance_criteria" in receipt_dict and receipt_dict["acceptance_criteria"] is not None:
        if _extract_ac_ids(receipt_dict["acceptance_criteria"]) != _extract_ac_ids(envelope["acceptance_criteria"]):
            raise BaselineMutationError("Authoritative registrar altered or regenerated acceptance criterion IDs.")
    if "requirements" in receipt_dict and isinstance(receipt_dict["requirements"], Mapping):
        if _extract_req_ids(receipt_dict["requirements"]) != _extract_req_ids(envelope["requirements"]):
            raise BaselineMutationError("Authoritative registrar altered REQ-* requirement identifiers.")
    if "plan_snapshot" in receipt_dict and receipt_dict["plan_snapshot"] is not None:
        if receipt_dict["plan_snapshot"] != envelope["plan_snapshot"]:
            raise BaselineMutationError("Authoritative registrar mutated the execution plan snapshot.")
    return verified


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
    auth_dict = auth_model.model_dump(mode="json")
    _assert_ready_plan_fields(submitted_dict, error_cls=BaselineReferenceError)
    _assert_ready_plan_fields(auth_dict, error_cls=BaselineReferenceError)
    verify_plan_digest_integrity(auth_model)
    validate_baseline_reference(
        {"baseline_id": submitted_dict.get("baseline_id"), "baseline_digest": submitted_dict.get("baseline_digest")},
        strict_published_format=True,
        expected_reference={"baseline_id": auth_model.baseline_id, "baseline_digest": auth_model.baseline_digest},
    )
    if auth_dict != submitted_dict:
        raise BaselineMutationError("Authorized readback plan does not exactly match submitted plan.")
    sub_req_ids = _extract_req_ids(submitted_dict.get("requirements"))
    auth_req_ids = _extract_req_ids(auth_dict.get("requirements"))
    if sub_req_ids != auth_req_ids:
        raise BaselineMutationError("Authorized readback altered REQ-* requirement identifiers.")
    sub_ac_ids = _extract_ac_ids(submitted_dict.get("acceptance_criteria"))
    auth_ac_ids = _extract_ac_ids(auth_dict.get("acceptance_criteria"))
    if sub_ac_ids != auth_ac_ids:
        raise BaselineMutationError("Authorized readback altered or regenerated acceptance criterion IDs.")
    return auth_model


def verify_revision_baseline_binding(
    revision_or_workflow: Any,
    *,
    expected_workflow_id: Optional[str] = None,
    expected_revision_id: Optional[str] = None,
    expected_baseline_reference: Optional[Any] = None,
) -> BaselineReference:
    """
    Verify workflow/revision identity and ensure its requirements_baseline binding matches both
    its snapshot metadata reference and any expected authoritative baseline reference.
    """
    if isinstance(revision_or_workflow, Mapping):
        workflow_id = revision_or_workflow.get("workflow_id")
        revision_id = revision_or_workflow.get("id") or revision_or_workflow.get("revision_id")
        req_baseline = revision_or_workflow.get("requirements_baseline")
        snapshot = revision_or_workflow.get("snapshot")
    else:
        workflow_id = getattr(revision_or_workflow, "workflow_id", None)
        revision_id = getattr(revision_or_workflow, "id", None) or getattr(revision_or_workflow, "revision_id", None)
        req_baseline = getattr(revision_or_workflow, "requirements_baseline", None)
        snapshot = getattr(revision_or_workflow, "snapshot", None)

    if expected_workflow_id is not None and workflow_id != expected_workflow_id:
        raise BaselineReferenceError(
            f"Revision workflow_id '{workflow_id}' does not match expected workflow '{expected_workflow_id}'."
        )
    if expected_revision_id is not None and revision_id != expected_revision_id:
        raise BaselineReferenceError(
            f"Revision identity '{revision_id}' does not match expected revision '{expected_revision_id}'."
        )

    bound = validate_baseline_reference(
        req_baseline,
        strict_published_format=True,
        expected_reference=expected_baseline_reference,
        require_presence=True,
    )
    if isinstance(snapshot, Mapping):
        snap_ref = extract_baseline_reference_from_canonical_graph(
            dict(snapshot), strict_published_format=True, require_presence=True
        )
        validate_baseline_reference(snap_ref, expected_reference=bound)
    return bound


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
    _verify_snapshot_digest_if_full_plan(data)
    source = dict(data["plan_snapshot"]) if isinstance(data.get("plan_snapshot"), Mapping) else data
    _extract_req_ids(source.get("requirements"))
    _extract_ac_ids(source.get("acceptance_criteria"))
    return {
        "baseline_id": baseline_id,
        "baseline_digest": baseline_digest,
        "original_text": source.get("original_text") or "",
        "project_objective": source.get("project_objective") or "",
        "requirements": source.get("requirements") or {},
        "acceptance_criteria": list(source.get("acceptance_criteria") or []),
        "edge_cases": list(source.get("edge_cases") or []),
        "test_scenarios": list(source.get("test_scenarios") or []),
    }


def project_member6_original_requirements(plan_or_payload: Any) -> OriginalRequirementsRecord:
    """Extract Member 6's OriginalRequirements record preserving exact criterion IDs without regeneration."""
    data = (
        plan_or_payload.model_dump(mode="json")
        if hasattr(plan_or_payload, "model_dump")
        else dict(plan_or_payload)
    )
    ref = validate_baseline_reference(
        {"baseline_id": data.get("baseline_id"), "baseline_digest": data.get("baseline_digest")},
        strict_published_format=True,
    )
    _verify_snapshot_digest_if_full_plan(data)
    source = dict(data["plan_snapshot"]) if isinstance(data.get("plan_snapshot"), Mapping) else data
    ac_ids = _extract_ac_ids(source.get("acceptance_criteria"))
    _assert_unique_identifiers(ac_ids, label="AC*")
    criteria = tuple(
        OriginalCriterionRecord(
            criterion_id=cid,
            description=str(ac.get("description") or ac.get("criteria") or ac.get("assertion") or ""),
        )
        for cid, ac in zip(ac_ids, source.get("acceptance_criteria") or [])
    )
    orig_req = source.get("original_requirements") if isinstance(source.get("original_requirements"), Mapping) else {}
    description = str(
        source.get("original_text")
        or orig_req.get("original_text")
        or source.get("project_objective")
        or orig_req.get("project_objective")
        or ""
    )
    return OriginalRequirementsRecord(
        description=description,
        acceptance_criteria=criteria,
        baseline_id=ref.baseline_id,
        baseline_digest=ref.baseline_digest,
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
    _verify_snapshot_digest_if_full_plan(data)
    if isinstance(data.get("plan_snapshot"), Mapping) and isinstance(data["plan_snapshot"].get("requirements"), Mapping):
        data = dict(data["plan_snapshot"])

    if isinstance(data.get("original_requirements"), dict) and "structured_requirements" in data:
        orig_req = data["original_requirements"]
        objective = str(orig_req.get("project_objective") or orig_req.get("original_text") or "")
        structured_reqs = list(data.get("structured_requirements") or [])
        _extract_req_ids({"requirement_records": structured_reqs})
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
        ac_ids = _extract_ac_ids(raw_ac)
        normalized_ac = [
            {
                "id": cid,
                "requirement_id": ac.get("requirement_id"),
                "criteria": str(ac.get("criteria") or ac.get("assertion") or ac.get("description") or ""),
                "description": str(ac.get("description") or ""),
                "pass_condition": ac.get("pass_condition") or ac.get("verification_intent"),
                "expected_value": ac.get("expected_value"),
                "operator": ac.get("operator"),
                "expected_type": (ac.get("expected") or {}).get("type") if isinstance(ac.get("expected"), dict) else None,
            }
            for cid, ac in zip(ac_ids, raw_ac)
        ]
    else:
        objective = str(data.get("project_objective") or data.get("original_text") or "")
        requirements_dict = dict(data.get("requirements") or {})
        _extract_req_ids(requirements_dict)
        raw_ac = list(data.get("acceptance_criteria") or [])
        ac_ids = _extract_ac_ids(raw_ac)
        normalized_ac = [
            {
                **dict(ac),
                "id": cid,
                "criteria": str(ac.get("criteria") or ac.get("assertion") or ac.get("description") or ""),
            }
            for cid, ac in zip(ac_ids, raw_ac)
        ]

    normalized_ts = [
        {
            **dict(ts),
            "test_description": str(ts.get("test_description") or ts.get("description") or ts.get("test_id") or ""),
            "pass_fail_condition": str(ts.get("pass_fail_condition") or ts.get("description") or ""),
            "expected_outcome": ts.get("expected_outcome"),
        }
        for ts in list(data.get("test_scenarios") or [])
    ]
    normalized_ec = [
        {
            **dict(ec),
            "input_condition": str(ec.get("input_condition") or ec.get("description") or ""),
            "expected_behavior": ec.get("expected_behavior"),
            "expected_result": ec.get("expected_result"),
            "severity": ec.get("severity"),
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
        _assert_ready_plan_fields(snapshot, error_cls=PermissionError)

        try:
            plan = ExecutionPlanResponse.model_validate(snapshot)
        except (ValidationError, TypeError, ValueError) as exc:
            raise PermissionError(f"Stored execution plan snapshot failed schema validation: {exc}") from exc

        _assert_ready_plan_fields(plan.model_dump(mode="json"), error_cls=PermissionError)

        if plan.baseline_id != baseline_id or plan.baseline_digest != baseline_digest:
            raise PermissionError("Stored baseline identity or digest does not match requested reference.")
        try:
            verify_plan_digest_integrity(plan)
        except (BaselineReferenceError, BaselineMutationError) as exc:
            raise PermissionError(str(exc)) from exc
        return plan

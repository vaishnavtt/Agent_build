"""Requirement Baseline Service (BRIEF-2-05).

Coordinates immutable original baseline persistence and retrieval across:
- Member 2 (Producer of canonical requirements, criteria, digests)
- Member 1 (Workflow + Revision binding)
- Member 5 (StructuredRequirementsInput consumption)
- Member 6 (RequirementsSource original objective & criteria lookup)
"""

import hashlib
import json
import math
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Literal, Optional, Tuple
from sqlalchemy.orm import Session

from app.models.requirement_baseline import (
    RequirementBaselineModel,
    WorkflowBaselineBindingModel,
)
from app.schemas.requirement_analysis import (
    AcceptanceCriterion,
    BASELINE_SCHEMA_VERSION,
    BaselineLookupResponse,
    BaselineReference,
    BaselineStructuredRequirementItem,
    BaselineTypedCriterionItem,
    EdgeCaseScenario,
    OriginalRequirementsBaselinePayload,
    OriginalRequirementsSummary,
    PUBLISHED_BASELINE_DIGEST_PATTERN,
    PUBLISHED_BASELINE_ID_PATTERN,
    TestScenario,
)


class BaselineMutationError(ValueError):
    """Raised when attempting to mutate an existing immutable baseline or bind a stale digest."""


class BaselineNotFoundError(KeyError):
    """Raised when requested baseline or unscoped workflow/revision binding does not exist."""


class BaselineReferenceError(ValueError):
    """Raised when a baseline reference is missing, empty, malformed, or silently replaced."""


_PUBLISHED_ID_RE = re.compile(PUBLISHED_BASELINE_ID_PATTERN)
_PUBLISHED_DIGEST_RE = re.compile(PUBLISHED_BASELINE_DIGEST_PATTERN)


def validate_baseline_reference(
    reference: Any,
    *,
    strict_published_format: bool = False,
    expected_reference: Optional[Any] = None,
    require_presence: bool = True,
) -> Optional[BaselineReference]:
    """
    Validate a shared {baseline_id, baseline_digest} object without regenerating digests.
    Enforces non-empty strings always, optional published Member 2 format patterns,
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


class RequirementBaselineService:
    """Persistence and readback service for immutable Member 2 baselines."""

    def __init__(self, db: Session):
        self.db = db

    def save_immutable_baseline(
        self,
        original_text: str,
        project_objective: str,
        clarification_answers: Dict[str, str],
        requirements: Dict[str, Any],
        acceptance_criteria: List[Dict[str, Any]],
        edge_cases: List[Dict[str, Any]],
        test_scenarios: List[Dict[str, Any]],
        plan_snapshot: Optional[Dict[str, Any]] = None,
        parent_baseline_id: Optional[str] = None,
    ) -> RequirementBaselineModel:
        """
        Persists an immutable baseline keyed by canonical digest.
        If the identical digest already exists, returns it cleanly.
        If parent_baseline_id is provided and an existing baseline_id is reused with different digest,
        raises BaselineMutationError.
        """
        digests = compute_baseline_digests(
            original_text=original_text,
            clarification_answers=clarification_answers,
            requirements=requirements,
            acceptance_criteria=acceptance_criteria,
            edge_cases=edge_cases,
            test_scenarios=test_scenarios,
        )
        b_id = digests["baseline_id"]
        b_digest = digests["baseline_digest"]

        existing = (
            self.db.query(RequirementBaselineModel)
            .filter(RequirementBaselineModel.baseline_id == b_id)
            .first()
        )
        if existing:
            if existing.baseline_digest != b_digest:
                raise BaselineMutationError(
                    f"Cannot mutate immutable baseline '{b_id}'; digest mismatch detected."
                )
            return existing

        model = RequirementBaselineModel(
            baseline_id=b_id,
            baseline_digest=b_digest,
            source_text_digest=digests["source_text_digest"],
            clarification_fingerprint=digests["clarification_fingerprint"],
            parent_baseline_id=parent_baseline_id,
            original_text=original_text,
            project_objective=project_objective,
            clarification_answers=clarification_answers or {},
            requirements_json=requirements or {},
            acceptance_criteria_json=acceptance_criteria or [],
            edge_cases_json=edge_cases or [],
            test_scenarios_json=test_scenarios or [],
            plan_snapshot_json=plan_snapshot or {},
        )
        self.db.add(model)
        self.db.commit()
        self.db.refresh(model)
        return model

    def assert_immutable_identity(self, baseline_id: str, expected_digest: str) -> RequirementBaselineModel:
        """Rejects stale or altered baseline identities."""
        rec = (
            self.db.query(RequirementBaselineModel)
            .filter(RequirementBaselineModel.baseline_id == baseline_id)
            .first()
        )
        if not rec:
            raise BaselineNotFoundError(f"Baseline '{baseline_id}' does not exist.")
        if rec.baseline_digest != expected_digest:
            raise BaselineMutationError(
                f"Baseline '{baseline_id}' digest mismatch: expected '{expected_digest}', stored '{rec.baseline_digest}'. "
                "Altered criteria must create a new baseline identity."
            )
        return rec

    def bind_workflow_revision(
        self,
        baseline_id: str,
        workflow_id: str,
        revision_id: str,
        expected_digest: Optional[str] = None,
    ) -> WorkflowBaselineBindingModel:
        """Binds an immutable baseline to a saved workflow_id + revision_id pair."""
        if not workflow_id or not revision_id:
            raise ValueError("Both workflow_id and revision_id are required to bind an immutable baseline.")

        baseline = (
            self.db.query(RequirementBaselineModel)
            .filter(RequirementBaselineModel.baseline_id == baseline_id)
            .first()
        )
        if not baseline:
            raise BaselineNotFoundError(f"Baseline '{baseline_id}' does not exist.")

        if expected_digest and baseline.baseline_digest != expected_digest:
            raise BaselineMutationError(
                f"Stale baseline digest supplied for '{baseline_id}'. Altered criteria cannot reuse original identity."
            )

        existing = (
            self.db.query(WorkflowBaselineBindingModel)
            .filter(
                WorkflowBaselineBindingModel.workflow_id == workflow_id,
                WorkflowBaselineBindingModel.revision_id == revision_id,
            )
            .first()
        )
        if existing:
            if existing.baseline_id != baseline_id or existing.baseline_digest != baseline.baseline_digest:
                raise BaselineMutationError(
                    f"Workflow '{workflow_id}' revision '{revision_id}' is already immutably bound to baseline '{existing.baseline_id}'."
                )
            return existing

        binding = WorkflowBaselineBindingModel(
            workflow_id=workflow_id,
            revision_id=revision_id,
            baseline_id=baseline.baseline_id,
            baseline_digest=baseline.baseline_digest,
        )
        self.db.add(binding)
        self.db.commit()
        self.db.refresh(binding)
        return binding

    def lookup_bound_baseline(
        self,
        workflow_id: str,
        revision_id: str,
        expected_digest: Optional[str] = None,
    ) -> BaselineLookupResponse:
        """Looks up immutable baseline bound to exact (workflow_id, revision_id)."""
        if not workflow_id or not workflow_id.strip() or not revision_id or not revision_id.strip():
            raise BaselineNotFoundError("Unscoped baseline lookup rejected: workflow_id and revision_id are required.")

        binding = (
            self.db.query(WorkflowBaselineBindingModel)
            .filter(
                WorkflowBaselineBindingModel.workflow_id == workflow_id,
                WorkflowBaselineBindingModel.revision_id == revision_id,
            )
            .first()
        )
        if not binding:
            raise BaselineNotFoundError(
                f"No baseline bound to workflow '{workflow_id}' revision '{revision_id}'."
            )

        if expected_digest and binding.baseline_digest != expected_digest:
            raise BaselineMutationError(
                f"Stale baseline digest for workflow '{workflow_id}' revision '{revision_id}'."
            )

        baseline = (
            self.db.query(RequirementBaselineModel)
            .filter(RequirementBaselineModel.baseline_id == binding.baseline_id)
            .first()
        )
        if not baseline:
            raise BaselineNotFoundError(f"Bound baseline '{binding.baseline_id}' missing from store.")

        return BaselineLookupResponse(
            baseline_id=baseline.baseline_id,
            baseline_digest=baseline.baseline_digest,
            source_text_digest=baseline.source_text_digest,
            workflow_id=workflow_id,
            revision_id=revision_id,
            parent_baseline_id=baseline.parent_baseline_id,
            original_text=baseline.original_text,
            project_objective=baseline.project_objective,
            clarification_answers=baseline.clarification_answers or {},
            requirements=baseline.requirements_json or {},
            acceptance_criteria=[AcceptanceCriterion(**c) for c in (baseline.acceptance_criteria_json or [])],
            edge_cases=[EdgeCaseScenario(**ec) for ec in (baseline.edge_cases_json or [])],
            test_scenarios=[TestScenario(**ts) for ts in (baseline.test_scenarios_json or [])],
        )

    def get_original_requirements(
        self,
        workflow_id: str,
        revision_id: str,
        expected_digest: Optional[str] = None,
    ) -> OriginalRequirementsRecord:
        """
        Member 6 `RequirementsSource.get_original_requirements(workflow_id, revision_id)` implementation.
        Returns immutable original objective/description and acceptance criteria for recovery verification.
        """
        lookup = self.lookup_bound_baseline(workflow_id, revision_id, expected_digest=expected_digest)
        criteria_tuples = tuple(
            OriginalCriterionRecord(
                criterion_id=ac.criterion_id or ac.id,
                description=ac.assertion or ac.criteria,
            )
            for ac in lookup.acceptance_criteria
        )
        return OriginalRequirementsRecord(
            description=lookup.original_text or lookup.project_objective,
            acceptance_criteria=criteria_tuples,
            baseline_id=lookup.baseline_id,
            baseline_digest=lookup.baseline_digest,
        )

    def get_structured_requirements_for_testing(
        self,
        workflow_id: str,
        revision_id: str,
        expected_digest: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Returns Member 5 `StructuredRequirementsInput` payload from persisted immutable baseline."""
        lookup = self.lookup_bound_baseline(workflow_id, revision_id, expected_digest=expected_digest)
        return {
            "baseline_id": lookup.baseline_id,
            "baseline_digest": lookup.baseline_digest,
            "project_objective": lookup.project_objective,
            "original_text": lookup.original_text,
            "requirements": lookup.requirements,
            "acceptance_criteria": [ac.model_dump() for ac in lookup.acceptance_criteria],
            "edge_cases": [ec.model_dump() for ec in lookup.edge_cases],
            "test_scenarios": [ts.model_dump() for ts in lookup.test_scenarios],
        }

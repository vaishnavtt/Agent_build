"""Requirement Baseline Service (BRIEF-2-05).

Coordinates immutable original baseline persistence and retrieval across:
- Member 2 (Producer of canonical requirements, criteria, digests)
- Member 1 (Workflow + Revision binding)
- Member 5 (StructuredRequirementsInput consumption)
- Member 6 (RequirementsSource original objective & criteria lookup)
"""

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple
from sqlalchemy.orm import Session

from app.models.requirement_baseline import (
    RequirementBaselineModel,
    WorkflowBaselineBindingModel,
)
from app.schemas.requirement_analysis import (
    AcceptanceCriterion,
    BaselineLookupResponse,
    EdgeCaseScenario,
    TestScenario,
)


class BaselineMutationError(ValueError):
    """Raised when attempting to mutate an existing immutable baseline or bind a stale digest."""


class BaselineNotFoundError(KeyError):
    """Raised when requested baseline or unscoped workflow/revision binding does not exist."""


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


def canonical_json(obj: Any) -> str:
    """Produces deterministic canonical JSON representation for digest calculation."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def compute_sha256(obj: Any) -> str:
    """Computes deterministic SHA-256 hex digest over canonicalized payload."""
    text = obj if isinstance(obj, str) else canonical_json(obj)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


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

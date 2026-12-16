"""Member 1 authoritative baseline persistence and authorized lookup.

Implements Member 2's published ``RequirementBaselineService`` contract
(``save_immutable_baseline``, ``assert_immutable_identity``,
``bind_workflow_revision``, ``lookup_bound_baseline``,
``get_original_requirements``,
``get_structured_requirements_for_testing``) over the shared
``requirement_baselines`` / ``workflow_baseline_bindings`` tables, reusing the
canonical Member 2 digest helpers in ``app.services.baseline_payload`` so ids
and digests stay bit-for-bit identical.

Member 1 extensions (ownership and authorization):
- ``register_baseline`` performs verified-owner registration. It requires an
  authenticated principal (or an explicit internal trusted-service context)
  and records ``owner_principal_id``; an ordinary principal cannot register or
  take over another owner's immutable baseline.
- ``authoritative_baseline_lookup`` scopes reads to the authenticated
  principal, independently recomputes the canonical digest from the persisted
  immutable record, and fails closed on unknown ids, malformed references,
  digest mismatches, and missing ownership data.
- ``read_authorized_plan_snapshot`` backs Member 3's ``AuthorizedPlanReader``
  contract by returning the stored immutable execution plan for the exact
  ``(baseline_id, baseline_digest)`` pair and owner.
- ``bind_revision_baseline_tx`` binds a revision inside the caller's workflow
  transaction (no commit) so baseline identity lands atomically with immutable
  revision persistence; ``bind_workflow_revision`` keeps Member 2's
  standalone committing behavior.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Literal, Optional, Tuple

from sqlalchemy.orm import Session

from app.core.security import VerifiedPrincipal
from app.models.requirement_baseline import (
    RequirementBaselineModel,
    WorkflowBaselineBindingModel,
)
from app.schemas.requirement_analysis import (
    AcceptanceCriterion,
    BaselineLookupResponse,
    BaselineReference,
    EdgeCaseScenario,
    ExecutionPlanResponse,
    OriginalRequirementsBaselinePayload,
    PUBLISHED_BASELINE_DIGEST_PATTERN,
    PUBLISHED_BASELINE_ID_PATTERN,
    TestScenario,
)
from app.services.baseline_payload import compute_baseline_digests


class BaselineMutationError(ValueError):
    """Raised when attempting to mutate an existing immutable baseline or bind a stale digest."""


class BaselineNotFoundError(KeyError):
    """Raised when a requested baseline or binding does not exist."""


class BaselineReferenceError(ValueError):
    """Raised when a baseline reference is missing, empty, malformed, or silently replaced."""


class BaselineAuthorizationError(PermissionError):
    """Raised when an ordinary principal attempts an owner-scoped baseline operation."""


_PUBLISHED_ID_RE = re.compile(PUBLISHED_BASELINE_ID_PATTERN)
_PUBLISHED_DIGEST_RE = re.compile(PUBLISHED_BASELINE_DIGEST_PATTERN)


def validate_baseline_reference(
    reference: Any,
    *,
    strict_published_format: bool = True,
    expected_reference: Optional[Any] = None,
    require_presence: bool = True,
) -> Optional[BaselineReference]:
    """Validate a shared ``{baseline_id, baseline_digest}`` pair without regenerating digests."""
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
                f"baseline_id '{validated.baseline_id}' does not match published pattern "
                f"{PUBLISHED_BASELINE_ID_PATTERN}."
            )
        if not _PUBLISHED_DIGEST_RE.match(validated.baseline_digest):
            raise BaselineReferenceError(
                f"baseline_digest '{validated.baseline_digest}' does not match published pattern "
                f"{PUBLISHED_BASELINE_DIGEST_PATTERN}."
            )
    if expected_reference is not None:
        expected = validate_baseline_reference(expected_reference, strict_published_format=False)
        if validated.baseline_id != expected.baseline_id:
            raise BaselineMutationError(
                f"Baseline identity cannot be silently replaced: expected "
                f"'{expected.baseline_id}', got '{validated.baseline_id}'."
            )
        if validated.baseline_digest != expected.baseline_digest:
            raise BaselineMutationError(
                f"Baseline digest mismatch for '{validated.baseline_id}': expected "
                f"'{expected.baseline_digest}', got '{validated.baseline_digest}'."
            )
    return validated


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


def _actor_identity(
    principal: Optional[VerifiedPrincipal], trusted_service: bool
) -> Optional[str]:
    if principal is not None:
        return principal.principal_id
    return "trusted-internal-service" if trusted_service else None


def _principal_owns(principal: Optional[VerifiedPrincipal], owner: Optional[str]) -> bool:
    if principal is None:
        return False
    if principal.is_admin or principal.is_service_principal:
        return True
    return bool(owner) and owner == principal.principal_id


class RequirementBaselineService:
    """Persistence and readback service for immutable Member 2 baselines."""

    def __init__(self, db: Session):
        self.db = db

    # -- Member 2 parity: immutable registration ---------------------------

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
        """Persist an immutable baseline keyed by canonical digest (idempotent per digest)."""
        return self._save_baseline_row(
            original_text=original_text,
            project_objective=project_objective,
            clarification_answers=clarification_answers,
            requirements=requirements,
            acceptance_criteria=acceptance_criteria,
            edge_cases=edge_cases,
            test_scenarios=test_scenarios,
            plan_snapshot=plan_snapshot,
            parent_baseline_id=parent_baseline_id,
            owner_principal_id=None,
        )

    def _save_baseline_row(
        self,
        *,
        original_text: str,
        project_objective: str,
        clarification_answers: Dict[str, str],
        requirements: Dict[str, Any],
        acceptance_criteria: List[Dict[str, Any]],
        edge_cases: List[Dict[str, Any]],
        test_scenarios: List[Dict[str, Any]],
        plan_snapshot: Optional[Dict[str, Any]],
        parent_baseline_id: Optional[str],
        owner_principal_id: Optional[str],
    ) -> RequirementBaselineModel:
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
            if (
                owner_principal_id is not None
                and existing.owner_principal_id is not None
                and existing.owner_principal_id != owner_principal_id
            ):
                raise BaselineAuthorizationError(
                    f"Baseline '{b_id}' is already owned by another principal."
                )
            if owner_principal_id is not None and existing.owner_principal_id is None:
                # First verified owner claims the unowned record; never reassign afterwards.
                existing.owner_principal_id = owner_principal_id
                self.db.flush()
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
            owner_principal_id=owner_principal_id,
        )
        self.db.add(model)
        self.db.flush()
        return model

    # -- Member 1 extension: verified-owner registration -------------------

    def register_baseline(
        self,
        *,
        original_text: str,
        project_objective: str,
        clarification_answers: Dict[str, str],
        requirements: Dict[str, Any],
        acceptance_criteria: List[Dict[str, Any]],
        edge_cases: List[Dict[str, Any]],
        test_scenarios: List[Dict[str, Any]],
        plan_snapshot: Optional[Dict[str, Any]] = None,
        parent_baseline_id: Optional[str] = None,
        principal: Optional[VerifiedPrincipal] = None,
        trusted_service: bool = False,
    ) -> RequirementBaselineModel:
        """Register an immutable baseline under a verified owner.

        Requires an authenticated principal or an explicit internal trusted
        service context; client-supplied claims alone never authorize.
        """
        actor = _actor_identity(principal, trusted_service)
        if actor is None:
            raise BaselineAuthorizationError(
                "Baseline registration requires an authenticated principal or trusted service context."
            )
        model = self._save_baseline_row(
            original_text=original_text,
            project_objective=project_objective,
            clarification_answers=clarification_answers,
            requirements=requirements,
            acceptance_criteria=acceptance_criteria,
            edge_cases=edge_cases,
            test_scenarios=test_scenarios,
            plan_snapshot=plan_snapshot,
            parent_baseline_id=parent_baseline_id,
            owner_principal_id=actor if principal is not None else None,
        )
        self.db.commit()
        self.db.refresh(model)
        return model

    # -- Identity / digest verification -------------------------------------

    def assert_immutable_identity(
        self, baseline_id: str, expected_digest: str
    ) -> RequirementBaselineModel:
        """Reject stale or altered baseline identities."""
        record = self._get_baseline(baseline_id)
        if record.baseline_digest != expected_digest:
            raise BaselineMutationError(
                f"Baseline '{baseline_id}' digest mismatch: expected '{expected_digest}', "
                f"stored '{record.baseline_digest}'. Altered criteria must create a new baseline identity."
            )
        self._verify_stored_digest(record)
        return record

    def _get_baseline(self, baseline_id: str) -> RequirementBaselineModel:
        record = (
            self.db.query(RequirementBaselineModel)
            .filter(RequirementBaselineModel.baseline_id == baseline_id)
            .first()
        )
        if not record:
            raise BaselineNotFoundError(f"Baseline '{baseline_id}' does not exist.")
        return record

    def _verify_stored_digest(self, record: RequirementBaselineModel) -> str:
        """Independently recompute the canonical digest from the persisted immutable record."""
        recomputed = compute_baseline_digests(
            original_text=record.original_text,
            clarification_answers=record.clarification_answers or {},
            requirements=record.requirements_json or {},
            acceptance_criteria=record.acceptance_criteria_json or [],
            edge_cases=record.edge_cases_json or [],
            test_scenarios=record.test_scenarios_json or [],
        )
        if recomputed["baseline_digest"] != record.baseline_digest or recomputed["baseline_id"] != record.baseline_id:
            raise BaselineMutationError(
                f"Persisted baseline '{record.baseline_id}' failed independent digest verification."
            )
        return record.baseline_digest

    # -- Revision binding ----------------------------------------------------

    def _validate_binding_integrity(
        self,
        *,
        workflow_id: str,
        revision_id: str,
        baseline: RequirementBaselineModel,
        owner_principal_id: Optional[str],
    ) -> str:
        """Validate every parent relationship and ownership invariant before binding.

        Returns the consistent workflow/baseline/association owner.  Raises a
        typed domain error for orphan, cross-owner, or mismatched associations;
        callers must let the error propagate so their transaction rolls back.
        """
        from app.models.workflow import WorkflowModel, WorkflowRevisionModel

        clean_workflow_id = str(workflow_id).strip() if isinstance(workflow_id, str) else ""
        clean_revision_id = str(revision_id).strip() if isinstance(revision_id, str) else ""
        if not clean_workflow_id or not clean_revision_id:
            raise BaselineReferenceError(
                "Both workflow_id and revision_id are required to bind an immutable baseline."
            )

        workflow = (
            self.db.query(WorkflowModel)
            .filter(WorkflowModel.id == clean_workflow_id)
            .first()
        )
        if workflow is None:
            raise BaselineNotFoundError(
                f"Workflow '{clean_workflow_id}' does not exist."
            )
        revision = (
            self.db.query(WorkflowRevisionModel)
            .filter(WorkflowRevisionModel.id == clean_revision_id)
            .first()
        )
        if revision is None:
            raise BaselineNotFoundError(
                f"Revision '{clean_revision_id}' does not exist."
            )
        if revision.workflow_id != clean_workflow_id:
            raise BaselineMutationError(
                f"Revision '{clean_revision_id}' does not belong to workflow "
                f"'{clean_workflow_id}'."
            )

        workflow_owner = (
            str(workflow.owner_id).strip() if workflow.owner_id is not None else ""
        )
        if not workflow_owner:
            raise BaselineMutationError(
                f"Workflow '{clean_workflow_id}' has no owner for baseline association."
            )
        if owner_principal_id is not None and owner_principal_id != workflow_owner:
            raise BaselineAuthorizationError(
                "Association owner does not match the workflow owner."
            )
        if baseline.owner_principal_id is None:
            raise BaselineAuthorizationError(
                f"Baseline '{baseline.baseline_id}' has no verified owner."
            )
        if baseline.owner_principal_id != workflow_owner:
            raise BaselineAuthorizationError(
                "Baseline owner does not match the workflow owner."
            )

        # If the revision already carries authoritative baseline identity
        # columns, they must match both the baseline and the association.
        if bool(revision.baseline_id) != bool(revision.baseline_digest):
            raise BaselineMutationError(
                f"Revision '{clean_revision_id}' has an incomplete baseline association."
            )
        if revision.baseline_id and (
            revision.baseline_id != baseline.baseline_id
            or revision.baseline_digest != baseline.baseline_digest
        ):
            raise BaselineMutationError(
                f"Revision '{clean_revision_id}' is already associated with a different baseline."
            )
        return workflow_owner

    def bind_workflow_revision(
        self,
        baseline_id: str,
        workflow_id: str,
        revision_id: str,
        expected_digest: Optional[str] = None,
        *,
        owner_principal_id: Optional[str] = None,
        commit: bool = True,
    ) -> WorkflowBaselineBindingModel:
        """Bind an immutable baseline to a saved workflow_id + revision_id pair."""
        baseline = self._get_baseline(baseline_id)
        stored_digest = self._verify_stored_digest(baseline)
        if expected_digest is not None and expected_digest != stored_digest:
            raise BaselineMutationError(
                f"Stale baseline digest supplied for '{baseline_id}'. "
                "Altered criteria cannot reuse original identity."
            )
        owner = self._validate_binding_integrity(
            workflow_id=workflow_id,
            revision_id=revision_id,
            baseline=baseline,
            owner_principal_id=owner_principal_id,
        )
        existing = self._get_binding(workflow_id, revision_id)
        if existing:
            if (
                existing.baseline_id != baseline.baseline_id
                or existing.baseline_digest != baseline.baseline_digest
            ):
                raise BaselineMutationError(
                    f"Workflow '{workflow_id}' revision '{revision_id}' is already immutably "
                    f"bound to baseline '{existing.baseline_id}'."
                )
            if existing.owner_principal_id != owner:
                raise BaselineAuthorizationError(
                    "Existing baseline association has inconsistent ownership."
                )
            return existing
        binding = WorkflowBaselineBindingModel(
            workflow_id=workflow_id,
            revision_id=revision_id,
            baseline_id=baseline.baseline_id,
            baseline_digest=stored_digest,
            owner_principal_id=owner,
        )
        try:
            self.db.add(binding)
            self.db.flush()
            if commit:
                self.db.commit()
                self.db.refresh(binding)
            return binding
        except Exception:
            if commit:
                self.db.rollback()
            raise

    def bind_revision_baseline_tx(
        self,
        *,
        baseline_id: str,
        baseline_digest: str,
        workflow_id: str,
        revision_id: str,
        owner_principal_id: Optional[str] = None,
    ) -> WorkflowBaselineBindingModel:
        """Bind inside the caller's workflow transaction (no commit)."""
        if not isinstance(baseline_digest, str) or not baseline_digest.strip():
            raise BaselineReferenceError("baseline_digest is required.")
        baseline = self._get_baseline(baseline_id)
        if baseline.baseline_digest != baseline_digest:
            raise BaselineMutationError(
                f"Stale baseline digest supplied for '{baseline_id}'."
            )
        self._verify_stored_digest(baseline)
        return self.bind_workflow_revision(
            baseline_id,
            workflow_id,
            revision_id,
            expected_digest=baseline_digest,
            owner_principal_id=owner_principal_id,
            commit=False,
        )

    def _get_binding(self, workflow_id: str, revision_id: str) -> Optional[WorkflowBaselineBindingModel]:
        return (
            self.db.query(WorkflowBaselineBindingModel)
            .filter(
                WorkflowBaselineBindingModel.workflow_id == workflow_id,
                WorkflowBaselineBindingModel.revision_id == revision_id,
            )
            .first()
        )

    def get_revision_bound_pair(
        self, workflow_id: str, revision_id: str
    ) -> Optional[Tuple[str, str]]:
        """Return the ``(baseline_id, baseline_digest)`` bound to an exact revision, if any."""
        binding = self._get_binding(workflow_id, revision_id)
        if binding is None:
            return None
        return binding.baseline_id, binding.baseline_digest

    def lookup_bound_baseline(
        self,
        workflow_id: str,
        revision_id: str,
        expected_digest: Optional[str] = None,
    ) -> BaselineLookupResponse:
        """Look up the immutable baseline bound to an exact (workflow_id, revision_id)."""
        if not workflow_id or not workflow_id.strip() or not revision_id or not revision_id.strip():
            raise BaselineNotFoundError(
                "Unscoped baseline lookup rejected: workflow_id and revision_id are required."
            )
        binding = self._get_binding(workflow_id, revision_id)
        if not binding:
            raise BaselineNotFoundError(
                f"No baseline bound to workflow '{workflow_id}' revision '{revision_id}'."
            )
        if expected_digest and binding.baseline_digest != expected_digest:
            raise BaselineMutationError(
                f"Stale baseline digest for workflow '{workflow_id}' revision '{revision_id}'."
            )
        baseline = self._get_baseline(binding.baseline_id)
        self._verify_stored_digest(baseline)
        return self._to_lookup_response(baseline, workflow_id, revision_id)

    def _to_lookup_response(
        self,
        baseline: RequirementBaselineModel,
        workflow_id: Optional[str],
        revision_id: Optional[str],
    ) -> BaselineLookupResponse:
        criteria_rows = []
        for c in (baseline.acceptance_criteria_json or []):
            row = dict(c) if isinstance(c, dict) else {}
            row.setdefault("id", row.get("criterion_id") or row.get("id") or "AC1")
            row.setdefault("criteria", row.get("assertion") or row.get("description") or row["id"])
            criteria_rows.append(row)
        scenarios_rows = []
        for ts in (baseline.test_scenarios_json or []):
            row = dict(ts) if isinstance(ts, dict) else {}
            row.setdefault("test_id", row.get("test_id") or "TS1")
            row.setdefault("test_description", row.get("description") or row["test_id"])
            row.setdefault(
                "pass_fail_condition",
                row.get("pass_fail_condition") or row["test_description"],
            )
            scenarios_rows.append(row)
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
            acceptance_criteria=[AcceptanceCriterion(**c) for c in criteria_rows],
            edge_cases=[EdgeCaseScenario(**ec) for ec in (baseline.edge_cases_json or [])],
            test_scenarios=[TestScenario(**ts) for ts in scenarios_rows],
        )

    # -- Member 1 extension: owner-scoped authorized lookup -----------------

    def authoritative_baseline_lookup(
        self,
        *,
        baseline_id: str,
        baseline_digest: str,
        principal: Optional[VerifiedPrincipal] = None,
        trusted_service: bool = False,
    ) -> Optional[BaselineLookupResponse]:
        """Owner-scoped authoritative lookup that independently verifies the digest.

        Fails closed: ``None`` for unknown ids, malformed references, digest
        mismatches, or tampered records; ``BaselineAuthorizationError`` when an
        authenticated principal is not the verified owner.
        """
        if not isinstance(baseline_id, str) or not isinstance(baseline_digest, str):
            return None
        try:
            validate_baseline_reference(
                {"baseline_id": baseline_id, "baseline_digest": baseline_digest},
                strict_published_format=True,
            )
        except BaselineReferenceError:
            return None
        record = (
            self.db.query(RequirementBaselineModel)
            .filter(RequirementBaselineModel.baseline_id == baseline_id)
            .first()
        )
        if record is None or record.baseline_digest != baseline_digest:
            return None
        try:
            self._verify_stored_digest(record)
        except BaselineMutationError:
            return None
        if principal is not None:
            if not _principal_owns(principal, record.owner_principal_id):
                raise BaselineAuthorizationError(
                    "Baseline access denied for the authenticated principal."
                )
        elif not trusted_service:
            raise BaselineAuthorizationError(
                "Baseline lookup requires an authenticated principal or trusted service context."
            )
        elif record.owner_principal_id is None and not trusted_service:
            return None
        return self._to_lookup_response(record, workflow_id=None, revision_id=None)

    def read_authorized_plan_snapshot(
        self,
        *,
        baseline_id: str,
        baseline_digest: str,
        principal: Optional[VerifiedPrincipal] = None,
        trusted_service: bool = False,
    ) -> Optional[ExecutionPlanResponse]:
        """Return the immutable approved execution plan for the exact pair and owner."""
        lookup = self.authoritative_baseline_lookup(
            baseline_id=baseline_id,
            baseline_digest=baseline_digest,
            principal=principal,
            trusted_service=trusted_service,
        )
        if lookup is None:
            return None
        record = self._get_baseline(baseline_id)
        snapshot = record.plan_snapshot_json
        if not isinstance(snapshot, dict) or not snapshot:
            return None
        try:
            plan = ExecutionPlanResponse.model_validate(snapshot)
        except Exception:
            return None
        if getattr(plan, "baseline_id", None) != baseline_id or getattr(
            plan, "baseline_digest", None
        ) not in (None, baseline_digest):
            return None
        return plan

    # -- Member 5 / Member 6 readback helpers ---------------------------------

    def get_original_requirements(
        self,
        workflow_id: str,
        revision_id: str,
        expected_digest: Optional[str] = None,
    ) -> OriginalRequirementsRecord:
        """Member 6 ``RequirementsSource`` record from the persisted immutable baseline."""
        lookup = self.lookup_bound_baseline(
            workflow_id, revision_id, expected_digest=expected_digest
        )
        criteria = tuple(
            OriginalCriterionRecord(
                criterion_id=(ac.criterion_id or getattr(ac, "id", "")),
                description=(ac.assertion or getattr(ac, "criteria", "") or ""),
            )
            for ac in lookup.acceptance_criteria
        )
        return OriginalRequirementsRecord(
            description=lookup.original_text or lookup.project_objective,
            acceptance_criteria=criteria,
            baseline_id=lookup.baseline_id,
            baseline_digest=lookup.baseline_digest,
        )

    def get_structured_requirements_for_testing(
        self,
        workflow_id: str,
        revision_id: str,
        expected_digest: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Member 5 ``StructuredRequirementsInput`` payload from the immutable baseline."""
        lookup = self.lookup_bound_baseline(
            workflow_id, revision_id, expected_digest=expected_digest
        )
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

    def build_baseline_payload(
        self, plan: Any, *, authority: Literal["local_compatibility_only", "member1_authoritative"] = "member1_authoritative"
    ) -> OriginalRequirementsBaselinePayload:
        """Reuse Member 2's canonical payload builder for authoritative persistence."""
        from app.services.baseline_payload import (
            build_original_requirements_baseline_payload,
        )

        return build_original_requirements_baseline_payload(plan, authority=authority)

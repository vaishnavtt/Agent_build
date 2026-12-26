"""Service layer for workflow persistence, ownership, immutable revisions, and executions."""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException, status as http_status
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.security import VerifiedPrincipal, authorize_workflow_owner
from app.models.requirement_baseline import (
    RequirementBaselineModel,
    WorkflowBaselineBindingModel,
)
from app.models.workflow import (
    WorkflowExecutionModel,
    WorkflowModel,
    WorkflowRevisionModel,
    normalize_workflow_snapshot,
)
from app.schemas.workflow import (
    ExecutionClaimOutcome,
    ExecutionClaimRequest,
    ExecutionClaimResponse,
    WorkflowCandidateRevisionCreate,
    WorkflowCreate,
    WorkflowExecutionCreate,
    WorkflowExecutionRead,
    WorkflowExecutionUpdate,
    WorkflowUpdate,
)

from app.services.requirement_baseline_service import (
    BaselineAuthorizationError,
    BaselineMutationError,
    BaselineNotFoundError,
    BaselineReferenceError,
    RequirementBaselineService,
)
from app.services.member4_execution_adapter import _input_digest


def _is_valid_identifier(value) -> bool:
    return isinstance(value, str) and bool(value) and len(value) <= 128 and value == value.strip()


def _is_valid_digest(value) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


from dataclasses import dataclass

@dataclass(frozen=True)
class RegisteredClaimProvenance:
    claim_id: str
    execution_id: str
    owner_id: str
    workflow_id: str
    workflow_revision_id: str
    baseline_id: str
    baseline_digest: str
    case_id: str
    definition_revision_id: str
    definition_digest: str
    input_digest: str
    idempotency_key: str


logger = logging.getLogger(__name__)

_RECOGNIZED_EXECUTION_STATUSES: Dict[str, str] = {
    "PENDING": "pending",
    "pending": "pending",
    "RUNNING": "running",
    "running": "running",
    "COMPLETED": "completed",
    "completed": "completed",
    "SUCCEEDED": "completed",
    "succeeded": "completed",
    "SUCCESS": "completed",
    "success": "completed",
    "FAILED": "failed",
    "failed": "failed",
    "ERROR": "failed",
    "error": "failed",
    "REPAIRED": "repaired",
    "repaired": "repaired",
    "CANCELLED": "cancelled",
    "cancelled": "cancelled",
    "CANCELED": "cancelled",
    "canceled": "cancelled",
}


def normalize_execution_status(raw_status: Optional[str]) -> str:
    """Normalize recognized statuses while preserving unknown legacy statuses verbatim."""
    if not raw_status:
        return "pending"
    return _RECOGNIZED_EXECUTION_STATUSES.get(raw_status, raw_status)


def compute_input_digest(input_payload: Optional[Dict[str, Any]]) -> str:
    """Use the shared execution digest for stored inputs and legacy null payloads."""
    return _input_digest(input_payload if input_payload is not None else {})


def canonical_graph_digest(snapshot: Optional[Dict[str, Any]]) -> str:
    """Compute SHA-256 fingerprint of a stored snapshot matching M4/M6 canonicalization."""
    data = snapshot if isinstance(snapshot, dict) else {}
    canonical = json.dumps(
        data,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def compute_graph_digest(snapshot: Optional[Dict[str, Any]]) -> str:
    """Alias for canonical_graph_digest."""
    return canonical_graph_digest(snapshot)


def _is_valid_sha256_hex(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(ch in "0123456789abcdef" for ch in value)
    )


class DigestMismatchError(Exception):
    """Raised when an execution input or graph digest does not match authoritative data."""


class RevisionConflictError(Exception):
    """Raised when an expected active revision ID no longer matches the stored workflow."""


class RevisionEligibilityError(Exception):
    """Raised when a revision lacks valid passing execution evidence for promotion/restoration."""


class IdempotencyConflictError(Exception):
    """Raised when an idempotency key is reused with a different revision or input payload."""

    def __init__(self, message: str, *, existing_execution: Optional[WorkflowExecutionModel] = None):
        super().__init__(message)
        self.existing_execution = existing_execution


class WorkflowService:
    """Service layer for workflow persistence, revisions, ownership, and executions."""

    def __init__(self, db: Session):
        self.db = db

    def get_workflow(
        self, workflow_id: str, include_inactive: bool = False
    ) -> Optional[WorkflowModel]:
        """Fetch workflow by ID."""
        query = self.db.query(WorkflowModel).filter(WorkflowModel.id == workflow_id)
        if not include_inactive:
            query = query.filter(
                WorkflowModel.is_active == True,
                WorkflowModel.status != "deleted",
            )
        return query.first()

    def authorize_workflow(
        self,
        workflow_id: str,
        principal: VerifiedPrincipal,
        *,
        include_inactive: bool = False,
    ) -> WorkflowModel:
        """Fetch workflow (404 if missing) and enforce ownership/admin/service access (403 if denied)."""
        wf = self.get_workflow(workflow_id, include_inactive=include_inactive)
        if not wf:
            raise HTTPException(
                status_code=http_status.HTTP_404_NOT_FOUND,
                detail=f"Workflow with ID '{workflow_id}' not found.",
            )
        authorize_workflow_owner(wf, principal)
        return wf

    def list_workflows(
        self,
        skip: int = 0,
        limit: int = 50,
        status: Optional[str] = None,
        owner_id: Optional[str] = None,
        include_inactive: bool = False,
        include_all_owners: bool = False,
    ) -> List[WorkflowModel]:
        """List workflows scoped to the verified owner unless include_all_owners is True."""
        query = self.db.query(WorkflowModel)
        if not include_inactive:
            query = query.filter(
                WorkflowModel.is_active == True,
                WorkflowModel.status != "deleted",
            )
        if status:
            query = query.filter(WorkflowModel.status == status.lower())
        if not include_all_owners:
            if not owner_id:
                return []
            query = query.filter(WorkflowModel.owner_id == owner_id)

        return (
            query.order_by(WorkflowModel.created_at.desc())
            .offset(skip)
            .limit(limit)
            .all()
        )

    def create_workflow(
        self,
        workflow_in: WorkflowCreate,
        creator_id: str = "default-owner",
        *,
        principal: Optional[VerifiedPrincipal] = None,
        idempotency_key: Optional[str] = None,
        request_digest: Optional[str] = None,
    ) -> WorkflowModel:
        """Create a workflow with an authoritative ID and atomic initial immutable Revision 1."""
        clean_key = str(idempotency_key).strip() if idempotency_key is not None else None
        if clean_key == "":
            clean_key = None
        if clean_key is not None and request_digest is None:
            request_digest = canonical_graph_digest(workflow_in.model_dump(mode="json"))

        if clean_key is not None:
            existing = (
                self.db.query(WorkflowModel)
                .filter(
                    WorkflowModel.owner_id == creator_id,
                    WorkflowModel.create_idempotency_key == clean_key,
                )
                .first()
            )
            if existing is not None:
                if (
                    existing.create_request_digest is not None
                    and request_digest is not None
                    and existing.create_request_digest != request_digest
                ):
                    raise IdempotencyConflictError(
                        "Idempotency key was reused with a different workflow create request."
                    )
                return existing

        authoritative_id = str(uuid.uuid4())
        rev_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc)

        baseline_pair = self._pair_from_payload(workflow_in)
        # An unregistered pair stays optional advisory metadata only.  A pair
        # that exists in the authoritative store still undergoes digest and
        # owner verification and fails closed on mismatch or denial.
        baseline_record = (
            self._authoritative_baseline(baseline_pair, principal, optional=True)
            if baseline_pair is not None
            else None
        )
        metadata_pair = baseline_pair

        config_dict = (
            workflow_in.configuration.model_dump()
            if hasattr(workflow_in.configuration, "model_dump")
            else dict(workflow_in.configuration or {})
        )

        db_obj = WorkflowModel(
            id=authoritative_id,
            name=workflow_in.name,
            description=workflow_in.description,
            status="active",
            version=workflow_in.version or "1.0.0",
            is_active=True,
            owner_id=creator_id,
            active_revision_id=rev_id,
            current_revision_number=1,
            nodes=workflow_in.nodes or [],
            edges=workflow_in.edges or [],
            configuration=config_dict,
            tags=workflow_in.tags or [],
            created_at=now,
            updated_at=now,
            create_idempotency_key=clean_key,
            create_request_digest=request_digest if clean_key is not None else None,
        )
        db_obj.workflow_json = db_obj.to_canonical_dict()
        if metadata_pair is not None:
            self._embed_baseline_metadata(db_obj.workflow_json, metadata_pair)

        rev_obj = WorkflowRevisionModel(
            id=rev_id,
            workflow_id=authoritative_id,
            revision_number=1,
            version=db_obj.version,
            snapshot=db_obj.workflow_json,
            graph_digest=canonical_graph_digest(db_obj.workflow_json),
            change_summary="Initial workflow creation",
            created_by=creator_id,
            is_active=True,
            is_verified=False,
            requirements_baseline=(
                {"baseline_id": metadata_pair[0], "baseline_digest": metadata_pair[1]}
                if metadata_pair is not None
                else None
            ),
            baseline_id=baseline_record.baseline_id if baseline_record is not None else None,
            baseline_digest=baseline_record.baseline_digest if baseline_record is not None else None,
            created_at=now,
        )

        try:
            self.db.add(db_obj)
            self.db.flush()
            self.db.add(rev_obj)
            self.db.flush([rev_obj])
            if baseline_record is not None:
                RequirementBaselineService(self.db).bind_revision_baseline_tx(
                    baseline_id=baseline_record.baseline_id,
                    baseline_digest=baseline_record.baseline_digest,
                    workflow_id=authoritative_id,
                    revision_id=rev_id,
                    owner_principal_id=(
                        principal.principal_id if principal is not None else creator_id
                    ),
                )
            self.db.commit()
            self.db.refresh(db_obj)
            return db_obj
        except IntegrityError as exc:
            self.db.rollback()
            if clean_key is not None:
                existing = (
                    self.db.query(WorkflowModel)
                    .filter(
                        WorkflowModel.owner_id == creator_id,
                        WorkflowModel.create_idempotency_key == clean_key,
                    )
                    .first()
                )
                if existing is not None:
                    if (
                        existing.create_request_digest is not None
                        and request_digest is not None
                        and existing.create_request_digest != request_digest
                    ):
                        raise IdempotencyConflictError(
                            "Idempotency key was reused with a different workflow create request."
                        )
                    return existing
            raise
        except Exception as exc:
            self.db.rollback()
            if isinstance(exc, SQLAlchemyError):
                logger.error("Failed to create workflow: %s", type(exc).__name__)
            raise

    def update_workflow(
        self,
        workflow_id: str,
        workflow_in: WorkflowUpdate,
        modifier_id: str = "default-owner",
        change_summary: Optional[str] = None,
        *,
        principal: Optional[VerifiedPrincipal] = None,
        expected_active_revision_id: Optional[str] = None,
    ) -> Optional[WorkflowModel]:
        """Update workflow fields and append a new immutable revision atomically.

        Baseline identity is inherited from the currently active revision; an
        ordinary update can never silently replace it. The active-revision
        pointer flip is a conditional update guarded on the revision observed
        at transaction start, so concurrent updates fail with a typed conflict.
        """
        db_obj = self.get_workflow(workflow_id)
        if not db_obj:
            return None

        observed_active_revision_id = db_obj.active_revision_id
        if expected_active_revision_id:
            expected = str(expected_active_revision_id).strip()
            if observed_active_revision_id != expected:
                raise RevisionConflictError(
                    f"Active revision mismatch: expected '{expected}', found "
                    f"'{observed_active_revision_id}'."
                )

        inherited_pair = self._revision_baseline_pair(workflow_id, observed_active_revision_id)
        active_rev = self.get_revision(workflow_id, observed_active_revision_id)
        advisory_blob = (
            copy.deepcopy(active_rev.requirements_baseline)
            if inherited_pair is None
            and active_rev is not None
            and isinstance(active_rev.requirements_baseline, dict)
            else None
        )
        supplied_pair = self._pair_from_payload(workflow_in)
        if supplied_pair and inherited_pair and supplied_pair != inherited_pair:
            raise RevisionEligibilityError(
                "Baseline identity cannot be silently replaced during an ordinary "
                "workflow update; register a new workflow or candidate revision instead."
            )
        effective_pair = inherited_pair or supplied_pair
        baseline_record = (
            self._authoritative_baseline(effective_pair, principal) if effective_pair else None
        )
        if baseline_record is not None:
            revision_blob = {
                "baseline_id": baseline_record.baseline_id,
                "baseline_digest": baseline_record.baseline_digest,
            }
            metadata_pair = (baseline_record.baseline_id, baseline_record.baseline_digest)
        elif effective_pair is None and advisory_blob is not None:
            revision_blob = advisory_blob
            advisory_pair = self._pair_from_mapping(advisory_blob)
            metadata_pair = advisory_pair
        else:
            revision_blob = None
            metadata_pair = None

        update_data = workflow_in.model_dump(exclude_unset=True)
        ignored_fields = {
            "expected_active_revision_id",
        }
        for field, value in update_data.items():
            if field in ignored_fields:
                continue
            if field == "configuration" and value is not None:
                db_obj.configuration = (
                    value.model_dump() if hasattr(value, "model_dump") else dict(value)
                )
            else:
                setattr(db_obj, field, value)

        now = datetime.now(timezone.utc)
        next_rev_num = (db_obj.current_revision_number or 0) + 1
        new_rev_id = str(uuid.uuid4())

        db_obj.updated_at = now
        db_obj.workflow_json = db_obj.to_canonical_dict()
        if metadata_pair is not None:
            self._embed_baseline_metadata(db_obj.workflow_json, metadata_pair)

        # Mark prior revisions inactive without mutating their immutable snapshots
        self.db.query(WorkflowRevisionModel).filter(
            WorkflowRevisionModel.workflow_id == workflow_id,
            WorkflowRevisionModel.is_active == True,
        ).update({"is_active": False}, synchronize_session=False)

        new_rev = WorkflowRevisionModel(
            id=new_rev_id,
            workflow_id=workflow_id,
            revision_number=next_rev_num,
            version=db_obj.version,
            snapshot=db_obj.workflow_json,
            graph_digest=canonical_graph_digest(db_obj.workflow_json),
            change_summary=change_summary or "Workflow updated",
            created_by=modifier_id,
            is_active=True,
            is_verified=False,
            requirements_baseline=revision_blob,
            baseline_id=baseline_record.baseline_id if baseline_record is not None else None,
            baseline_digest=baseline_record.baseline_digest if baseline_record is not None else None,
            created_at=now,
        )

        try:
            self.db.add(new_rev)
            self.db.flush([new_rev])
            if baseline_record is not None:
                RequirementBaselineService(self.db).bind_revision_baseline_tx(
                    baseline_id=baseline_record.baseline_id,
                    baseline_digest=baseline_record.baseline_digest,
                    workflow_id=workflow_id,
                    revision_id=new_rev_id,
                    owner_principal_id=(
                        principal.principal_id if principal is not None else modifier_id
                    ),
                )
            rows_updated = (
                self.db.query(WorkflowModel)
                .filter(
                    WorkflowModel.id == workflow_id,
                    WorkflowModel.active_revision_id == observed_active_revision_id,
                )
                .update(
                    {
                        "active_revision_id": new_rev_id,
                        "current_revision_number": next_rev_num,
                        "updated_at": now,
                    },
                    synchronize_session=False,
                )
            )
            if rows_updated == 0:
                raise RevisionConflictError(
                    "Concurrent modification prevented the workflow revision update."
                )
            self.db.commit()
            self.db.refresh(db_obj)
            return db_obj
        except Exception as exc:
            self.db.rollback()
            if isinstance(exc, SQLAlchemyError):
                logger.error(
                    "Failed to update workflow id=%s: %s", workflow_id, type(exc).__name__
                )
            raise

    def delete_workflow(self, workflow_id: str, hard_delete: bool = False) -> bool:
        """Soft-delete (or optionally hard-delete) a workflow."""
        db_obj = self.get_workflow(workflow_id, include_inactive=hard_delete)
        if not db_obj:
            return False

        try:
            if hard_delete:
                self.db.delete(db_obj)
            else:
                db_obj.is_active = False
                db_obj.status = "deleted"
                db_obj.updated_at = datetime.now(timezone.utc)
            self.db.commit()
            return True
        except SQLAlchemyError as exc:
            self.db.rollback()
            logger.error("Failed to delete workflow id=%s: %s", workflow_id, type(exc).__name__)
            raise

    # ------------------------------------------------------------------
    # Immutable Workflow Revisions
    # ------------------------------------------------------------------

    def list_revisions(self, workflow_id: str) -> List[WorkflowRevisionModel]:
        """Return immutable revisions for a workflow, newest first."""
        return (
            self.db.query(WorkflowRevisionModel)
            .filter(WorkflowRevisionModel.workflow_id == workflow_id)
            .order_by(WorkflowRevisionModel.revision_number.desc())
            .all()
        )

    def get_revision(
        self, workflow_id: str, revision_id: str
    ) -> Optional[WorkflowRevisionModel]:
        """Retrieve a specific immutable revision belonging to workflow_id."""
        return (
            self.db.query(WorkflowRevisionModel)
            .filter(
                WorkflowRevisionModel.workflow_id == workflow_id,
                WorkflowRevisionModel.id == revision_id,
            )
            .first()
        )

    def verify_revision_graph_digest(
        self,
        rev: WorkflowRevisionModel,
        *,
        require_registered: bool = False,
    ) -> str:
        """Verify stored revision snapshot against its independently registered graph_digest."""
        expected = rev.graph_digest
        if expected is None:
            if require_registered or rev.is_candidate:
                raise DigestMismatchError(
                    f"Revision '{rev.id}' has no registered graph_digest."
                )
            return canonical_graph_digest(rev.snapshot)
        if not _is_valid_sha256_hex(expected):
            raise DigestMismatchError(
                f"Revision '{rev.id}' has a malformed graph_digest."
            )
        actual = canonical_graph_digest(rev.snapshot)
        if actual != expected:
            raise DigestMismatchError(
                f"Revision '{rev.id}' snapshot does not match registered graph_digest."
            )
        return actual

    def register_candidate_revision(
        self,
        workflow_id: str,
        candidate_in: WorkflowCandidateRevisionCreate,
        *,
        principal: VerifiedPrincipal,
    ) -> WorkflowRevisionModel:
        """Persistently register an isolated candidate revision without changing active_revision_id."""
        if principal.is_authenticated is not True:
            raise HTTPException(status_code=http_status.HTTP_403_FORBIDDEN, detail="Verified principal required.")
        wf = self.authorize_workflow(workflow_id, principal, include_inactive=False)
        actor_id = principal.principal_id

        if not isinstance(candidate_in.snapshot, dict) or not candidate_in.snapshot:
            raise HTTPException(
                status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Candidate snapshot must be a non-empty JSON object.",
            )

        try:
            computed_digest = canonical_graph_digest(candidate_in.snapshot)
        except (TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Candidate snapshot is not valid canonical JSON.",
            ) from exc

        if computed_digest != candidate_in.expected_graph_digest:
            raise HTTPException(
                status_code=http_status.HTTP_409_CONFLICT,
                detail="Candidate graph digest does not match expected_graph_digest.",
            )

        source_rev_id = candidate_in.source_revision_id
        source_rev = self.get_authorized_revision(
            workflow_id, source_rev_id, principal, require_graph_digest=True,
        )
        if source_rev.is_candidate:
            raise HTTPException(status_code=http_status.HTTP_409_CONFLICT, detail="Candidate source must be an original revision.")

        inherited_pair = self._revision_baseline_pair(workflow_id, source_rev_id)
        source_advisory = (
            copy.deepcopy(source_rev.requirements_baseline)
            if source_rev is not None and isinstance(source_rev.requirements_baseline, dict)
            else None
        )
        if source_advisory is None and source_rev is not None:
            # Legacy unbound revisions can carry an advisory reference only in
            # the canonical snapshot metadata.  Carry it forward as advisory
            # metadata, never as an authoritative database binding.
            metadata = source_rev.snapshot.get("metadata") if isinstance(source_rev.snapshot, dict) else None
            snapshot_reference = (
                metadata.get("requirements_baseline") if isinstance(metadata, dict) else None
            )
            fallback_pair = self._pair_from_mapping(snapshot_reference)
            if fallback_pair is not None:
                source_advisory = {
                    "baseline_id": fallback_pair[0],
                    "baseline_digest": fallback_pair[1],
                }

        # Candidate baseline identity is inherited only from the source
        # revision's authoritative binding.  Caller-supplied metadata can never
        # introduce, remove, replace, or override that association.
        supplied_pair = self._pair_from_payload(candidate_in)
        if supplied_pair is not None:
            if inherited_pair is None:
                raise RevisionEligibilityError(
                    "Candidate registration cannot introduce a baseline association "
                    "for an unbound source revision."
                )
            if supplied_pair != inherited_pair:
                raise RevisionEligibilityError(
                    "Candidate registration cannot silently replace the source revision's baseline identity."
                )
        baseline_record = (
            self._authoritative_baseline(inherited_pair, principal)
            if inherited_pair is not None
            else None
        )

        # Guard: reject any snapshot that embeds, removes, or changes a
        # requirements_baseline in its metadata or top-level.
        def _snapshot_baseline_refs(snapshot: dict) -> tuple:
            if not isinstance(snapshot, dict):
                return (None, None)
            metadata = snapshot.get("metadata")
            top = snapshot.get("requirements_baseline")
            meta = metadata.get("requirements_baseline") if isinstance(metadata, dict) else None
            return (top, meta)

        def _source_baseline_refs(rev) -> tuple:
            if rev is None:
                return (None, None)
            snap = rev.snapshot if isinstance(rev.snapshot, dict) else {}
            metadata = snap.get("metadata")
            top = snap.get("requirements_baseline")
            meta = metadata.get("requirements_baseline") if isinstance(metadata, dict) else None
            return (top, meta)

        source_refs = _source_baseline_refs(source_rev)
        if inherited_pair is not None:
            for reference in source_refs:
                if reference is None:
                    continue
                reference_pair = self._pair_from_mapping(reference)
                if reference_pair != inherited_pair:
                    raise RevisionEligibilityError(
                        "Source revision metadata conflicts with its authoritative baseline binding."
                    )
        if _snapshot_baseline_refs(candidate_in.snapshot) != source_refs:
            raise HTTPException(
                status_code=http_status.HTTP_409_CONFLICT,
                detail="Candidate changes the original requirements baseline.",
            )

        # Resolve the JSON blob for the revision snapshot from the authoritative
        # record only.  Legacy advisory propagation remains for backward
        # compatibility with the M6 reader, but it never creates an
        # authoritative binding.
        if baseline_record is not None:
            baseline_dict: Optional[Dict[str, Any]] = {
                "baseline_id": baseline_record.baseline_id,
                "baseline_digest": baseline_record.baseline_digest,
            }
        elif source_advisory is not None:
            baseline_dict = copy.deepcopy(source_advisory)
        else:
            baseline_dict = None

        max_rev_num = (
            self.db.query(func.max(WorkflowRevisionModel.revision_number))
            .filter(WorkflowRevisionModel.workflow_id == workflow_id)
            .scalar()
        ) or 0
        next_rev_num = max(wf.current_revision_number or 0, max_rev_num) + 1
        candidate_rev_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc)

        # Advance current_revision_number only; never replace active_revision_id
        wf.current_revision_number = next_rev_num
        candidate_rev = WorkflowRevisionModel(
            id=candidate_rev_id,
            workflow_id=workflow_id,
            revision_number=next_rev_num,
            version=candidate_in.version or (source_rev.version if source_rev else wf.version),
            snapshot=copy.deepcopy(candidate_in.snapshot),
            graph_digest=computed_digest,
            change_summary=candidate_in.change_summary or "Candidate revision registered",
            created_by=actor_id,
            is_active=False,
            is_verified=False,
            is_candidate=True,
            source_revision_id=source_rev_id,
            requirements_baseline=copy.deepcopy(baseline_dict) if baseline_dict is not None else None,
            baseline_id=baseline_record.baseline_id if baseline_record is not None else None,
            baseline_digest=baseline_record.baseline_digest if baseline_record is not None else None,
            created_at=now,
        )

        try:
            self.db.add(candidate_rev)
            self.db.flush([candidate_rev])
            if baseline_record is not None:
                RequirementBaselineService(self.db).bind_revision_baseline_tx(
                    baseline_id=baseline_record.baseline_id,
                    baseline_digest=baseline_record.baseline_digest,
                    workflow_id=workflow_id,
                    revision_id=candidate_rev_id,
                    owner_principal_id=(
                        principal.principal_id if principal is not None else actor_id
                    ),
                )
            self.db.commit()
            self.db.refresh(candidate_rev)
            return candidate_rev
        except Exception as exc:
            self.db.rollback()
            if isinstance(exc, SQLAlchemyError):
                logger.error("Failed to register candidate revision: %s", type(exc).__name__)
            raise

    def get_authorized_revision(
        self,
        workflow_id: str,
        revision_id: str,
        principal: VerifiedPrincipal,
        *,
        include_inactive: bool = True,
        require_graph_digest: bool = False,
    ) -> WorkflowRevisionModel:
        """Verify principal + workflow ownership and return a normalized immutable revision."""
        wf = self.authorize_workflow(
            workflow_id, principal, include_inactive=include_inactive
        )
        rev = self.get_revision(workflow_id, revision_id)
        if not rev:
            raise HTTPException(
                status_code=http_status.HTTP_404_NOT_FOUND,
                detail=f"Revision '{revision_id}' not found for workflow '{workflow_id}'.",
            )
        try:
            self.verify_revision_graph_digest(rev, require_registered=require_graph_digest)
        except DigestMismatchError as exc:
            raise HTTPException(status_code=http_status.HTTP_409_CONFLICT, detail=str(exc)) from exc
        normalized = normalize_workflow_snapshot(
            rev.snapshot, workflow_id=rev.workflow_id
        )
        if normalized != rev.snapshot:
            self.db.expunge(rev)
            rev.snapshot = normalized
        return rev

    def get_last_working_revision(
        self, workflow_id: str
    ) -> Optional[WorkflowRevisionModel]:
        """Return the most recent verified (passing execution evidence) revision."""
        return (
            self.db.query(WorkflowRevisionModel)
            .filter(
                WorkflowRevisionModel.workflow_id == workflow_id,
                WorkflowRevisionModel.is_verified == True,
            )
            .order_by(WorkflowRevisionModel.revision_number.desc())
            .first()
        )

    # ------------------------------------------------------------------
    # Authoritative baseline helpers (Member 2 store integration)
    # ------------------------------------------------------------------

    def _pair_from_payload(self, payload: Any) -> Optional[tuple]:
        """Extract the (baseline_id, baseline_digest) pair from a typed requirements_baseline field."""
        ref = getattr(payload, "requirements_baseline", None)
        if ref is None:
            return None
        baseline_id = getattr(ref, "baseline_id", None)
        baseline_digest = getattr(ref, "baseline_digest", None)
        if not baseline_id or not baseline_digest:
            raise RevisionEligibilityError(
                "Baseline references must carry both baseline_id and baseline_digest."
            )
        return str(baseline_id).strip(), str(baseline_digest).strip()

    def _revision_baseline_pair(self, workflow_id: str, revision_id: Optional[str]) -> Optional[tuple]:
        """Return the authoritative (baseline_id, baseline_digest) pair for an exact revision.

        Only the authoritative database records are consulted, in priority order:
        1. ``workflow_baseline_bindings`` table (most authoritative).
        2. Dedicated ORM columns ``baseline_id`` / ``baseline_digest`` on the
           ``workflow_revisions`` row (written only by authoritative registration).

        The legacy ``requirements_baseline`` JSON blob column and graph
        snapshot ``metadata.requirements_baseline`` are intentionally NOT
        consulted here ΓÇö they are editable metadata fields and must never
        independently establish an authoritative baseline association.
        If neither authoritative source carries the pair, ``None`` is returned
        and callers must treat the revision as having no baseline binding.
        """
        if not revision_id:
            return None
        bound = RequirementBaselineService(self.db).get_revision_bound_pair(workflow_id, revision_id)
        if bound is not None:
            return bound
        rev = self.get_revision(workflow_id, revision_id)
        if rev is None:
            return None
        if rev.baseline_id and rev.baseline_digest:
            return rev.baseline_id, rev.baseline_digest
        return None

    @staticmethod
    def _pair_from_mapping(value: Any) -> Optional[tuple]:
        """Extract an advisory (baseline_id, baseline_digest) pair from metadata JSON."""
        if not isinstance(value, dict):
            return None
        baseline_id = value.get("baseline_id")
        baseline_digest = value.get("baseline_digest")
        if not baseline_id or not baseline_digest:
            return None
        return str(baseline_id).strip(), str(baseline_digest).strip()

    def _authoritative_baseline(
        self,
        pair: Optional[tuple],
        principal: Optional[VerifiedPrincipal],
        *,
        optional: bool = False,
    ) -> Optional[RequirementBaselineModel]:
        """Verify an authoritative stored baseline for the exact pair and owner scope.

        When ``optional`` is true, an unregistered baseline returns ``None`` so the
        caller can keep it as advisory metadata only.  Digest mismatches and owner
        denials still fail closed.
        """
        if pair is None:
            return None
        baseline_id, baseline_digest = pair
        svc = RequirementBaselineService(self.db)
        try:
            record = svc.assert_immutable_identity(baseline_id, baseline_digest)
        except BaselineNotFoundError as exc:
            if optional:
                return None
            raise RevisionEligibilityError(
                f"Baseline '{baseline_id}' is not registered in the authoritative store."
            ) from exc
        except (BaselineMutationError, BaselineReferenceError) as exc:
            raise RevisionEligibilityError(str(exc)) from exc
        if principal is not None:
            allowed = bool(
                principal.is_admin
                or principal.is_service_principal
                or record.owner_principal_id == principal.principal_id
            )
            if not allowed:
                raise HTTPException(
                    status_code=http_status.HTTP_403_FORBIDDEN,
                    detail="The authenticated principal does not own the referenced baseline.",
                )
        return record

    @staticmethod
    def _embed_baseline_metadata(workflow_json: Dict[str, Any], pair: Optional[tuple]) -> None:
        if not pair:
            return
        metadata = workflow_json.setdefault("metadata", {})
        metadata["requirements_baseline"] = {
            "baseline_id": pair[0],
            "baseline_digest": pair[1],
        }

    def promote_revision(
        self,
        workflow_id: str,
        revision_id: str,
        *,
        expected_active_revision_id: Optional[str] = None,
        expected_revision_id: Optional[str] = None,
        execution_id: Optional[str] = None,
    ) -> WorkflowRevisionModel:
        """Promote a revision atomically after verifying trusted exact-revision execution evidence."""
        expected_id = (
            expected_active_revision_id
            if expected_active_revision_id is not None
            else expected_revision_id
        )
        if not isinstance(expected_id, str) or not expected_id.strip():
            raise HTTPException(
                status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="expected_active_revision_id is required and cannot be null or empty.",
            )
        expected_id = expected_id.strip()

        wf = self.get_workflow(workflow_id, include_inactive=True)
        if not wf:
            raise HTTPException(
                status_code=http_status.HTTP_404_NOT_FOUND,
                detail=f"Workflow '{workflow_id}' not found.",
            )

        target_rev = self.get_revision(workflow_id, revision_id)
        if not target_rev:
            raise HTTPException(
                status_code=http_status.HTTP_404_NOT_FOUND,
                detail=f"Revision '{revision_id}' not found for workflow '{workflow_id}'.",
            )

        if wf.active_revision_id != expected_id:
            raise RevisionConflictError(
                f"Active revision mismatch: expected '{expected_id}', found '{wf.active_revision_id}'."
            )

        # Require trusted passing terminal execution evidence bound to this exact workflow & revision
        exec_query = self.db.query(WorkflowExecutionModel).filter(
            WorkflowExecutionModel.workflow_id == workflow_id,
            WorkflowExecutionModel.revision_id == revision_id,
            WorkflowExecutionModel.revision_id.isnot(None),
            WorkflowExecutionModel.is_trusted == True,
            func.lower(WorkflowExecutionModel.status).in_(("completed", "succeeded", "success")),
        )
        if execution_id:
            exec_query = exec_query.filter(WorkflowExecutionModel.id == execution_id)

        passing_exec = exec_query.order_by(WorkflowExecutionModel.started_at.desc()).first()
        if not passing_exec:
            raise RevisionEligibilityError(
                f"Revision '{revision_id}' cannot be promoted without trusted passing 'completed' execution evidence for that exact revision."
            )

        # Transactionally update active pointer with atomic expected_active_revision_id guard
        wf_update_query = self.db.query(WorkflowModel).filter(
            WorkflowModel.id == workflow_id,
            WorkflowModel.active_revision_id == expected_id,
        )

        snapshot = target_rev.snapshot or {}
        now = datetime.now(timezone.utc)
        rows_updated = wf_update_query.update(
            {
                "active_revision_id": target_rev.id,
                "nodes": snapshot.get("nodes", wf.nodes),
                "edges": snapshot.get("edges", wf.edges),
                "configuration": snapshot.get("configuration", wf.configuration),
                "version": target_rev.version,
                "updated_at": now,
            },
            synchronize_session=False,
        )
        if rows_updated == 0:
            self.db.rollback()
            raise RevisionConflictError("Concurrent modification prevented revision promotion.")

        self.db.query(WorkflowRevisionModel).filter(
            WorkflowRevisionModel.workflow_id == workflow_id,
            WorkflowRevisionModel.is_active == True,
        ).update({"is_active": False}, synchronize_session=False)

        rev_updates: Dict[str, Any] = {
            "is_active": True,
            "is_verified": True,
            "last_execution_id": passing_exec.id,
        }
        self.db.query(WorkflowRevisionModel).filter(
            WorkflowRevisionModel.id == target_rev.id
        ).update(rev_updates, synchronize_session=False)

        self.db.commit()
        self.db.refresh(target_rev)
        return target_rev

    def restore_revision(
        self,
        workflow_id: str,
        revision_id: str,
        *,
        modifier_id: str = "default-owner",
        expected_active_revision_id: Optional[str] = None,
        expected_revision_id: Optional[str] = None,
        summary: Optional[str] = None,
    ) -> WorkflowRevisionModel:
        """Restore a verified historical revision by appending a new immutable revision."""
        expected_id = (
            expected_active_revision_id
            if expected_active_revision_id is not None
            else expected_revision_id
        )
        if not isinstance(expected_id, str) or not expected_id.strip():
            raise HTTPException(
                status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="expected_active_revision_id is required and cannot be null or empty.",
            )
        expected_id = expected_id.strip()

        wf = self.get_workflow(workflow_id, include_inactive=True)
        if not wf:
            raise HTTPException(
                status_code=http_status.HTTP_404_NOT_FOUND,
                detail=f"Workflow '{workflow_id}' not found.",
            )

        target_rev = self.get_revision(workflow_id, revision_id)
        if not target_rev:
            raise HTTPException(
                status_code=http_status.HTTP_404_NOT_FOUND,
                detail=f"Revision '{revision_id}' not found for workflow '{workflow_id}'.",
            )

        if not target_rev.is_verified:
            raise RevisionEligibilityError(
                f"Revision '{revision_id}' is not verified and cannot be restored as a working revision."
            )

        if wf.active_revision_id != expected_id:
            raise RevisionConflictError(
                f"Active revision mismatch: expected '{expected_id}', found '{wf.active_revision_id}'."
            )

        # A restored revision is a new immutable revision derived from the
        # target, so it must inherit the target's authoritative baseline
        # binding (not just the advisory JSON blob).  A stale or missing
        # authoritative record fails closed instead of silently downgrading
        # baseline identity to advisory metadata.
        inherited_pair = self._revision_baseline_pair(workflow_id, target_rev.id)
        baseline_record = (
            self._authoritative_baseline(inherited_pair, None)
            if inherited_pair is not None
            else None
        )

        now = datetime.now(timezone.utc)
        next_rev_num = (wf.current_revision_number or 0) + 1
        restored_rev_id = str(uuid.uuid4())
        snapshot = dict(target_rev.snapshot or {})

        wf_update_query = self.db.query(WorkflowModel).filter(
            WorkflowModel.id == workflow_id,
            WorkflowModel.active_revision_id == expected_id,
        )

        try:
            rows_updated = wf_update_query.update(
                {
                    "active_revision_id": restored_rev_id,
                    "current_revision_number": next_rev_num,
                    "nodes": snapshot.get("nodes", wf.nodes),
                    "edges": snapshot.get("edges", wf.edges),
                    "configuration": snapshot.get("configuration", wf.configuration),
                    "version": target_rev.version,
                    "updated_at": now,
                },
                synchronize_session=False,
            )
            if rows_updated == 0:
                raise RevisionConflictError("Concurrent modification prevented revision restoration.")

            self.db.query(WorkflowRevisionModel).filter(
                WorkflowRevisionModel.workflow_id == workflow_id,
                WorkflowRevisionModel.is_active == True,
            ).update({"is_active": False}, synchronize_session=False)

            restored_rev = WorkflowRevisionModel(
                id=restored_rev_id,
                workflow_id=workflow_id,
                revision_number=next_rev_num,
                version=target_rev.version,
                snapshot=snapshot,
                change_summary=summary or f"Restored from revision {target_rev.revision_number}",
                created_by=modifier_id,
                is_active=True,
                is_verified=True,
                requirements_baseline=(
                    {
                        "baseline_id": baseline_record.baseline_id,
                        "baseline_digest": baseline_record.baseline_digest,
                    }
                    if baseline_record is not None
                    else copy.deepcopy(target_rev.requirements_baseline)
                ),
                baseline_id=baseline_record.baseline_id if baseline_record is not None else None,
                baseline_digest=baseline_record.baseline_digest if baseline_record is not None else None,
                last_execution_id=target_rev.last_execution_id,
                created_at=now,
            )
            self.db.add(restored_rev)
            self.db.flush([restored_rev])
            if baseline_record is not None:
                RequirementBaselineService(self.db).bind_revision_baseline_tx(
                    baseline_id=baseline_record.baseline_id,
                    baseline_digest=baseline_record.baseline_digest,
                    workflow_id=workflow_id,
                    revision_id=restored_rev_id,
                    owner_principal_id=wf.owner_id,
                )
            self.db.commit()
            self.db.refresh(restored_rev)
            return restored_rev
        except Exception as exc:
            self.db.rollback()
            if isinstance(exc, SQLAlchemyError):
                logger.error(
                    "Failed to restore revision for workflow id=%s: %s",
                    workflow_id,
                    type(exc).__name__,
                )
            raise

    # ------------------------------------------------------------------
    # Durable Execution Persistence & Atomic Claim
    # ------------------------------------------------------------------

    @staticmethod
    def _evaluate_idempotency_match(
        existing: WorkflowExecutionModel,
        *,
        revision_id: Optional[str],
        input_digest: str,
        case_id: Optional[str] = None,
        definition_digest: Optional[str] = None,
        definition_revision_id: Optional[str] = None,
        baseline_id: Optional[str] = None,
        baseline_digest: Optional[str] = None,
        claim_id: Optional[str] = None,
    ) -> Optional[str]:
        """Return None when existing execution matches revision_id & input_digest, else a conflict reason."""
        if existing.revision_id != revision_id:
            return (
                f"Idempotency key '{existing.idempotency_key}' was already used with "
                f"revision '{existing.revision_id}', cannot reuse with revision '{revision_id}'."
            )
        existing_digest = existing.input_digest or compute_input_digest(existing.input_data)
        if existing_digest != input_digest:
            return (
                f"Idempotency key '{existing.idempotency_key}' was already used with "
                f"a different input payload (digest mismatch)."
            )
        # Registered-case identity must match exactly.
        if case_id is not None or definition_digest is not None or definition_revision_id is not None:
            if (existing.case_id, existing.definition_digest) != (case_id, definition_digest):
                return (
                    f"Idempotency key '{existing.idempotency_key}' was already used with "
                    f"a different registered case binding."
                )
            if definition_revision_id is not None and existing.definition_revision_id != definition_revision_id:
                return (
                    f"Idempotency key '{existing.idempotency_key}' was already used with "
                    f"a different definition revision."
                )
            if baseline_id is not None and existing.baseline_id is None:
                return (
                    f"Idempotency key '{existing.idempotency_key}' was already used with "
                    f"a missing baseline identity."
                )
            if baseline_id is not None and existing.baseline_id is not None and existing.baseline_id != baseline_id:
                return (
                    f"Idempotency key '{existing.idempotency_key}' was already used with "
                    f"a different baseline identity."
                )
            if baseline_digest is not None and existing.baseline_digest is None:
                return (
                    f"Idempotency key '{existing.idempotency_key}' was already used with "
                    f"a missing baseline digest."
                )
            if baseline_digest is not None and existing.baseline_digest is not None and existing.baseline_digest != baseline_digest:
                return (
                    f"Idempotency key '{existing.idempotency_key}' was already used with "
                    f"a different baseline digest."
                )
            if claim_id is not None and existing.claim_id is not None and existing.claim_id != claim_id:
                return (
                    f"Idempotency key '{existing.idempotency_key}' was already used with "
                    f"a different registered claim identity."
                )
        elif existing.case_id is not None or existing.definition_digest is not None or existing.definition_revision_id is not None:
            return (
                f"Idempotency key '{existing.idempotency_key}' was already used with "
                f"a registered case binding."
            )
        if definition_revision_id is not None and existing.definition_revision_id is not None and existing.definition_revision_id != definition_revision_id:
            return (
                f"Idempotency key '{existing.idempotency_key}' was already used with "
                f"a different definition revision."
            )
        return None

    def _classify_existing_claim(
        self,
        existing: WorkflowExecutionModel,
        *,
        clean_idem: str,
        revision_id: Optional[str],
        input_digest: str,
        case_id: Optional[str] = None,
        definition_digest: Optional[str] = None,
        definition_revision_id: Optional[str] = None,
        baseline_id: Optional[str] = None,
        baseline_digest: Optional[str] = None,
        claim_id: Optional[str] = None,
    ) -> ExecutionClaimResponse:
        conflict_reason = self._evaluate_idempotency_match(
            existing, revision_id=revision_id, input_digest=input_digest,
            case_id=case_id, definition_digest=definition_digest,
            definition_revision_id=definition_revision_id,
            baseline_id=baseline_id, baseline_digest=baseline_digest,
            claim_id=claim_id,
        )
        exec_read = WorkflowExecutionRead.model_validate(existing)
        if conflict_reason is not None:
            return ExecutionClaimResponse(
                outcome=ExecutionClaimOutcome.CONFLICT,
                should_dispatch=False,
                execution_id=existing.id,
                execution=exec_read,
                idempotency_key=clean_idem,
                input_digest=input_digest,
                revision_id=revision_id,
                conflict_reason=conflict_reason,
            )

        norm_status = normalize_execution_status(existing.status)
        outcome = (
            ExecutionClaimOutcome.IN_PROGRESS
            if norm_status in ("pending", "running")
            else ExecutionClaimOutcome.COMPLETED
        )
        return ExecutionClaimResponse(
            outcome=outcome,
            should_dispatch=False,
            execution_id=existing.id,
            execution=exec_read,
            idempotency_key=clean_idem,
            input_digest=input_digest,
            revision_id=revision_id,
        )

    def claim_execution(
        self,
        workflow_id: str,
        claim_in: ExecutionClaimRequest,
        *,
        case_id: Optional[str] = None,
        definition_digest: Optional[str] = None,
        claim_id: Optional[str] = None,
        baseline_id: Optional[str] = None,
        baseline_digest: Optional[str] = None,
        definition_revision_id: Optional[str] = None,
    ) -> ExecutionClaimResponse:
        """Atomically claim an execution slot for (workflow_id, idempotency_key)."""
        wf = self.get_workflow(workflow_id, include_inactive=True)
        if not wf:
            raise HTTPException(
                status_code=http_status.HTTP_404_NOT_FOUND,
                detail=f"Workflow '{workflow_id}' not found.",
            )

        clean_idem = claim_in.idempotency_key.strip() if claim_in.idempotency_key else ""
        if not clean_idem:
            raise HTTPException(
                status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="idempotency_key must be a non-empty string.",
            )

        rev_id = claim_in.revision_id
        if rev_id is not None:
            rev = self.get_revision(workflow_id, rev_id)
            if not rev:
                raise HTTPException(
                    status_code=http_status.HTTP_404_NOT_FOUND,
                    detail=f"Revision '{rev_id}' not found for workflow '{workflow_id}'.",
                )

        input_digest = compute_input_digest(claim_in.input_payload)

        # Registered-case identity is all-or-nothing.
        registered_case = (
            case_id is not None
            or definition_digest is not None
            or definition_revision_id is not None
            or claim_id is not None
            or baseline_id is not None
            or baseline_digest is not None
        )
        if (case_id is None) != (definition_digest is None):
            raise HTTPException(
                status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="case_id and definition_digest must be both present or both absent.",
            )
        if registered_case and (case_id is None or definition_digest is None or definition_revision_id is None):
            raise HTTPException(
                status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Registered-case claims require case_id, definition_digest and definition_revision_id.",
            )
        if definition_revision_id is not None and not registered_case:
            raise HTTPException(
                status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="definition_revision_id is only valid for registered-case claims.",
            )
        # Ordinary claims must not carry registered-case-only identity.
        if not registered_case and (claim_id is not None or baseline_id is not None or baseline_digest is not None):
            raise HTTPException(
                status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Registered-case identity fields are not valid for ordinary execution claims.",
            )
        if case_id is not None:
            if not _is_valid_identifier(case_id):
                raise HTTPException(
                    status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="case_id must be a valid identifier.",
                )
            if not _is_valid_digest(definition_digest):
                raise HTTPException(
                    status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="definition_digest must be a valid SHA-256 digest.",
                )
            if not _is_valid_identifier(definition_revision_id):
                raise HTTPException(
                    status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="definition_revision_id must be a valid identifier.",
                )
            if claim_id is None:
                claim_id = claim_in.idempotency_key
            if baseline_id is not None and not _is_valid_identifier(baseline_id):
                raise HTTPException(
                    status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="baseline_id must be a valid identifier.",
                )
            if baseline_digest is not None and not _is_valid_digest(baseline_digest):
                raise HTTPException(
                    status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="baseline_digest must be a valid SHA-256 digest.",
                )
            if claim_in.revision_id is None:
                raise HTTPException(
                    status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="revision_id is required for registered-case execution.",
                )
            # Derive and validate baseline identity against the immutable revision.
            rev_for_binding = self.get_revision(workflow_id, claim_in.revision_id)
            if rev_for_binding is None:
                raise HTTPException(
                    status_code=http_status.HTTP_404_NOT_FOUND,
                    detail=f"Revision '{claim_in.revision_id}' not found for workflow '{workflow_id}'.",
                )
            revision_baseline_id = getattr(rev_for_binding, "baseline_id", None)
            revision_baseline_digest = getattr(rev_for_binding, "baseline_digest", None)
            rb = getattr(rev_for_binding, "requirements_baseline", None)
            if isinstance(rb, dict):
                if revision_baseline_id is None:
                    revision_baseline_id = rb.get("baseline_id")
                if revision_baseline_digest is None:
                    revision_baseline_digest = rb.get("baseline_digest")
            # Validate supplied baseline identity against the immutable revision.
            revision_has_baseline = (
                revision_baseline_id is not None or revision_baseline_digest is not None
            )
            if revision_has_baseline:
                # Malformed revision baseline association.
                if (revision_baseline_id is None) != (revision_baseline_digest is None):
                    raise HTTPException(
                        status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
                        detail="Registered-case baseline association is malformed.",
                    )
                if baseline_id is not None and baseline_id != revision_baseline_id:
                    raise HTTPException(
                        status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
                        detail="baseline_id contradicts the workflow revision baseline.",
                    )
                if baseline_digest is not None and baseline_digest != revision_baseline_digest:
                    raise HTTPException(
                        status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
                        detail="baseline_digest contradicts the workflow revision baseline.",
                    )
                if baseline_id is None:
                    baseline_id = revision_baseline_id
                if baseline_digest is None:
                    baseline_digest = revision_baseline_digest
            else:
                # Historical revisions without baseline association remain valid.
                if baseline_id is not None or baseline_digest is not None:
                    raise HTTPException(
                        status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
                        detail="baseline_id contradicts the workflow revision baseline.",
                    )

        existing = (
            self.db.query(WorkflowExecutionModel)
            .filter(
                WorkflowExecutionModel.workflow_id == workflow_id,
                WorkflowExecutionModel.idempotency_key == clean_idem,
            )
            .first()
        )
        if existing:
            return self._classify_existing_claim(
                existing,
                clean_idem=clean_idem,
                revision_id=rev_id,
                input_digest=input_digest,
                case_id=case_id,
                definition_digest=definition_digest,
                definition_revision_id=definition_revision_id,
                baseline_id=baseline_id,
                baseline_digest=baseline_digest,
                claim_id=claim_id,
            )

        exec_obj = WorkflowExecutionModel(
            workflow_id=workflow_id,
            revision_id=rev_id,
            idempotency_key=clean_idem,
            input_digest=input_digest,
            status=claim_in.initial_status or "running",
            input_data=claim_in.input_payload,
            ai_provider=claim_in.ai_provider,
            ai_model=claim_in.ai_model,
            case_id=case_id,
            definition_digest=definition_digest,
            claim_id=claim_id,
            baseline_id=baseline_id,
            baseline_digest=baseline_digest,
            definition_revision_id=definition_revision_id,
        )

        try:
            self.db.add(exec_obj)
            self.db.commit()
            self.db.refresh(exec_obj)
            return ExecutionClaimResponse(
                outcome=ExecutionClaimOutcome.NEWLY_CLAIMED,
                should_dispatch=True,
                execution_id=exec_obj.id,
                execution=WorkflowExecutionRead.model_validate(exec_obj),
                idempotency_key=clean_idem,
                input_digest=input_digest,
                revision_id=rev_id,
            )
        except IntegrityError:
            self.db.rollback()
            winner = (
                self.db.query(WorkflowExecutionModel)
                .filter(
                    WorkflowExecutionModel.workflow_id == workflow_id,
                    WorkflowExecutionModel.idempotency_key == clean_idem,
                )
                .first()
            )
            if winner:
                return self._classify_existing_claim(
                    winner,
                    clean_idem=clean_idem,
                    revision_id=rev_id,
                    input_digest=input_digest,
                    case_id=case_id,
                    definition_digest=definition_digest,
                    definition_revision_id=definition_revision_id,
                    baseline_id=baseline_id,
                    baseline_digest=baseline_digest,
                    claim_id=claim_id,
                )
            raise
        except SQLAlchemyError as exc:
            self.db.rollback()
            logger.error("Failed to claim execution: %s", type(exc).__name__)
            raise

    def verify_execution_digests(
        self,
        execution_id: str,
        *,
        expected_input_payload: Optional[Dict[str, Any]] = None,
        expected_graph_digest: Optional[str] = None,
    ) -> WorkflowExecutionModel:
        """Verify stored input_digest, revision graph digest, and execution receipt linkage."""
        record = self.get_execution(execution_id)
        if not record:
            raise HTTPException(
                status_code=http_status.HTTP_404_NOT_FOUND,
                detail=f"Execution record with ID '{execution_id}' not found.",
            )
        stored_input_digest = compute_input_digest(record.input_data)
        if record.input_digest and record.input_digest != stored_input_digest:
            raise DigestMismatchError(
                f"Execution '{execution_id}' stored input_digest does not match stored input_data."
            )
        if expected_input_payload is not None:
            expected_digest = compute_input_digest(expected_input_payload)
            if (record.input_digest or stored_input_digest) != expected_digest:
                raise DigestMismatchError(
                    f"Execution '{execution_id}' input_digest does not match expected input payload."
                )
        if expected_graph_digest is not None:
            if not record.revision_id:
                raise DigestMismatchError(
                    f"Execution '{execution_id}' has no revision_id to verify graph digest."
                )
            rev = self.get_revision(record.workflow_id, record.revision_id)
            if not rev:
                raise DigestMismatchError(
                    f"Revision '{record.revision_id}' for execution '{execution_id}' not found."
                )
            actual_graph_digest = compute_graph_digest(rev.snapshot)
            if actual_graph_digest != expected_graph_digest:
                raise DigestMismatchError(
                    f"Revision '{record.revision_id}' graph digest mismatch."
                )
        return record

    def create_execution(
        self,
        execution_in: WorkflowExecutionCreate,
        workflow_id: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        *,
        trusted_runner: bool = False,
    ) -> WorkflowExecutionModel:
        """Persist an execution record atomically, validating (workflow_id, idempotency_key, revision_id, input_digest)."""
        target_wf_id = workflow_id or execution_in.workflow_id
        if not target_wf_id:
            raise ValueError("workflow_id is required to create an execution record.")

        wf = self.get_workflow(target_wf_id, include_inactive=True)
        if not wf:
            raise HTTPException(
                status_code=http_status.HTTP_404_NOT_FOUND,
                detail=f"Workflow '{target_wf_id}' not found.",
            )

        rev_id = execution_in.revision_id
        if rev_id is not None:
            rev = self.get_revision(target_wf_id, rev_id)
            if not rev:
                raise HTTPException(
                    status_code=http_status.HTTP_404_NOT_FOUND,
                    detail=f"Revision '{rev_id}' not found for workflow '{target_wf_id}'.",
                )

        raw_idem = idempotency_key if idempotency_key is not None else execution_in.idempotency_key
        clean_idem = raw_idem.strip() if isinstance(raw_idem, str) and raw_idem.strip() else None
        input_digest = compute_input_digest(execution_in.input_payload)

        if clean_idem is not None:
            existing = (
                self.db.query(WorkflowExecutionModel)
                .filter(
                    WorkflowExecutionModel.workflow_id == target_wf_id,
                    WorkflowExecutionModel.idempotency_key == clean_idem,
                )
                .first()
            )
            if existing:
                conflict_reason = self._evaluate_idempotency_match(
                    existing, revision_id=rev_id, input_digest=input_digest
                )
                if conflict_reason is not None:
                    raise IdempotencyConflictError(conflict_reason, existing_execution=existing)
                return existing

        normalized_status = normalize_execution_status(execution_in.status)
        stored_status = execution_in.status if execution_in.status else normalized_status
        completed_at = (
            datetime.now(timezone.utc)
            if normalized_status in ("completed", "failed", "repaired", "cancelled")
            else None
        )

        exec_obj = WorkflowExecutionModel(
            workflow_id=target_wf_id,
            revision_id=rev_id,
            idempotency_key=clean_idem,
            input_digest=input_digest,
            is_trusted=bool(trusted_runner),
            status=stored_status,
            input_data=execution_in.input_payload,
            output_data=execution_in.output_result,
            error_message=execution_in.error_message,
            error_code=execution_in.error_code,
            failed_node_id=execution_in.failed_node_id,
            execution_duration=execution_in.execution_duration,
            repair_attempts=execution_in.repair_attempts,
            node_logs=execution_in.node_logs,
            metrics=execution_in.metrics,
            token_usage=execution_in.token_usage,
            ai_provider=execution_in.ai_provider,
            ai_model=execution_in.ai_model,
            estimated_cost=execution_in.estimated_cost,
            completed_at=completed_at,
        )

        try:
            self.db.add(exec_obj)
            self.db.commit()
            self.db.refresh(exec_obj)
            return exec_obj
        except IntegrityError as exc:
            self.db.rollback()
            if clean_idem is not None:
                winner = (
                    self.db.query(WorkflowExecutionModel)
                    .filter(
                        WorkflowExecutionModel.workflow_id == target_wf_id,
                        WorkflowExecutionModel.idempotency_key == clean_idem,
                    )
                    .first()
                )
                if winner:
                    conflict_reason = self._evaluate_idempotency_match(
                        winner, revision_id=rev_id, input_digest=input_digest
                    )
                    if conflict_reason is not None:
                        raise IdempotencyConflictError(conflict_reason, existing_execution=winner)
                    return winner
            logger.error("Failed to create execution record: %s", type(exc).__name__)
            raise
        except SQLAlchemyError as exc:
            self.db.rollback()
            logger.error("Failed to create execution record: %s", type(exc).__name__)
            raise

    def get_execution(self, execution_id: str) -> Optional[WorkflowExecutionModel]:
        """Fetch an execution record by ID."""
        return (
            self.db.query(WorkflowExecutionModel)
            .filter(WorkflowExecutionModel.id == execution_id)
            .first()
        )

    def get_authorized_execution_receipt(
        self, execution_id: str, principal: VerifiedPrincipal
    ) -> WorkflowExecutionModel:
        """Fetch an execution receipt (404 if missing) and verify workflow ownership (403 if denied)."""
        record = self.get_execution(execution_id)
        if not record:
            raise HTTPException(
                status_code=http_status.HTTP_404_NOT_FOUND,
                detail=f"Execution record with ID '{execution_id}' not found.",
            )
        if record.workflow:
            authorize_workflow_owner(record.workflow, principal)
        elif not (principal.is_admin or principal.is_service_principal):
            raise HTTPException(
                status_code=http_status.HTTP_403_FORBIDDEN,
                detail=f"Access denied: execution '{execution_id}' has no accessible workflow owner.",
            )
        return record

    def get_registered_case_provenance(
        self, execution_id: str, principal: VerifiedPrincipal
    ):
        """Return protected provenance for a registered-case execution, or None."""
        record = self.get_execution(execution_id)
        if not record:
            raise HTTPException(
                status_code=http_status.HTTP_404_NOT_FOUND,
                detail=f"Execution record with ID '{execution_id}' not found.",
            )
        if record.workflow:
            authorize_workflow_owner(record.workflow, principal)
        elif not (principal.is_admin or principal.is_service_principal):
            raise HTTPException(
                status_code=http_status.HTTP_403_FORBIDDEN,
                detail=f"Access denied: execution '{execution_id}' has no accessible workflow owner.",
            )
        if record.case_id is None or record.definition_digest is None or record.definition_revision_id is None:
            return None
        owner_id = record.workflow.owner_id if record.workflow else None
        if owner_id is None:
            return None
        claim_id = record.claim_id or record.idempotency_key or record.id
        stored_baseline_id = record.baseline_id
        stored_baseline_digest = record.baseline_digest

        # Resolve the authoritative revision baseline for validation/fallback.
        rev = self.get_revision(record.workflow_id, record.revision_id) if record.revision_id else None
        revision_baseline_id = None
        revision_baseline_digest = None
        if rev is not None:
            revision_baseline_id = getattr(rev, "baseline_id", None)
            revision_baseline_digest = getattr(rev, "baseline_digest", None)
            rb = getattr(rev, "requirements_baseline", None)
            if isinstance(rb, dict):
                revision_baseline_id = revision_baseline_id or rb.get("baseline_id")
                revision_baseline_digest = revision_baseline_digest or rb.get("baseline_digest")

        stored_present = stored_baseline_id is not None or stored_baseline_digest is not None
        if stored_present:
            # Stored baseline information must be complete.
            if stored_baseline_id is None or stored_baseline_digest is None:
                return None
            # Validate against the authoritative revision when available.
            revision_present = (
                revision_baseline_id is not None or revision_baseline_digest is not None
            )
            if revision_present:
                if revision_baseline_id is None or revision_baseline_digest is None:
                    return None
                if stored_baseline_id != revision_baseline_id:
                    return None
                if stored_baseline_digest != revision_baseline_digest:
                    return None
            baseline_id = stored_baseline_id
            baseline_digest = stored_baseline_digest
        else:
            # Legacy fallback is permitted only when stored baseline is absent.
            if revision_baseline_id is None or revision_baseline_digest is None:
                return None
            baseline_id = revision_baseline_id
            baseline_digest = revision_baseline_digest
        if baseline_id is None or baseline_digest is None:
            return None
        definition_revision_id = record.definition_revision_id
        return RegisteredClaimProvenance(
            claim_id=claim_id,
            execution_id=record.id,
            owner_id=owner_id,
            workflow_id=record.workflow_id,
            workflow_revision_id=record.revision_id or "",
            baseline_id=baseline_id,
            baseline_digest=baseline_digest,
            case_id=record.case_id,
            definition_revision_id=definition_revision_id,
            definition_digest=record.definition_digest,
            input_digest=record.input_digest or "",
            idempotency_key=record.idempotency_key or "",
        )

    def update_execution(
        self,
        execution_id: str,
        execution_in: WorkflowExecutionUpdate,
        *,
        principal: Optional[VerifiedPrincipal] = None,
        trusted_runner: Optional[bool] = None,
    ) -> Optional[WorkflowExecutionModel]:
        """Update execution status, outputs, errors, and telemetry.

        Only the trusted server-side runner (in-process ``trusted_runner=True`` or
        a server-verified ``service_principal`` / ``admin``) may write execution
        receipt evidence. Ordinary workflow owners are rejected with HTTP 403.
        """
        if principal is not None:
            is_trusted_actor = bool(principal.is_service_principal or principal.is_admin)
        else:
            is_trusted_actor = True if trusted_runner is None else bool(trusted_runner)

        if not is_trusted_actor:
            raise HTTPException(
                status_code=http_status.HTTP_403_FORBIDDEN,
                detail="Only the trusted execution runner may modify terminal execution evidence.",
            )

        exec_obj = self.get_execution(execution_id)
        if not exec_obj:
            return None

        update_data = execution_in.model_dump(exclude_unset=True)
        update_data.pop("output", None)
        for field, value in update_data.items():
            if field == "status" and value is not None:
                exec_obj.status = value
                if normalize_execution_status(value) in ("completed", "failed", "repaired", "cancelled") and not exec_obj.completed_at:
                    exec_obj.completed_at = datetime.now(timezone.utc)
            elif field == "output_result":
                exec_obj.output_data = value
            else:
                setattr(exec_obj, field, value)
        exec_obj.is_trusted = True

        try:
            self.db.commit()
            self.db.refresh(exec_obj)
            return exec_obj
        except SQLAlchemyError as exc:
            self.db.rollback()
            logger.error("Failed to update execution id=%s: %s", execution_id, type(exc).__name__)
            raise

    def list_executions(
        self,
        workflow_id: Optional[str] = None,
        revision_id: Optional[str] = None,
        skip: int = 0,
        limit: int = 50,
        status: Optional[str] = None,
        owner_id: Optional[str] = None,
        include_all_owners: bool = False,
    ) -> List[WorkflowExecutionModel]:
        """Fetch execution history records scoped to the verified owner."""
        query = self.db.query(WorkflowExecutionModel)
        if not include_all_owners:
            if not owner_id:
                return []
            query = query.join(
                WorkflowModel, WorkflowExecutionModel.workflow_id == WorkflowModel.id
            ).filter(WorkflowModel.owner_id == owner_id)
        if workflow_id:
            query = query.filter(WorkflowExecutionModel.workflow_id == workflow_id)
        if revision_id:
            query = query.filter(WorkflowExecutionModel.revision_id == revision_id)
        if status:
            target = normalize_execution_status(status)
            if target == "completed":
                query = query.filter(
                    func.lower(WorkflowExecutionModel.status).in_(("completed", "succeeded", "success"))
                )
            elif target == "failed":
                query = query.filter(
                    func.lower(WorkflowExecutionModel.status).in_(("failed", "error"))
                )
            elif target == "cancelled":
                query = query.filter(
                    func.lower(WorkflowExecutionModel.status).in_(("cancelled", "canceled"))
                )
            else:
                query = query.filter(
                    (func.lower(WorkflowExecutionModel.status) == target.lower())
                    | (WorkflowExecutionModel.status == status)
                )

        return (
            query.order_by(WorkflowExecutionModel.started_at.desc())
            .offset(skip)
            .limit(limit)
            .all()
        )

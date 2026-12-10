"""Service layer for workflow persistence, ownership, immutable revisions, and executions."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException, status as http_status
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.security import VerifiedPrincipal, authorize_workflow_owner
from app.models.workflow import (
    WorkflowExecutionModel,
    WorkflowModel,
    WorkflowRevisionModel,
)
from app.schemas.workflow import (
    WorkflowCreate,
    WorkflowExecutionCreate,
    WorkflowExecutionUpdate,
    WorkflowUpdate,
)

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


class RevisionConflictError(Exception):
    """Raised when an expected active revision ID no longer matches the stored workflow."""


class RevisionEligibilityError(Exception):
    """Raised when a revision lacks valid passing execution evidence for promotion/restoration."""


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
        self, workflow_in: WorkflowCreate, creator_id: str = "default-owner"
    ) -> WorkflowModel:
        """Create a workflow with an authoritative ID and atomic initial immutable Revision 1."""
        authoritative_id = str(uuid.uuid4())
        rev_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc)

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
        )
        db_obj.workflow_json = db_obj.to_canonical_dict()

        rev_obj = WorkflowRevisionModel(
            id=rev_id,
            workflow_id=authoritative_id,
            revision_number=1,
            version=db_obj.version,
            snapshot=db_obj.workflow_json,
            change_summary="Initial workflow creation",
            created_by=creator_id,
            is_active=True,
            is_verified=False,
            created_at=now,
        )

        try:
            self.db.add(db_obj)
            self.db.flush()
            self.db.add(rev_obj)
            self.db.commit()
            self.db.refresh(db_obj)
            return db_obj
        except SQLAlchemyError as exc:
            self.db.rollback()
            logger.error("Failed to create workflow: %s", type(exc).__name__)
            raise

    def update_workflow(
        self,
        workflow_id: str,
        workflow_in: WorkflowUpdate,
        modifier_id: str = "default-owner",
        change_summary: Optional[str] = None,
    ) -> Optional[WorkflowModel]:
        """Update workflow fields and append a new immutable revision atomically."""
        db_obj = self.get_workflow(workflow_id)
        if not db_obj:
            return None

        update_data = workflow_in.model_dump(exclude_unset=True)
        for field, value in update_data.items():
            if field == "configuration" and value is not None:
                db_obj.configuration = (
                    value.model_dump() if hasattr(value, "model_dump") else dict(value)
                )
            else:
                setattr(db_obj, field, value)

        now = datetime.now(timezone.utc)
        next_rev_num = (db_obj.current_revision_number or 0) + 1
        new_rev_id = str(uuid.uuid4())

        db_obj.current_revision_number = next_rev_num
        db_obj.active_revision_id = new_rev_id
        db_obj.updated_at = now
        db_obj.workflow_json = db_obj.to_canonical_dict()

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
            change_summary=change_summary or "Workflow updated",
            created_by=modifier_id,
            is_active=True,
            is_verified=False,
            created_at=now,
        )

        try:
            self.db.add(new_rev)
            self.db.commit()
            self.db.refresh(db_obj)
            return db_obj
        except SQLAlchemyError as exc:
            self.db.rollback()
            logger.error("Failed to update workflow id=%s: %s", workflow_id, type(exc).__name__)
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

    def promote_revision(
        self,
        workflow_id: str,
        revision_id: str,
        *,
        expected_revision_id: Optional[str] = None,
        execution_id: Optional[str] = None,
    ) -> WorkflowRevisionModel:
        """Promote a revision atomically after verifying passing execution evidence."""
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

        if expected_revision_id is not None and wf.active_revision_id != expected_revision_id:
            raise RevisionConflictError(
                f"Active revision mismatch: expected '{expected_revision_id}', found '{wf.active_revision_id}'."
            )

        # Require passing completed execution evidence (case-insensitive across legacy/modern)
        exec_query = self.db.query(WorkflowExecutionModel).filter(
            WorkflowExecutionModel.workflow_id == workflow_id,
            func.lower(WorkflowExecutionModel.status).in_(("completed", "succeeded", "success")),
        )
        if execution_id:
            exec_query = exec_query.filter(
                WorkflowExecutionModel.id == execution_id,
                (WorkflowExecutionModel.revision_id == revision_id)
                | (WorkflowExecutionModel.revision_id.is_(None)),
            )
        else:
            exec_query = exec_query.filter(WorkflowExecutionModel.revision_id == revision_id)

        passing_exec = exec_query.order_by(WorkflowExecutionModel.started_at.desc()).first()
        if not passing_exec and not target_rev.is_verified:
            raise RevisionEligibilityError(
                f"Revision '{revision_id}' cannot be promoted without passing 'completed' execution evidence."
            )

        # Transactionally update active pointer (checked against expected_revision_id if supplied)
        wf_update_query = self.db.query(WorkflowModel).filter(WorkflowModel.id == workflow_id)
        if expected_revision_id is not None:
            wf_update_query = wf_update_query.filter(
                WorkflowModel.active_revision_id == expected_revision_id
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

        rev_updates: Dict[str, Any] = {"is_active": True, "is_verified": True}
        if passing_exec:
            rev_updates["last_execution_id"] = passing_exec.id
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
        expected_revision_id: Optional[str] = None,
        summary: Optional[str] = None,
    ) -> WorkflowRevisionModel:
        """Restore a verified historical revision by appending a new immutable revision."""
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

        if expected_revision_id is not None and wf.active_revision_id != expected_revision_id:
            raise RevisionConflictError(
                f"Active revision mismatch: expected '{expected_revision_id}', found '{wf.active_revision_id}'."
            )

        now = datetime.now(timezone.utc)
        next_rev_num = (wf.current_revision_number or 0) + 1
        restored_rev_id = str(uuid.uuid4())
        snapshot = dict(target_rev.snapshot or {})

        wf_update_query = self.db.query(WorkflowModel).filter(WorkflowModel.id == workflow_id)
        if expected_revision_id is not None:
            wf_update_query = wf_update_query.filter(
                WorkflowModel.active_revision_id == expected_revision_id
            )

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
            self.db.rollback()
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
            last_execution_id=target_rev.last_execution_id,
            created_at=now,
        )
        self.db.add(restored_rev)
        self.db.commit()
        self.db.refresh(restored_rev)
        return restored_rev

    # ------------------------------------------------------------------
    # Durable Execution Persistence
    # ------------------------------------------------------------------

    def create_execution(
        self,
        execution_in: WorkflowExecutionCreate,
        workflow_id: Optional[str] = None,
        idempotency_key: Optional[str] = None,
    ) -> WorkflowExecutionModel:
        """Persist an execution record atomically, deduplicating by (workflow_id, idempotency_key)."""
        target_wf_id = workflow_id or execution_in.workflow_id
        if not target_wf_id:
            raise ValueError("workflow_id is required to create an execution record.")

        wf = self.get_workflow(target_wf_id, include_inactive=True)
        if not wf:
            raise HTTPException(
                status_code=http_status.HTTP_404_NOT_FOUND,
                detail=f"Workflow '{target_wf_id}' not found.",
            )

        raw_idem = idempotency_key if idempotency_key is not None else execution_in.idempotency_key
        clean_idem = raw_idem.strip() if isinstance(raw_idem, str) and raw_idem.strip() else None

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
                return existing

        rev_id = execution_in.revision_id
        if rev_id is not None:
            rev = self.get_revision(target_wf_id, rev_id)
            if not rev:
                raise HTTPException(
                    status_code=http_status.HTTP_404_NOT_FOUND,
                    detail=f"Revision '{rev_id}' not found for workflow '{target_wf_id}'.",
                )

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
            status=stored_status,
            input_data=execution_in.input_payload,
            output_data=execution_in.output_result,
            error_message=execution_in.error_message,
            execution_duration=execution_in.execution_duration,
            repair_attempts=execution_in.repair_attempts,
            node_logs=execution_in.node_logs,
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

    def update_execution(
        self, execution_id: str, execution_in: WorkflowExecutionUpdate
    ) -> Optional[WorkflowExecutionModel]:
        """Update execution status, outputs, errors, and telemetry."""
        exec_obj = self.get_execution(execution_id)
        if not exec_obj:
            return None

        update_data = execution_in.model_dump(exclude_unset=True)
        for field, value in update_data.items():
            if field == "status" and value is not None:
                exec_obj.status = value
                if normalize_execution_status(value) in ("completed", "failed", "repaired", "cancelled") and not exec_obj.completed_at:
                    exec_obj.completed_at = datetime.now(timezone.utc)
            elif field == "output_result":
                exec_obj.output_data = value
            else:
                setattr(exec_obj, field, value)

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

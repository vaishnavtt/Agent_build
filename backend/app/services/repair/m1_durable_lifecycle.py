"""Member 1 adapters for Member 6 durable lifecycle contracts.

These adapters translate the existing M1 workflow, revision, execution, and
recovery storage into the M6 protocol shapes. They do not create new tables
or duplicate transactional persistence rules.
"""

from __future__ import annotations

from datetime import datetime, timezone

import json
from contextlib import contextmanager
from typing import Any, Optional

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.security import VerifiedPrincipal
from app.models.workflow import (
    WorkflowModel,
    WorkflowRecoveryModel,
    WorkflowRevisionModel,
)
from app.services.repair.recovery_contracts import (
    AttemptReservation,
    RecoveryResult,
    RecoveryAttempt,
    RevisionReference,
    RevisionUpdate,
    WorkflowSnapshot as M6WorkflowSnapshot,
)
from app.services.repair.service import WorkflowSnapshot as M1WorkflowSnapshot
from app.services.workflow_service import (
    RevisionConflictError,
    RevisionEligibilityError,
    WorkflowService,
)


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _m6_snapshot_from_revision(revision: WorkflowRevisionModel) -> M6WorkflowSnapshot:
    return M6WorkflowSnapshot(
        workflow_id=revision.workflow_id,
        revision_id=revision.id,
        graph_json=_json(revision.snapshot or {}),
    )


def _m1_snapshot_from_revision(revision: WorkflowRevisionModel) -> M1WorkflowSnapshot:
    return M1WorkflowSnapshot(
        workflow_id=revision.workflow_id,
        revision_id=revision.id,
        graph_json=_json(revision.snapshot or {}),
    )


def _result_summary(result: RecoveryResult) -> dict[str, Any]:
    return {
        "status": str(result.status),
        "explanation": result.explanation,
        "recorded": result.recorded,
        "promotion": None if result.promotion is None else str(result.promotion),
        "rollback": str(result.rollback),
        "attempt_count": len(result.attempts),
    }


def _attempt_summary(attempt: RecoveryAttempt) -> dict[str, Any]:
    return {
        "number": attempt.number,
        "status": str(attempt.status),
        "proposal": {
            "node_id": attempt.proposal.node_id,
            "field_name": attempt.proposal.field_name,
            "operation": str(attempt.proposal.operation),
            "source_revision_id": attempt.proposal.source_revision_id,
        },
        "candidate": None
        if attempt.candidate is None
        else {"workflow_id": attempt.candidate.workflow_id, "revision_id": attempt.candidate.revision_id},
        "verification": None if attempt.verification is None else str(attempt.verification),
        "explanation": attempt.explanation,
    }


def _existing_foreign_key(db: Session, model: Any, value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    row = db.get(model, value)
    return value if row is not None else None



def _is_unique_violation(exc: Exception) -> bool:
    """Return whether an IntegrityError is a uniqueness conflict."""
    orig = getattr(exc, "orig", None)
    pgcode = getattr(orig, "pgcode", None) or getattr(exc, "pgcode", None)
    if pgcode == "23505":
        return True
    text = f"{exc} {orig}".lower()
    return (
        "unique constraint" in text
        or "unique_constraint" in text
        or "duplicate key" in text
        or "duplicate entry" in text
        or "uniq" in text and "constraint" in text
    )


class _M1AdapterBase:
    def __init__(
        self,
        db: Session,
        principal: VerifiedPrincipal,
        workflow_service: Optional[WorkflowService] = None,
    ) -> None:
        if not isinstance(principal, VerifiedPrincipal) or principal.is_authenticated is not True:
            raise ValueError("An authenticated verified principal is required.")
        self.db = db
        self.principal = principal
        self.service = workflow_service or WorkflowService(db)

    def _authorize(self, workflow_id: str, service: Optional[WorkflowService] = None) -> None:
        target_service = service if service is not None else self.service
        target_service.authorize_workflow(workflow_id, self.principal, include_inactive=True)

    @contextmanager
    def _owned_transaction(self):
        session = Session(self.db.get_bind())
        service = WorkflowService(session)
        try:
            yield session, service
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()


class M1DurableAttempts(_M1AdapterBase):
    """Adapter for ``DurableAttempts``."""

    def _scope_key(self, scope: Any) -> str:
        return f"{scope.workflow_id}:{scope.workflow_revision_id}:{scope.execution_run_id}"

    def _scope_payload(self, scope: Any) -> dict[str, Any]:
        return {
            "workflow_id": getattr(scope, "workflow_id", None),
            "workflow_revision_id": getattr(scope, "workflow_revision_id", None),
            "execution_run_id": getattr(scope, "execution_run_id", None),
        }

    def _scope_rows(self, scope: Any, db: Optional[Session] = None) -> list[WorkflowRecoveryModel]:
        target_db = db if db is not None else self.db
        key = self._scope_key(scope)
        rows = (
            target_db.query(WorkflowRecoveryModel)
            .filter(WorkflowRecoveryModel.workflow_id == scope.workflow_id)
            .all()
        )
        matching: list[WorkflowRecoveryModel] = []
        for row in rows:
            context = row.error_context if isinstance(row.error_context, dict) else {}
            row_key = context.get("scope_key")
            if row_key is None:
                idempotency_key = row.idempotency_key or ""
                if idempotency_key == key or (
                    idempotency_key.startswith(key + ":")
                    and idempotency_key[len(key) + 1 :].isdigit()
                ):
                    row_key = key
            if row_key == key:
                matching.append(row)
        return matching

    def _revision_exists(self, scope: Any, db: Session) -> bool:
        revision = db.get(WorkflowRevisionModel, scope.workflow_revision_id)
        return revision is not None and revision.workflow_id == scope.workflow_id

    def begin(self, scope: Any) -> AttemptReservation:
        key = self._scope_key(scope)
        try:
            with self._owned_transaction() as (db, service):
                self._authorize(scope.workflow_id, service)
                workflow = db.get(WorkflowModel, scope.workflow_id)
                if workflow is None or not self._revision_exists(scope, db):
                    return AttemptReservation.UNAVAILABLE

                from app.models.workflow import WorkflowExecutionModel

                execution_id = _existing_foreign_key(
                    db, WorkflowExecutionModel, scope.execution_run_id
                )
                row = WorkflowRecoveryModel(
                    workflow_id=scope.workflow_id,
                    revision_id=scope.workflow_revision_id,
                    execution_id=execution_id,
                    attempt_number=0,
                    status="claimed",
                    idempotency_key=key,
                    error_context={
                        "scope_key": key,
                        "scope": self._scope_payload(scope),
                    },
                )
                db.add(row)
                return AttemptReservation.RESERVED
        except IntegrityError as exc:
            if _is_unique_violation(exc):
                return AttemptReservation.CONFLICT
            return AttemptReservation.UNAVAILABLE
        except Exception:
            return AttemptReservation.UNAVAILABLE

    def reserve(self, scope: Any, number: int, *, limit: int) -> AttemptReservation:
        key = self._scope_key(scope)
        reserve_key = f"{key}:{number}"
        try:
            with self._owned_transaction() as (db, service):
                self._authorize(scope.workflow_id, service)
                claim = (
                    db.query(WorkflowRecoveryModel)
                    .filter(WorkflowRecoveryModel.idempotency_key == key)
                    .first()
                )
                if claim is None:
                    return AttemptReservation.CONFLICT
                if number > limit:
                    return AttemptReservation.LIMIT_REACHED

                rows = self._scope_rows(scope, db)
                attempt_numbers = [row.attempt_number for row in rows if row.attempt_number > 0]
                current_max = max(attempt_numbers, default=0)
                if number <= current_max or number != current_max + 1:
                    return AttemptReservation.CONFLICT

                from app.models.workflow import WorkflowExecutionModel

                execution_id = _existing_foreign_key(
                    db, WorkflowExecutionModel, scope.execution_run_id
                )
                revision_id = _existing_foreign_key(
                    db, WorkflowRevisionModel, scope.workflow_revision_id
                )
                row = WorkflowRecoveryModel(
                    workflow_id=scope.workflow_id,
                    revision_id=revision_id,
                    execution_id=execution_id,
                    attempt_number=number,
                    status="reserved",
                    idempotency_key=reserve_key,
                    error_context={
                        "scope_key": key,
                        "scope": self._scope_payload(scope),
                    },
                )
                db.add(row)
                return AttemptReservation.RESERVED
        except IntegrityError as exc:
            if _is_unique_violation(exc):
                return AttemptReservation.CONFLICT
            return AttemptReservation.UNAVAILABLE
        except Exception:
            return AttemptReservation.UNAVAILABLE

    def finish(self, scope: Any, result: RecoveryResult) -> None:
        try:
            with self._owned_transaction() as (db, service):
                self._authorize(scope.workflow_id, service)
                rows = self._scope_rows(scope, db)
                claim_rows = [row for row in rows if row.attempt_number == 0]
                now = datetime.now(timezone.utc)
                if len(claim_rows) == 1:
                    claim_row = claim_rows[0]
                    if claim_row.completed_at is None:
                        claim_row.status = str(result.status)
                        claim_row.completed_at = now
                        claim_row.proposed_patch = _result_summary(result)
                elif not rows:
                    from app.models.workflow import WorkflowExecutionModel

                    execution_id = _existing_foreign_key(
                        db, WorkflowExecutionModel, scope.execution_run_id
                    )
                    revision_id = _existing_foreign_key(
                        db, WorkflowRevisionModel, scope.workflow_revision_id
                    )
                    row = WorkflowRecoveryModel(
                        workflow_id=scope.workflow_id,
                        revision_id=revision_id,
                        execution_id=execution_id,
                        attempt_number=0,
                        status=str(result.status),
                        completed_at=now,
                        idempotency_key=self._scope_key(scope),
                        proposed_patch=_result_summary(result),
                        error_context={
                            "scope_key": self._scope_key(scope),
                            "scope": self._scope_payload(scope),
                        },
                    )
                    db.add(row)
        except Exception:
            return

class M1SnapshotSource(_M1AdapterBase):
    """Adapter for ``SnapshotSource``."""

    def save_snapshot(self, workflow_id: str, revision_id: str) -> Optional[M6WorkflowSnapshot]:
        try:
            self._authorize(workflow_id)
            revision = self.service.get_revision(workflow_id, revision_id)
            if revision is None:
                return None
            return _m6_snapshot_from_revision(revision)
        except HTTPException:
            raise
        except Exception:
            return None


class M1RevisionLifecycle(_M1AdapterBase):
    """Adapter for ``RevisionLifecycle``."""

    def promote_candidate(
        self, candidate: M6WorkflowSnapshot, *, expected_revision_id: str
    ) -> RevisionUpdate:
        self._authorize(candidate.workflow_id)
        try:
            with self._owned_transaction() as (db, service):
                service.promote_revision(
                    candidate.workflow_id,
                    candidate.revision_id,
                    expected_active_revision_id=expected_revision_id,
                )
                return RevisionUpdate.CONFIRMED
        except RevisionConflictError:
            return RevisionUpdate.CONFLICT
        except HTTPException as exc:
            if exc.status_code == 409:
                return RevisionUpdate.CONFLICT
            return RevisionUpdate.FAILED
        except Exception:
            return RevisionUpdate.FAILED

    def find_last_working_snapshot(self, workflow_id: str) -> Optional[M6WorkflowSnapshot]:
        try:
            self._authorize(workflow_id)
            revision = self.service.get_last_working_revision(workflow_id)
            if revision is None:
                return None
            return _m6_snapshot_from_revision(revision)
        except HTTPException:
            raise
        except Exception:
            return None

    def restore_snapshot(
        self, snapshot: M6WorkflowSnapshot, *, expected_revision_id: str
    ) -> RevisionUpdate:
        self._authorize(snapshot.workflow_id)
        try:
            with self._owned_transaction() as (db, service):
                service.restore_revision(
                    snapshot.workflow_id,
                    snapshot.revision_id,
                    modifier_id=self.principal.principal_id,
                    expected_active_revision_id=expected_revision_id,
                )
                return RevisionUpdate.CONFIRMED
        except RevisionConflictError:
            return RevisionUpdate.CONFLICT
        except HTTPException as exc:
            if exc.status_code == 409:
                return RevisionUpdate.CONFLICT
            return RevisionUpdate.FAILED
        except Exception:
            return RevisionUpdate.FAILED


class M1RecoveryRecorder(_M1AdapterBase):
    """Adapter for ``RecoveryRecorder``."""

    def _find_rows(self, original: RevisionReference, execution_run_id: str) -> list[WorkflowRecoveryModel]:
        rows = (
            self.db.query(WorkflowRecoveryModel)
            .filter(WorkflowRecoveryModel.workflow_id == original.workflow_id)
            .all()
        )
        matching = []
        for row in rows:
            if row.revision_id == original.revision_id:
                matching.append(row)
        return matching

    def record_attempt(
        self, original: RevisionReference, execution_run_id: str, attempt: RecoveryAttempt
    ) -> None:
        idempotency_key = (
            f"{original.workflow_id}:{original.revision_id}:{execution_run_id}:{attempt.number}"
        )
        try:
            with self._owned_transaction() as (db, service):
                self._authorize(original.workflow_id, service)
                from app.models.workflow import WorkflowExecutionModel

                existing = (
                    db.query(WorkflowRecoveryModel)
                    .filter(WorkflowRecoveryModel.idempotency_key == idempotency_key)
                    .first()
                )
                if existing is not None:
                    return

                execution_id = _existing_foreign_key(
                    db, WorkflowExecutionModel, execution_run_id
                )
                revision_id = _existing_foreign_key(
                    db, WorkflowRevisionModel, original.revision_id
                )
                row = WorkflowRecoveryModel(
                    workflow_id=original.workflow_id,
                    revision_id=revision_id,
                    execution_id=execution_id,
                    attempt_number=attempt.number,
                    status=str(attempt.status),
                    idempotency_key=idempotency_key,
                    proposed_patch=_attempt_summary(attempt),
                    error_context={
                        "original": {
                            "workflow_id": original.workflow_id,
                            "revision_id": original.revision_id,
                        },
                        "execution_run_id": execution_run_id,
                    },
                )
                db.add(row)
        except Exception:
            return

    def record_outcome(self, result: RecoveryResult) -> None:
        idempotency_key = (
            f"{result.original_revision.workflow_id}:"
            f"{result.original_revision.revision_id}:{result.execution_run_id}:outcome"
        )
        try:
            with self._owned_transaction() as (db, service):
                self._authorize(result.original_revision.workflow_id, service)
                existing = (
                    db.query(WorkflowRecoveryModel)
                    .filter(WorkflowRecoveryModel.idempotency_key == idempotency_key)
                    .first()
                )
                if existing is not None:
                    return

                from app.models.workflow import WorkflowExecutionModel

                now = datetime.now(timezone.utc)
                execution_id = _existing_foreign_key(
                    db, WorkflowExecutionModel, result.execution_run_id
                )
                revision_id = _existing_foreign_key(
                    db, WorkflowRevisionModel, result.original_revision.revision_id
                )
                row = WorkflowRecoveryModel(
                    workflow_id=result.original_revision.workflow_id,
                    revision_id=revision_id,
                    execution_id=execution_id,
                    attempt_number=0,
                    status=str(result.status),
                    completed_at=now,
                    idempotency_key=idempotency_key,
                    proposed_patch=_result_summary(result),
                    error_context={
                        "original": {
                            "workflow_id": result.original_revision.workflow_id,
                            "revision_id": result.original_revision.revision_id,
                        },
                        "execution_run_id": result.execution_run_id,
                    },
                )
                db.add(row)
        except Exception:
            return



class M1RepairRepository(_M1AdapterBase):
    """Adapter for ``RepairRepository``."""

    def save_snapshot(self, workflow_id: str, revision_id: str) -> M1WorkflowSnapshot:
        self._authorize(workflow_id)
        revision = self.service.get_revision(workflow_id, revision_id)
        if revision is None:
            raise ValueError(f"Revision '{revision_id}' was not found for workflow '{workflow_id}'.")
        return _m1_snapshot_from_revision(revision)

    def record_repair_result(self, execution_run_id: str, result: RecoveryResult) -> None:
        M1RecoveryRecorder(self.db, self.principal, self.service).record_outcome(result)

    def find_last_working_snapshot(self, workflow_id: str) -> Optional[M1WorkflowSnapshot]:
        self._authorize(workflow_id)
        revision = self.service.get_last_working_revision(workflow_id)
        if revision is None:
            return None
        return _m1_snapshot_from_revision(revision)

    def restore_snapshot(self, snapshot: M1WorkflowSnapshot, *, expected_revision_id: str) -> bool:
        try:
            with self._owned_transaction() as (db, service):
                self._authorize(snapshot.workflow_id, service)
                service.restore_revision(
                    snapshot.workflow_id,
                    snapshot.revision_id,
                    modifier_id=self.principal.principal_id,
                    expected_active_revision_id=expected_revision_id,
                )
                return True
        except HTTPException:
            raise
        except (RevisionConflictError, HTTPException):
            return False
        except Exception:
            return False


class M1DurableLifecycleProvider:
    """Convenience container exposing all M1-side M6 adapters."""

    def __init__(
        self,
        db: Session,
        principal: VerifiedPrincipal,
        workflow_service: Optional[WorkflowService] = None,
    ) -> None:
        if not isinstance(principal, VerifiedPrincipal) or principal.is_authenticated is not True:
            raise ValueError("An authenticated verified principal is required.")
        self.db = db
        self.principal = principal
        self.service = workflow_service or WorkflowService(db)
        self.attempts = M1DurableAttempts(db, principal, self.service)
        self.snapshots = M1SnapshotSource(db, principal, self.service)
        self.lifecycle = M1RevisionLifecycle(db, principal, self.service)
        self.recorder = M1RecoveryRecorder(db, principal, self.service)
        self.repository = M1RepairRepository(db, principal, self.service)
        # Backwards-friendly aliases for RepairBindings.
        self.access = None
        self.history = None


# Backwards-friendly aliases used by M6 composition code.
DurableAttempts = M1DurableAttempts
SnapshotSource = M1SnapshotSource
RevisionLifecycle = M1RevisionLifecycle
RecoveryRecorder = M1RecoveryRecorder
RepairRepository = M1RepairRepository

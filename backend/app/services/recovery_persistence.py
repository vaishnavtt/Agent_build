"""Member 1 production persistence adapters for Member 6 recovery protocols.

Implements the exact Member 6 protocols defined in
``app.services.repair.recovery_contracts`` and ``app.services.repair.history``
on top of M1's existing SQLAlchemy models and transaction conventions:

- ``DurableAttempts``  -> :class:`M1DurableAttempts`
- ``RecoveryRecorder`` -> :class:`M1RecoveryRecorder`
- ``HistorySource``   -> :class:`M1HistorySource`
- ``RevisionLifecycle`` -> :class:`M1RevisionLifecycle`

All writes go through :class:`app.services.workflow_service.WorkflowService`
so existing ownership, trusted-service, digest and atomic revision rules apply.
Client-supplied trust claims are never accepted.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional, Tuple

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.security import VerifiedPrincipal
from app.models.workflow import (
    WorkflowRecoveryModel,
    WorkflowRevisionModel,
)
from app.schemas import repair as repair_schemas
from app.schemas.repair import (
    CandidateExecution,
    RepairOperation,
    RollbackStatus,
    VerificationResult,
    VerificationStatus,
)
from app.services.repair.graph_policy import GraphOperation
from app.services.repair.history import HistoryPage, StoredRecovery
from app.services.repair.recovery_contracts import (
    AttemptReservation,
    AttemptStatus,
    DurableAttempts,
    ProposalReference,
    RecoveryAttempt,
    RecoveryRecorder,
    RecoveryResult,
    RecoveryScope,
    RecoveryStatus,
    RevisionConflict,
    RevisionLifecycle,
    RevisionReference,
    RevisionUpdate,
    SnapshotSource,
)
from app.services.repair.service import WorkflowSnapshot
from app.services.workflow_service import (
    DigestMismatchError,
    RevisionConflictError,
    RevisionEligibilityError,
    WorkflowService,
)

# Backwards-compatible aliases; these are the exact Member 6 contract types so
# identity comparisons in the M6 runtime (``claim is AttemptReservation.RESERVED``)
# keep working when these adapters are bound into ``RepairBindings``.
M1AttemptReservation = AttemptReservation
M1RevisionUpdate = RevisionUpdate
M1StoredRecovery = StoredRecovery
M1HistoryPage = HistoryPage

SessionFactory = Callable[[], Session]

TERMINAL_RECOVERY_STATUSES = frozenset(
    {
        RecoveryStatus.VERIFIED_PENDING_PROMOTION.value,
        RecoveryStatus.PROMOTED.value,
        RecoveryStatus.ROLLED_BACK.value,
        RecoveryStatus.REPAIR_FAILED.value,
        RecoveryStatus.HUMAN_REVIEW.value,
        RecoveryStatus.UNRESOLVED.value,
        RecoveryStatus.ATTEMPT_LIMIT_REACHED.value,
        RecoveryStatus.APPLICATION_FAILED.value,
        RecoveryStatus.VERIFICATION_UNAVAILABLE.value,
        "verification_failed",
    }
)


def _enum_str(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, Enum):
        return str(value.value)
    return str(value)


def _scope_fields(scope: Any) -> Tuple[str, str, str]:
    """Extract and validate the Member 6 ``RecoveryScope`` identity triple."""
    wf_id = getattr(scope, "workflow_id", None)
    rev_id = getattr(scope, "workflow_revision_id", None)
    exec_id = getattr(scope, "execution_run_id", None)
    if not wf_id or not rev_id or not exec_id:
        raise ValueError(
            "RecoveryScope must include workflow_id, workflow_revision_id, and execution_run_id."
        )
    return str(wf_id), str(rev_id), str(exec_id)


def _idempotency_key(wf_id: str, rev_id: str, exec_id: str, number: int) -> str:
    """Stable, length-bounded durable key for one (scope, attempt) reservation."""
    raw = f"{wf_id}:{rev_id}:{exec_id}:{int(number)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _serialize(value: Any) -> Any:
    """JSON-safe serialization of contract/dataclass/pydantic evidence payloads."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Enum):
        return value.value
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        return _serialize(model_dump(mode="json"))
    if isinstance(value, Mapping):
        return {str(k): _serialize(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_serialize(v) for v in value]
    if hasattr(value, "__dataclass_fields__"):
        return {name: _serialize(getattr(value, name)) for name in value.__dataclass_fields__}
    if hasattr(value, "__dict__") and not isinstance(value, type):
        return {str(k): _serialize(v) for k, v in vars(value).items() if not str(k).startswith("_")}
    return str(value)


def _proposal_payload(proposal: Any) -> Optional[dict]:
    if proposal is None:
        return None
    operation = getattr(proposal, "operation", None)
    return {
        "node_id": getattr(proposal, "node_id", None) or getattr(proposal, "edge_id", None),
        "field_name": getattr(proposal, "field_name", None),
        "operation": _enum_str(operation),
        "source_revision_id": getattr(proposal, "source_revision_id", None),
    }


def _restore_proposal(payload: Any) -> Any:
    if not isinstance(payload, Mapping):
        return None
    operation: Any = None
    raw_op = payload.get("operation")
    if isinstance(raw_op, str):
        try:
            operation = RepairOperation(raw_op)
        except ValueError:
            try:
                operation = GraphOperation(raw_op)
            except ValueError:
                operation = raw_op
    from app.services.repair.recovery_contracts import ProposalReference as _ProposalReference

    return _ProposalReference(
        node_id=str(payload.get("node_id") or ""),
        field_name=str(payload.get("field_name") or ""),
        operation=operation,
        source_revision_id=str(payload.get("source_revision_id") or ""),
    )


def _attempt_status(raw: Any) -> AttemptStatus:
    value = (_enum_str(raw) or "").strip().lower()
    try:
        return AttemptStatus(value)
    except ValueError:
        return AttemptStatus.STARTED


def _recovery_status(raw: Any) -> RecoveryStatus:
    value = (_enum_str(raw) or "").strip().lower()
    try:
        return RecoveryStatus(value)
    except ValueError:
        return RecoveryStatus.UNRESOLVED


def _restore_verification(payload: Any) -> Optional[VerificationResult]:
    if not isinstance(payload, Mapping):
        return None
    try:
        return VerificationResult.model_validate(dict(payload))
    except Exception:
        return None


def _verification_payload(result: Any) -> Optional[dict]:
    """Serialize a Member 6 ``VerificationResult`` for durable storage."""
    if result is None:
        return None
    try:
        serialized = VerificationResult.model_validate(
            result.model_dump() if hasattr(result, "model_dump") else dict(result)
        ).model_dump(mode="json")
    except Exception:
        return _serialize(result) if isinstance(result, Mapping) else None
    if not isinstance(serialized, dict):
        return None
    return serialized


class M1DurableAttempts:
    """Production SQLAlchemy implementation of Member 6's ``DurableAttempts``.

    ``begin`` claims the recovery scope exactly once (idempotent replay returns
    ``CONFLICT``), ``reserve`` atomically claims the next attempt number under a
    database unique constraint, and ``finish`` durably records the terminal
    outcome. The hard attempt cap is enforced from persisted state, so it
    survives restarts and concurrent workers.
    """

    def __init__(
        self,
        session_factory: SessionFactory,
        *,
        principal: Optional[VerifiedPrincipal] = None,
        attempt_limit: int = 2,
    ) -> None:
        self._session_factory = session_factory
        self._principal = principal
        self._attempt_limit = max(1, int(attempt_limit))

    # -- internal helpers -------------------------------------------------

    def _scope_rows(self, db: Session, wf_id: str, rev_id: str, exec_id: str):
        return (
            db.query(WorkflowRecoveryModel)
            .filter(
                WorkflowRecoveryModel.workflow_id == wf_id,
                WorkflowRecoveryModel.revision_id == rev_id,
                WorkflowRecoveryModel.execution_id == exec_id,
            )
            .order_by(WorkflowRecoveryModel.attempt_number.asc())
            .all()
        )

    def _scope_exists(self, db: Session, wf_id: str, rev_id: str, exec_id: str) -> bool:
        svc = WorkflowService(db)
        if self._principal is not None:
            try:
                svc.authorize_workflow(wf_id, self._principal, include_inactive=True)
            except HTTPException:
                return False
        elif not svc.get_workflow(wf_id, include_inactive=True):
            return False
        if not svc.get_revision(wf_id, rev_id):
            return False
        ex = svc.get_execution(exec_id)
        if not ex or ex.workflow_id != wf_id:
            return False
        if ex.revision_id is not None and ex.revision_id != rev_id:
            return False
        return True

    # -- DurableAttempts protocol ------------------------------------------

    def begin(self, scope: RecoveryScope) -> AttemptReservation:
        """Claim the recovery once for this scope, including completed requests."""
        wf_id, rev_id, exec_id = _scope_fields(scope)
        db = self._session_factory()
        try:
            if not self._scope_exists(db, wf_id, rev_id, exec_id):
                return AttemptReservation.UNAVAILABLE
            if self._scope_rows(db, wf_id, rev_id, exec_id):
                return AttemptReservation.CONFLICT
            db.add(
                WorkflowRecoveryModel(
                    workflow_id=wf_id,
                    revision_id=rev_id,
                    execution_id=exec_id,
                    attempt_number=0,
                    status="reserved",
                    attempt_status=None,
                    idempotency_key=_idempotency_key(wf_id, rev_id, exec_id, 0),
                )
            )
            db.commit()
            return AttemptReservation.RESERVED
        except IntegrityError:
            db.rollback()
            return AttemptReservation.CONFLICT
        except SQLAlchemyError:
            db.rollback()
            return AttemptReservation.UNAVAILABLE
        finally:
            db.close()

    def reserve(self, scope: RecoveryScope, number: int, *, limit: int) -> AttemptReservation:
        """Atomically reserve exactly this next attempt under the claimed scope."""
        wf_id, rev_id, exec_id = _scope_fields(scope)
        try:
            number = int(number)
            limit = int(limit)
        except (TypeError, ValueError):
            return AttemptReservation.UNAVAILABLE
        if number < 1 or limit < 1 or number > limit:
            return AttemptReservation.LIMIT_REACHED

        db = self._session_factory()
        try:
            if not self._scope_exists(db, wf_id, rev_id, exec_id):
                return AttemptReservation.UNAVAILABLE
            rows = self._scope_rows(db, wf_id, rev_id, exec_id)
            if not rows:
                # No durable claim exists yet: a reservation without begin() is denied.
                return AttemptReservation.CONFLICT
            if any(r.status in TERMINAL_RECOVERY_STATUSES for r in rows):
                return AttemptReservation.CONFLICT
            reserved_numbers = {r.attempt_number for r in rows if r.attempt_number >= 1}
            if number in reserved_numbers:
                return AttemptReservation.CONFLICT
            if len(reserved_numbers) >= limit:
                return AttemptReservation.LIMIT_REACHED
            # Attempts are numbered consecutively from one; only the exact next
            # attempt number can be claimed, which makes concurrent duplicate
            # reservations impossible under the scope+attempt unique constraint.
            expected_next = len(reserved_numbers) + 1
            if number != expected_next:
                return (
                    AttemptReservation.LIMIT_REACHED
                    if number > limit
                    else AttemptReservation.CONFLICT
                )
            db.add(
                WorkflowRecoveryModel(
                    workflow_id=wf_id,
                    revision_id=rev_id,
                    execution_id=exec_id,
                    attempt_number=number,
                    status="reserved",
                    attempt_status=AttemptStatus.STARTED.value,
                    idempotency_key=_idempotency_key(wf_id, rev_id, exec_id, number),
                )
            )
            db.commit()
            return AttemptReservation.RESERVED
        except IntegrityError:
            db.rollback()
            return AttemptReservation.CONFLICT
        except SQLAlchemyError:
            db.rollback()
            return AttemptReservation.UNAVAILABLE
        finally:
            db.close()

    def finish(self, scope: RecoveryScope, result: RecoveryResult) -> None:
        """Record the terminal outcome without allowing the same scope to restart."""
        wf_id, rev_id, exec_id = _scope_fields(scope)
        db = self._session_factory()
        try:
            svc = WorkflowService(db)
            rows = self._scope_rows(db, wf_id, rev_id, exec_id)
            target = rows[-1] if rows else None
            if target is None:
                raise RuntimeError(
                    "No durable recovery reservation exists for the requested scope."
                )

            attempts = tuple(getattr(result, "attempts", ()) or ())
            last_attempt = attempts[-1] if attempts else None
            candidate_ref = getattr(last_attempt, "candidate", None) if last_attempt else None
            verification = getattr(last_attempt, "verification", None) if last_attempt else None
            attempt_status = _attempt_status(getattr(last_attempt, "status", None)) if last_attempt else AttemptStatus.STARTED
            result_status = (_enum_str(getattr(result, "status", None)) or "").strip().lower() or "repair_failed"
            ver_status = (_enum_str(_verification_status_of(verification)) or "not_run").strip().lower()
            candidate_rev_id = str(getattr(candidate_ref, "revision_id")) if candidate_ref is not None else None

            target.attempt_status = attempt_status.value
            if candidate_rev_id:
                target.candidate_revision_id = candidate_rev_id
                cand_rev = svc.get_revision(wf_id, candidate_rev_id)
                if cand_rev is not None:
                    try:
                        target.candidate_graph_digest = svc.verify_revision_graph_digest(
                            cand_rev, require_registered=True
                        )
                    except DigestMismatchError:
                        target.candidate_graph_digest = None

            proof_payload = _verification_payload(verification)
            proof = _restore_verification(proof_payload) if proof_payload else None
            passing_evidence = (
                ver_status == VerificationStatus.PASSED.value
                and attempt_status is AttemptStatus.VERIFIED
                and candidate_rev_id is not None
                and proof is not None
                and proof.candidate_revision_id == candidate_rev_id
                and proof.execution is not None
                and str(proof.execution.run_id)
            )
            if passing_evidence:
                # Authoritative, validated persistence of the passing result.
                svc.record_recovery_verification(
                    target.id,
                    workflow_id=wf_id,
                    original_revision_id=rev_id,
                    candidate_revision_id=candidate_rev_id,
                    candidate_execution_id=str(proof.execution.run_id),
                    verification_status=VerificationStatus.PASSED.value,
                    requirements_baseline_ref=None,
                    verification_payload=proof_payload,
                    trusted_service=True,
                )
                db.refresh(target)
            else:
                # Fail closed: an unavailable or failed verification never
                # becomes a persisted passing result.
                target.verification_status = (
                    VerificationStatus.FAILED.value
                    if ver_status == VerificationStatus.PASSED.value
                    else (
                        ver_status
                        if ver_status and ver_status != VerificationStatus.NOT_RUN.value
                        else (target.verification_status or VerificationStatus.NOT_RUN.value)
                    )
                )
                if proof_payload is not None:
                    target.verification_payload = proof_payload
                candidate_exec_id = _candidate_execution_id(verification)
                if candidate_exec_id:
                    target.candidate_execution_id = candidate_exec_id

            now = datetime.now(timezone.utc)
            target.status = result_status
            target.completed_at = target.completed_at or now
            if result_status == RecoveryStatus.PROMOTED.value:
                target.promoted_at = target.promoted_at or now
            elif result_status == RecoveryStatus.ROLLED_BACK.value:
                target.rolled_back_at = target.rolled_back_at or now
                restored = getattr(result, "restored_revision", None)
                restored_id = getattr(restored, "revision_id", None) if restored is not None else None
                if restored_id:
                    target.restored_revision_id = str(restored_id)
            db.commit()
        except SQLAlchemyError:
            db.rollback()
            raise
        finally:
            db.close()


def _verification_status_of(verification: Any) -> Any:
    """Return the effective Member 6 verification status for an evidence object."""
    if verification is None:
        return None
    status = getattr(verification, "status", None)
    if status is None and isinstance(verification, Mapping):
        status = verification.get("status")
    return status


def _candidate_execution_id(verification: Any) -> Optional[str]:
    if verification is None:
        return None
    execution = getattr(verification, "execution", None)
    if execution is None and isinstance(verification, Mapping):
        execution = verification.get("execution")
    if execution is None:
        return None
    run_id = getattr(execution, "run_id", None)
    if run_id is None and isinstance(execution, Mapping):
        run_id = execution.get("run_id")
    return str(run_id) if run_id else None


class M1RecoveryRecorder:
    """Production SQLAlchemy implementation of Member 6's ``RecoveryRecorder``."""

    def __init__(self, session_factory: SessionFactory) -> None:
        self._session_factory = session_factory

    def record_attempt(
        self, original: RevisionReference, execution_run_id: str, attempt: RecoveryAttempt
    ) -> None:
        wf_id = str(getattr(original, "workflow_id"))
        rev_id = str(getattr(original, "revision_id"))
        exec_id = str(execution_run_id)
        number = int(getattr(attempt, "number"))
        db = self._session_factory()
        try:
            row = (
                db.query(WorkflowRecoveryModel)
                .filter(
                    WorkflowRecoveryModel.workflow_id == wf_id,
                    WorkflowRecoveryModel.revision_id == rev_id,
                    WorkflowRecoveryModel.execution_id == exec_id,
                    WorkflowRecoveryModel.attempt_number == number,
                )
                .one_or_none()
            )
            if row is None:
                row = WorkflowRecoveryModel(
                    workflow_id=wf_id,
                    revision_id=rev_id,
                    execution_id=exec_id,
                    attempt_number=number,
                    status="reserved",
                    idempotency_key=_idempotency_key(wf_id, rev_id, exec_id, number),
                )
                db.add(row)

            attempt_status = _attempt_status(getattr(attempt, "status", None))
            candidate = getattr(attempt, "candidate", None)
            candidate_rev_id = str(getattr(candidate, "revision_id")) if candidate is not None else None
            verification = getattr(attempt, "verification", None)
            proof_payload = _verification_payload(verification)
            proof = _restore_verification(proof_payload) if proof_payload else None

            row.attempt_status = attempt_status.value
            proposal = getattr(attempt, "proposal", None)
            row.proposed_patch = _proposal_payload(proposal) or row.proposed_patch
            if candidate_rev_id:
                row.candidate_revision_id = candidate_rev_id

            if proof is not None:
                if candidate_rev_id and proof.candidate_revision_id != candidate_rev_id:
                    # Inconsistent evidence must never be persisted as history.
                    raise ValueError(
                        "Verification evidence does not match the recorded candidate revision."
                    )
                row.verification_payload = proof_payload
                row.verification_status = _enum_str(proof.status) or VerificationStatus.NOT_RUN.value
                execution_id = _candidate_execution_id(verification)
                if execution_id:
                    row.candidate_execution_id = execution_id
                if proof.status == VerificationStatus.PASSED and attempt_status is AttemptStatus.VERIFIED:
                    # Passing results are only persisted through the validated
                    # trusted-service path in WorkflowService.
                    execution_id = _candidate_execution_id(verification)
                    if execution_id:
                        svc = WorkflowService(db)
                        svc.record_recovery_verification(
                            row.id,
                            workflow_id=wf_id,
                            original_revision_id=rev_id,
                            candidate_revision_id=str(proof.candidate_revision_id),
                            candidate_execution_id=str(execution_id),
                            verification_status=VerificationStatus.PASSED.value,
                            requirements_baseline_ref=None,
                            verification_payload=proof_payload,
                            trusted_service=True,
                        )
                        db.refresh(row)
                    else:
                        # No trusted candidate execution receipt: fail closed.
                        row.verification_status = VerificationStatus.FAILED.value
                elif proof.status == VerificationStatus.PASSED:
                    # A passing payload without a verified attempt stays fail-closed.
                    row.verification_status = VerificationStatus.FAILED.value
            elif verification is not None:
                row.verification_status = VerificationStatus.NOT_RUN.value

            db.commit()
        except SQLAlchemyError:
            db.rollback()
            raise
        finally:
            db.close()

    def record_outcome(self, result: RecoveryResult) -> None:
        original = getattr(result, "original_revision")
        wf_id = str(getattr(original, "workflow_id"))
        rev_id = str(getattr(original, "revision_id"))
        exec_id = str(getattr(result, "execution_run_id"))
        status_value = (_enum_str(getattr(result, "status", None)) or "").strip().lower()
        restored = getattr(result, "restored_revision", None)
        restored_id = getattr(restored, "revision_id", None) if restored is not None else None
        db = self._session_factory()
        try:
            row = (
                db.query(WorkflowRecoveryModel)
                .filter(
                    WorkflowRecoveryModel.workflow_id == wf_id,
                    WorkflowRecoveryModel.revision_id == rev_id,
                    WorkflowRecoveryModel.execution_id == exec_id,
                )
                .order_by(WorkflowRecoveryModel.attempt_number.desc())
                .first()
            )
            if row is not None and status_value:
                # Never downgrade an authoritatively verified or promoted row.
                if not (
                    row.verification_status == VerificationStatus.PASSED.value
                    and status_value not in (
                        RecoveryStatus.PROMOTED.value,
                        RecoveryStatus.VERIFIED_PENDING_PROMOTION.value,
                    )
                ):
                    row.status = status_value
                now = datetime.now(timezone.utc)
                row.completed_at = row.completed_at or now
                if status_value == RecoveryStatus.PROMOTED.value:
                    row.promoted_at = row.promoted_at or now
                elif status_value == RecoveryStatus.ROLLED_BACK.value:
                    row.rolled_back_at = row.rolled_back_at or now
                    if restored_id:
                        row.restored_revision_id = str(restored_id)
                db.commit()
        except SQLAlchemyError:
            db.rollback()
            raise
        finally:
            db.close()


class M1HistorySource:
    """Authorized readback of durable recovery history.

    Implements Member 6's ``HistorySource.read(request, scope, offset, limit)``
    protocol and returns ``HistoryPage`` records that satisfy Member 6's strict
    ``project`` validation, so restart-safe readback is evidence-backed.
    """

    def __init__(
        self,
        session_factory: SessionFactory,
        *,
        principal_resolver: Optional[Callable[[Any], VerifiedPrincipal]] = None,
    ) -> None:
        self._session_factory = session_factory
        self._principal_resolver = principal_resolver

    def _resolve_principal(self, request: Any) -> VerifiedPrincipal:
        if self._principal_resolver is not None:
            principal = self._principal_resolver(request)
            if isinstance(principal, VerifiedPrincipal):
                return principal
            raise PermissionError("Recovery history access could not be authorized.")
        state = getattr(request, "state", None)
        for attribute in ("verified_principal", "principal"):
            candidate = getattr(state, attribute, None)
            if isinstance(candidate, VerifiedPrincipal):
                return candidate
        if isinstance(request, VerifiedPrincipal):
            return request
        raise PermissionError("Recovery history access could not be authorized.")

    def read(self, request: Any, scope: RecoveryScope, offset: int, limit: int) -> Optional[HistoryPage]:
        wf_id, rev_id, exec_id = _scope_fields(scope)
        principal = self._resolve_principal(request)
        db = self._session_factory()
        try:
            svc = WorkflowService(db)
            try:
                svc.authorize_workflow(wf_id, principal, include_inactive=True)
            except HTTPException as exc:
                if exc.status_code == 404:
                    return None
                if exc.status_code == 403:
                    raise PermissionError("Workflow recovery access denied.") from exc
                raise
            revision = svc.get_revision(wf_id, rev_id)
            if revision is None:
                raise RevisionConflict("The requested revision is no longer resolvable.")
            execution = svc.get_execution(exec_id)
            if execution is None or execution.workflow_id != wf_id:
                return None
            if execution.revision_id is not None and execution.revision_id != rev_id:
                raise RevisionConflict("The failed execution no longer matches the requested revision.")

            rows = list(
                db.query(WorkflowRecoveryModel)
                .filter(
                    WorkflowRecoveryModel.workflow_id == wf_id,
                    WorkflowRecoveryModel.revision_id == rev_id,
                    WorkflowRecoveryModel.execution_id == exec_id,
                    WorkflowRecoveryModel.attempt_number >= 1,
                )
                .order_by(WorkflowRecoveryModel.attempt_number.asc())
                .all()
            )
            if not rows:
                return HistoryPage(scope=scope, records=())
            if offset and offset > 0:
                return HistoryPage(scope=scope, records=())

            final_row = rows[-1]
            outcome_status = _recovery_status(final_row.status)
            attempts = []
            for row in rows:
                attempt_status = _attempt_status(row.attempt_status or row.status)
                proof = _restore_verification(row.verification_payload)
                candidate_rev_id = row.candidate_revision_id
                candidate_ref = (
                    RevisionReference(workflow_id=wf_id, revision_id=str(candidate_rev_id))
                    if candidate_rev_id
                    else None
                )
                if proof is not None:
                    if candidate_ref is None or proof.candidate_revision_id != candidate_ref.revision_id:
                        raise ValueError("Persisted verification evidence does not match its candidate revision.")
                    proof_status = _enum_str(proof.status) or VerificationStatus.NOT_RUN.value
                    if attempt_status in (AttemptStatus.STARTED, AttemptStatus.INTERRUPTED):
                        # Persisted evidence is authoritative for the attempt outcome.
                        attempt_status = {
                            VerificationStatus.PASSED.value: AttemptStatus.VERIFIED,
                            VerificationStatus.FAILED.value: AttemptStatus.VERIFICATION_FAILED,
                        }.get(proof_status, AttemptStatus.VERIFICATION_UNAVAILABLE)
                    expected = {
                        AttemptStatus.VERIFIED: VerificationStatus.PASSED.value,
                        AttemptStatus.VERIFICATION_FAILED: VerificationStatus.FAILED.value,
                    }.get(attempt_status)
                    if expected is not None and proof_status != expected:
                        raise ValueError("Persisted attempt verification is inconsistent.")
                    if attempt_status is AttemptStatus.VERIFIED and proof_status != VerificationStatus.PASSED.value:
                        raise ValueError("A verified attempt must carry passing persisted evidence.")
                else:
                    if attempt_status in (AttemptStatus.VERIFIED, AttemptStatus.VERIFICATION_FAILED):
                        # The durable row-level binding is authoritative evidence; rebuild a
                        # proof from it when the supplementary payload is unavailable.
                        row_status = (row.verification_status or "").strip().lower()
                        if (
                            attempt_status is AttemptStatus.VERIFIED
                            and row_status == VerificationStatus.PASSED.value
                            and row.candidate_revision_id
                            and row.candidate_graph_digest
                            and row.candidate_execution_id
                        ):
                            proof = VerificationResult(
                                candidate_revision_id=str(row.candidate_revision_id),
                                structural_validation=VerificationStatus.PASSED,
                                required_failed_test_ids=(),
                                required_regression_test_ids=(),
                                execution=CandidateExecution(
                                    run_id=str(row.candidate_execution_id),
                                    status=VerificationStatus.PASSED,
                                ),
                            )
                        elif (
                            attempt_status is AttemptStatus.VERIFICATION_FAILED
                            and row_status == VerificationStatus.FAILED.value
                            and row.candidate_revision_id
                        ):
                            proof = VerificationResult(
                                candidate_revision_id=str(row.candidate_revision_id),
                                structural_validation=VerificationStatus.FAILED,
                                required_failed_test_ids=(),
                                required_regression_test_ids=(),
                            )
                        else:
                            raise ValueError(
                                "A verified recovery attempt lacks complete durable evidence."
                            )
                attempts.append(
                    RecoveryAttempt(
                        number=int(row.attempt_number),
                        proposal=_restore_proposal(row.proposed_patch) or ProposalReference(
                            node_id="unknown",
                            field_name="unknown",
                            operation=RepairOperation.SET_CONFIGURATION_FIELD,
                            source_revision_id=rev_id,
                        ),
                        status=attempt_status,
                        candidate=candidate_ref,
                        verification=proof,
                        explanation=attempt_status.value.replace("_", " "),
                    )
                )

            promotion: Optional[RevisionUpdate] = None
            if outcome_status is RecoveryStatus.PROMOTED:
                promotion = RevisionUpdate.CONFIRMED
            elif outcome_status is RecoveryStatus.PROMOTION_FAILED:
                promotion = RevisionUpdate.FAILED

            rollback = (
                RollbackStatus.RESTORED
                if outcome_status is RecoveryStatus.ROLLED_BACK
                else RollbackStatus.NOT_REQUIRED
            )
            restored_ref = (
                RevisionReference(workflow_id=wf_id, revision_id=str(final_row.restored_revision_id))
                if rollback is RollbackStatus.RESTORED and final_row.restored_revision_id
                else None
            )

            result = RecoveryResult(
                original_revision=RevisionReference(workflow_id=wf_id, revision_id=rev_id),
                execution_run_id=exec_id,
                status=outcome_status,
                explanation=outcome_status.value.replace("_", " "),
                diagnosis=None,
                attempts=tuple(attempts),
                promotion=promotion,
                rollback=rollback,
                restored_revision=restored_ref,
                recorded=True,
            )
            duration_ms = None
            if final_row.completed_at is not None and final_row.reserved_at is not None:
                delta = final_row.completed_at - final_row.reserved_at
                duration_ms = max(0, int(delta.total_seconds() * 1000))
            timestamp = final_row.reserved_at
            if timestamp is not None and timestamp.tzinfo is None:
                timestamp = timestamp.replace(tzinfo=timezone.utc)
            record = StoredRecovery(
                recovery_id=str(final_row.id),
                result=result,
                timestamp=timestamp,
                duration_ms=duration_ms,
            )
            return HistoryPage(scope=scope, records=(record,))
        finally:
            db.close()


class M1SnapshotSource:
    """Production SQLAlchemy implementation of Member 6's ``SnapshotSource``.

    ``save_snapshot(workflow_id, revision_id)`` returns an immutable
    ``WorkflowSnapshot`` for the exact registered revision. Snapshots are the
    already-durable immutable ``workflow_revisions`` rows, so no duplicate
    persistence model is introduced and readback survives restarts.
    """

    def __init__(
        self,
        session_factory: SessionFactory,
        *,
        principal: Optional[VerifiedPrincipal] = None,
    ) -> None:
        self._session_factory = session_factory
        self._principal = principal

    def save_snapshot(self, workflow_id: str, revision_id: str) -> Optional[WorkflowSnapshot]:
        wf_id = str(workflow_id)
        rev_id = str(revision_id)
        db = self._session_factory()
        try:
            svc = WorkflowService(db)
            if self._principal is not None:
                try:
                    svc.authorize_workflow(wf_id, self._principal, include_inactive=True)
                except HTTPException as exc:
                    if exc.status_code == 404:
                        return None
                    if exc.status_code == 403:
                        raise PermissionError(
                            "Workflow snapshot access denied."
                        ) from exc
                    raise
            elif not svc.get_workflow(wf_id, include_inactive=True):
                return None

            rev = svc.get_revision(wf_id, rev_id)
            if rev is None:
                # Distinguish a cross-workflow revision (mismatch) from an unknown one.
                stray = (
                    db.query(WorkflowRevisionModel)
                    .filter(WorkflowRevisionModel.id == rev_id)
                    .first()
                )
                if stray is not None:
                    raise RevisionConflict(
                        "Revision does not belong to the requested workflow."
                    )
                return None

            # Immutable identity and digest validation before handing out the copy.
            try:
                svc.verify_revision_graph_digest(rev)
            except DigestMismatchError as exc:
                raise RevisionConflict(str(exc)) from exc

            snapshot_dict = rev.snapshot
            if not isinstance(snapshot_dict, dict) or not snapshot_dict:
                raise RevisionConflict("The stored revision snapshot is not a usable JSON object.")
            metadata = snapshot_dict.get("metadata")
            stored_workflow_id = (
                metadata.get("id") if isinstance(metadata, dict) else None
            ) or snapshot_dict.get("id")
            if stored_workflow_id is not None and str(stored_workflow_id) != wf_id:
                raise RevisionConflict("Snapshot identity does not match the requested workflow.")

            try:
                graph_json = json.dumps(
                    snapshot_dict,
                    sort_keys=True,
                    separators=(",", ":"),
                    allow_nan=False,
                )
            except (TypeError, ValueError) as exc:
                raise RevisionConflict(
                    "The stored revision snapshot is not valid canonical JSON."
                ) from exc

            return WorkflowSnapshot(
                workflow_id=wf_id,
                revision_id=str(rev.id),
                graph_json=graph_json,
            )
        finally:
            db.close()


class M1RevisionLifecycle:
    """Production SQLAlchemy implementation of Member 6's ``RevisionLifecycle``."""

    def __init__(
        self,
        session_factory: SessionFactory,
        *,
        modifier_id: str = "recovery-service",
    ) -> None:
        self._session_factory = session_factory
        self._modifier_id = modifier_id

    def promote_candidate(
        self, candidate: WorkflowSnapshot, *, expected_revision_id: str
    ) -> RevisionUpdate:
        """Promote a verified candidate atomically under the expected active revision."""
        wf_id = str(getattr(candidate, "workflow_id"))
        rev_id = str(getattr(candidate, "revision_id"))
        db = self._session_factory()
        try:
            WorkflowService(db).promote_revision(
                wf_id,
                rev_id,
                expected_active_revision_id=expected_revision_id,
                require_recovery_verification=True,
            )
            return RevisionUpdate.CONFIRMED
        except RevisionConflictError:
            return RevisionUpdate.CONFLICT
        except (RevisionEligibilityError, HTTPException):
            return RevisionUpdate.FAILED
        except SQLAlchemyError:
            return RevisionUpdate.FAILED
        finally:
            db.close()

    def find_last_working_snapshot(self, workflow_id: str) -> Optional[WorkflowSnapshot]:
        """Return the most recent verified revision as an immutable snapshot."""
        db = self._session_factory()
        try:
            rev = WorkflowService(db).get_last_working_revision(workflow_id)
            if rev is None:
                return None
            graph_json = json.dumps(rev.snapshot, allow_nan=False)
            db.expunge(rev)
            return WorkflowSnapshot(
                workflow_id=str(workflow_id),
                revision_id=str(rev.id),
                graph_json=graph_json,
            )
        except (TypeError, ValueError, SQLAlchemyError):
            return None
        finally:
            db.close()

    def restore_snapshot(
        self, snapshot: WorkflowSnapshot, *, expected_revision_id: str
    ) -> RevisionUpdate:
        wf_id = str(getattr(snapshot, "workflow_id"))
        rev_id = str(getattr(snapshot, "revision_id", None) or getattr(snapshot, "id"))
        db = self._session_factory()
        try:
            WorkflowService(db).restore_revision(
                wf_id,
                rev_id,
                modifier_id=self._modifier_id,
                expected_active_revision_id=expected_revision_id,
            )
            return RevisionUpdate.CONFIRMED
        except RevisionConflictError:
            return RevisionUpdate.CONFLICT
        except (RevisionEligibilityError, HTTPException):
            return RevisionUpdate.FAILED
        except SQLAlchemyError:
            return RevisionUpdate.FAILED
        finally:
            db.close()


# Protocol conformance declarations (fail fast at import time if M6 contracts drift).
_PROTOCOL_MEMBERS = {
    DurableAttempts: ("begin", "reserve", "finish"),
    RecoveryRecorder: ("record_attempt", "record_outcome"),
    RevisionLifecycle: ("promote_candidate", "find_last_working_snapshot", "restore_snapshot"),
    SnapshotSource: ("save_snapshot",),
}
for adapter, protocol in (
    (M1DurableAttempts, DurableAttempts),
    (M1RecoveryRecorder, RecoveryRecorder),
    (M1RevisionLifecycle, RevisionLifecycle),
    (M1SnapshotSource, SnapshotSource),
):
    for name in _PROTOCOL_MEMBERS[protocol]:
        if not callable(getattr(adapter, name, None)):
            raise TypeError(f"{adapter.__name__} does not implement {protocol.__name__}.{name}")

__all__ = [
    "M1AttemptReservation",
    "M1DurableAttempts",
    "M1HistoryPage",
    "M1HistorySource",
    "M1RecoveryRecorder",
    "M1RevisionLifecycle",
    "M1RevisionUpdate",
    "M1SnapshotSource",
    "M1StoredRecovery",
]

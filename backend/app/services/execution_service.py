import json
from typing import Optional, List, Dict, Any, Set
from datetime import datetime, timezone
from sqlalchemy.orm import Session
from app.models.workflow import WorkflowExecutionModel
from app.schemas.execution import ExecutionReportResponse, ExecutionStatus


def compute_workflow_revision_id(workflow: Dict[str, Any]) -> Optional[str]:
    """Returns the explicit server-issued revision ID if present; otherwise None.

    M4-03: Do not replace a missing revision ID with a graph hash.
    A graph hash is not an authoritative revision ID — it is not issued by Member 1
    and cannot be used to satisfy revision-identity requirements.
    Callers must treat None as 'revision not yet assigned by M1 revision service'.
    """
    explicit_rev = workflow.get("revision_id") or workflow.get("workflow_revision_id")
    if explicit_rev:
        return str(explicit_rev)
    # M4-03: No mutable-fallback hash — return None when no authoritative revision is present.
    return None


LEGAL_TRANSITIONS: Dict[str, Set[str]] = {
    ExecutionStatus.PENDING.value: {
        ExecutionStatus.RUNNING.value,
        ExecutionStatus.CANCELLED.value,
        ExecutionStatus.FAILED.value,
    },
    ExecutionStatus.RUNNING.value: {
        ExecutionStatus.SUCCESS.value,
        ExecutionStatus.FAILED.value,
        ExecutionStatus.WAITING_FOR_APPROVAL.value,
        ExecutionStatus.CANCELLED.value,
        # REJECTED is reachable from RUNNING because approval-claim moves
        # WAITING_FOR_APPROVAL -> RUNNING atomically before the rejection
        # decision is applied.
        ExecutionStatus.REJECTED.value,
    },
    ExecutionStatus.WAITING_FOR_APPROVAL.value: {
        ExecutionStatus.RUNNING.value,
        ExecutionStatus.REJECTED.value,
        ExecutionStatus.CANCELLED.value,
        ExecutionStatus.FAILED.value,
        ExecutionStatus.SUCCESS.value,
    },
    # Terminal states: immutable once set
    ExecutionStatus.SUCCESS.value: set(),
    ExecutionStatus.FAILED.value: set(),
    ExecutionStatus.REJECTED.value: set(),
    ExecutionStatus.CANCELLED.value: set(),
}


def is_legal_transition(current_status: str, new_status: str) -> bool:
    """Checks whether the requested execution state transition is permitted by lifecycle policy."""
    if current_status == new_status:
        return True
    allowed = LEGAL_TRANSITIONS.get(current_status, set())
    return new_status in allowed


class ExecutionService:
    """Service layer persisting and retrieving execution traces, logs, and checkpoints."""

    def __init__(self, db: Session):
        self.db = db

    def create_execution_record(
        self,
        execution_id: str,
        workflow_id: str,
        input_payload: Dict[str, Any],
        status: ExecutionStatus = ExecutionStatus.PENDING,
        workflow_revision_id: Optional[str] = None,
        workflow_snapshot: Optional[Dict[str, Any]] = None,
        owner_id: Optional[str] = None,
        is_candidate: bool = False,
    ) -> WorkflowExecutionModel:
        record = WorkflowExecutionModel(
            id=execution_id,
            workflow_id=workflow_id,
            workflow_revision_id=workflow_revision_id,
            owner_id=owner_id,
            is_candidate=is_candidate,
            status=status.value,
            input_payload=input_payload,
            logs=[],
            metrics={},
            workflow_snapshot=workflow_snapshot,
            repair_attempts=0,
            started_at=datetime.now(timezone.utc),
        )
        self.db.add(record)
        self.db.commit()
        self.db.refresh(record)
        return record

    def update_execution_record(
        self,
        execution_id: str,
        report: ExecutionReportResponse,
        context_dict: Optional[Dict[str, Any]] = None,
        workflow_snapshot: Optional[Dict[str, Any]] = None,
    ) -> Optional[WorkflowExecutionModel]:
        record = (
            self.db.query(WorkflowExecutionModel)
            .filter(WorkflowExecutionModel.id == execution_id)
            .first()
        )
        if not record:
            return None

        # M4-05: Enforce legal lifecycle transitions before persisting the new status.
        # Illegal transitions (e.g. SUCCESS -> RUNNING, or any transition out of a
        # terminal state) are rejected and the original terminal status is preserved.
        new_status = report.status.value
        current_status = record.status
        if current_status != new_status:
            if not is_legal_transition(current_status, new_status):
                # Terminal / illegal target: keep current status, persist logs & metrics only.
                record.logs = [log.model_dump() for log in report.node_logs]
                record.metrics = report.metrics.model_dump()
                if context_dict is not None:
                    record.execution_context = context_dict
                self.db.commit()
                self.db.refresh(record)
                return record
        record.status = new_status
        record.output_result = report.result
        record.error_message = report.error_message
        record.failed_node_id = report.failed_node_id
        record.logs = [log.model_dump() for log in report.node_logs]
        record.metrics = report.metrics.model_dump()
        if context_dict is not None:
            record.execution_context = context_dict
        if workflow_snapshot is not None:
            record.workflow_snapshot = workflow_snapshot

        if report.end_time:
            try:
                record.completed_at = datetime.fromisoformat(report.end_time)
            except Exception:
                record.completed_at = datetime.now(timezone.utc)

        self.db.commit()
        self.db.refresh(record)
        return record

    def claim_execution_start(
        self,
        execution_id: str,
        idempotency_key: Optional[str] = None,
    ) -> bool:
        """Atomically transitions PENDING -> RUNNING.

        M4-06: Prevents duplicate execution starts.
        Uses a database-level compare-and-set:
        only the first caller to transition PENDING -> RUNNING wins.
        Returns True when the claim succeeds, False when the execution
        was already claimed by another call (duplicate).
        """
        updated = (
            self.db.query(WorkflowExecutionModel)
            .filter(
                WorkflowExecutionModel.id == execution_id,
                WorkflowExecutionModel.status == ExecutionStatus.PENDING.value,
            )
            .update({WorkflowExecutionModel.status: ExecutionStatus.RUNNING.value})
        )
        self.db.commit()
        return updated == 1

    def claim_for_approval(self, execution_id: str) -> bool:
        """Atomically transitions WAITING_FOR_APPROVAL -> RUNNING to prevent duplicate/concurrent approvals."""
        updated = (
            self.db.query(WorkflowExecutionModel)
            .filter(
                WorkflowExecutionModel.id == execution_id,
                WorkflowExecutionModel.status == ExecutionStatus.WAITING_FOR_APPROVAL.value,
            )
            .update({WorkflowExecutionModel.status: ExecutionStatus.RUNNING.value})
        )
        self.db.commit()
        return updated == 1

    def cancel_execution(self, execution_id: str) -> Optional[WorkflowExecutionModel]:
        """Cancels a PENDING or WAITING_FOR_APPROVAL execution."""
        record = self.get_execution(execution_id)
        if not record:
            return None
        if record.status not in (
            ExecutionStatus.PENDING.value,
            ExecutionStatus.WAITING_FOR_APPROVAL.value,
        ):
            return record
        record.status = ExecutionStatus.CANCELLED.value
        record.error_message = "Execution cancelled by user."
        record.completed_at = datetime.now(timezone.utc)
        self.db.commit()
        self.db.refresh(record)
        return record

    def get_execution(self, execution_id: str) -> Optional[WorkflowExecutionModel]:
        return (
            self.db.query(WorkflowExecutionModel)
            .filter(WorkflowExecutionModel.id == execution_id)
            .first()
        )

    def list_executions(
        self,
        workflow_id: Optional[str] = None,
        owner_id: Optional[str] = None,
        include_candidates: bool = False,
        skip: int = 0,
        limit: int = 20,
    ) -> List[WorkflowExecutionModel]:
        query = self.db.query(WorkflowExecutionModel)
        if workflow_id:
            query = query.filter(WorkflowExecutionModel.workflow_id == workflow_id)
        if owner_id:
            query = query.filter(WorkflowExecutionModel.owner_id == owner_id)
        if not include_candidates:
            query = query.filter(WorkflowExecutionModel.is_candidate == False)
        return (
            query.order_by(WorkflowExecutionModel.started_at.desc())
            .offset(skip)
            .limit(limit)
            .all()
        )

    def list_failed_executions(
        self,
        workflow_id: Optional[str] = None,
        owner_id: Optional[str] = None,
        skip: int = 0,
        limit: int = 20,
    ) -> List[WorkflowExecutionModel]:
        """M4-27: Returns authoritative failed executions for M6 repair selection scope.

        Only returns persisted FAILED runs with an immutable snapshot (repair-ready).
        Excludes candidate runs. Scoped by owner_id when provided.
        """
        query = self.db.query(WorkflowExecutionModel).filter(
            WorkflowExecutionModel.status == ExecutionStatus.FAILED.value,
            WorkflowExecutionModel.is_candidate == False,
            # M4-27 fail-closed: only runs carrying an authoritative revision
            # can be offered to M6 (RecoveryScope requires a non-null revision).
            WorkflowExecutionModel.workflow_revision_id.isnot(None),
        )
        if workflow_id:
            query = query.filter(WorkflowExecutionModel.workflow_id == workflow_id)
        if owner_id:
            query = query.filter(WorkflowExecutionModel.owner_id == owner_id)
        return (
            query.order_by(WorkflowExecutionModel.started_at.desc())
            .offset(skip)
            .limit(limit)
            .all()
        )

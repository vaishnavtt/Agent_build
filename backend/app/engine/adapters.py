"""Integration adapters for Member 5 (Reliability Lab) and Member 6 (Self-Repair)."""

import copy
from typing import Any, Dict, List, Optional
from sqlalchemy.orm import Session

from app.engine.runner import execution_engine
from app.engine.security import redact_sensitive_data, redact_text
from app.engine.types import ExecutionErrorCode, ExecutionEngineError
from app.schemas.execution import ExecutionReportResponse, ExecutionStatus
from app.services.execution_service import ExecutionService, compute_workflow_revision_id
from app.services.workflow_service import WorkflowService


def _map_status_to_m5(status: ExecutionStatus, error_message: Optional[str] = None) -> str:
    if status == ExecutionStatus.SUCCESS:
        return "COMPLETED"
    if status == ExecutionStatus.REJECTED:
        return "SAFE_REJECTION"
    if error_message and "timed out" in error_message.lower():
        return "TIMEOUT"
    return "FAILED"


class Member4WorkflowExecutor:
    """Adapter implementing Member 5's IWorkflowExecutor contract.

    M4-21: returns the exact five-field ExecutionResult structure defined in
    ``origin/member-5:backend/app/services/reliability/execution_adapter.py``:
    ``status``, ``output_data``, ``execution_trace``, ``error``, ``duration_ms``.
    No extra keys are emitted so that M5's Pydantic model can coerce the dict
    without unexpected-field errors.

    ``workflow_override`` is an internal testing convenience that must NOT be
    exposed in the M5 contract signature; M5 calls ``execute(workflow_id, payload)``.
    """

    def __init__(self, db_session_factory: Optional[Any] = None):
        self._db_session_factory = db_session_factory

    async def execute(
        self,
        workflow_id: str,
        input_payload: Dict[str, Any],
        workflow_override: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Execute a workflow and return the M5 ExecutionResult-compatible dict."""
        workflow_dict = copy.deepcopy(workflow_override) if workflow_override else None

        if workflow_dict is None and self._db_session_factory is not None:
            db: Session = self._db_session_factory()
            try:
                wf = WorkflowService(db).get_workflow(workflow_id)
                if wf:
                    workflow_dict = {
                        "id": wf.id,
                        "name": wf.name,
                        "version": wf.version,
                        "nodes": copy.deepcopy(wf.nodes),
                        "edges": copy.deepcopy(wf.edges),
                        "configuration": copy.deepcopy(wf.configuration),
                    }
            finally:
                db.close()

        if workflow_dict is None:
            return {
                "status": "FAILED",
                "output_data": None,
                "execution_trace": [],
                "error": f"Workflow '{workflow_id}' not found.",
                "duration_ms": 0.0,
            }

        try:
            report = await execution_engine.execute(
                workflow=workflow_dict,
                inputs=input_payload,
                candidate_mode=True,
            )
            # M4-21: return exactly the five M5 contract fields — no extras.
            return {
                "status": _map_status_to_m5(report.status, report.error_message),
                "output_data": redact_sensitive_data(report.result),
                "execution_trace": [log.model_dump() for log in report.node_logs],
                "error": redact_text(report.error_message) if report.error_message else None,
                "duration_ms": report.total_duration_ms,
            }
        except Exception as exc:
            return {
                "status": "FAILED",
                "output_data": None,
                "execution_trace": [],
                "error": redact_text(str(exc)),
                "duration_ms": 0.0,
            }


class Member4RepairIntegrationAdapter:
    """Adapter providing Member 6 with trusted failure evidence and isolated candidate execution."""

    @staticmethod
    def get_failure_evidence(
        db: Session,
        workflow_id: str,
        workflow_revision_id: str,
        execution_run_id: str,
    ) -> Optional[Dict[str, Any]]:
        """Return trusted two-part evidence for a failed execution run.

        M4-19: the return value contains two sub-dicts that map to M6's
        published contracts (``extra="forbid"`` throughout):

        ``failure_information`` — fields of ``FailureInformation``:
            workflow_id, workflow_revision_id (required non-null by M6
            RecoveryScope), execution_run_id, failed_node_id, error_code,
            error_message, safe_diagnostic_evidence, failed_test_ids.

        ``diagnosis_context`` — fields of ``DiagnosisContext``:
            workflow_id, workflow_revision_id, execution_run_id,
            nodes (node_id, node_type, configuration),
            configuration_evidence, affected_connection_id.

        Fail-closed rules:
        - Only FAILED runs qualify.
        - Workflow scope must match.
        - ``workflow_revision_id`` must be non-null (M6 RecoveryScope requires
          it; ad-hoc runs with NULL revision are excluded from repair —
          confirmed pending M6 response to Phase 1A Q5).
        - An immutable snapshot must exist (M4-04, no mutable fallback).
        """
        record = ExecutionService(db).get_execution(execution_run_id)
        if not record:
            return None
        if record.status != ExecutionStatus.FAILED.value:
            return None
        if record.workflow_id != workflow_id:
            return None
        if workflow_revision_id and record.workflow_revision_id != workflow_revision_id:
            return None
        # Fail closed: M6 RecoveryScope requires non-null revision.
        if not record.workflow_revision_id:
            return None
        snapshot = record.workflow_snapshot or {}
        if not snapshot:
            # M4-04: no mutable fallback.
            return None

        failed_log = next(
            (l for l in (record.logs or []) if l.get("status") == ExecutionStatus.FAILED.value),
            {},
        )
        err_code = (
            failed_log.get("error_code")
            or (record.metrics.get("error_code") if isinstance(record.metrics, dict) else None)
            or ExecutionErrorCode.UNKNOWN_ERROR.value
        )

        # Safe, bounded diagnostic observations (redacted).
        safe_evidence = [
            redact_text(str(l.get("message", "")))
            for l in (record.logs or [])[:20]
            if l.get("message")
        ]

        # DiagnosticNode projections (node_id, node_type, configuration).
        context_nodes = [
            {
                "node_id": n.get("id"),
                "node_type": n.get("type"),
                "configuration": redact_sensitive_data(dict(n.get("config") or {})),
            }
            for n in (snapshot.get("nodes") or [])
        ]

        configuration_evidence = None
        if record.failed_node_id:
            configuration_evidence = {
                "node_id": record.failed_node_id,
                "field_name": failed_log.get("config_field"),
                "has_trusted_replacement": False,
            }

        failure_information = {
            "workflow_id": record.workflow_id,
            "workflow_revision_id": record.workflow_revision_id,
            "execution_run_id": record.id,
            "failed_node_id": record.failed_node_id,
            "error_code": err_code,
            "error_message": redact_text(record.error_message or ""),
            "safe_diagnostic_evidence": safe_evidence,
            "failed_test_ids": [],  # M2/M5 criterion binding not yet integrated (C-04 blocked)
        }
        diagnosis_context = {
            "workflow_id": record.workflow_id,
            "workflow_revision_id": record.workflow_revision_id,
            "execution_run_id": record.id,
            "nodes": context_nodes,
            "configuration_evidence": configuration_evidence,
            "affected_connection_id": failed_log.get("edge_id"),
        }
        return {
            "failure_information": failure_information,
            "diagnosis_context": diagnosis_context,
        }

    @staticmethod
    async def execute_isolated_candidate(
        candidate_workflow: Dict[str, Any],
        inputs: Dict[str, Any],
        original_duration_ms: Optional[float] = None,
        candidate_revision_id: Optional[str] = None,
    ) -> ExecutionReportResponse:
        """Execute a candidate workflow in isolated mode.

        M4-20: an authoritative candidate revision ID is REQUIRED. When none
        is available the execution is refused — an ID is NEVER synthesised.
        The ``cand-rev-<uuid>`` fallback that existed here was a prohibited
        shortcut and has been removed.
        """
        isolated = copy.deepcopy(candidate_workflow)
        rev_id = (
            candidate_revision_id
            or isolated.get("workflow_revision_id")
            or isolated.get("revision_id")
        )
        if not rev_id:
            raise ExecutionEngineError(
                "Isolated candidate execution requires an authoritative candidate "
                "revision ID; none was supplied and none may be synthesized (M4-20)."
            )
        isolated["workflow_revision_id"] = str(rev_id)
        isolated["revision_id"] = str(rev_id)

        report = await execution_engine.execute(
            workflow=isolated,
            inputs=copy.deepcopy(inputs),
            reexecution=True,
            original_duration_ms=original_duration_ms,
            candidate_mode=True,
        )
        report.workflow_revision_id = str(rev_id)
        return report

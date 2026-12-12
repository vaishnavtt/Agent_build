"""Integration adapters for Member 5 (Reliability Lab) and Member 6 (Self-Repair)."""

import copy
import math
import re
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


_SAFE_DIAGNOSTIC_CONFIG_KEYS = frozenset({
    "inputType",
    "model",
    "responseFormat",
    "outputFormat",
    "operator",
    "toolName",
    "method",
    "defaultAction",
    "required",
    "includeExecutionMetrics",
    "extractTables",
    "temperature",
    "maxOutputTokens",
    "timeoutSeconds",
    "maxPages",
    "chunkSize",
    "chunkOverlap",
    "timeoutMinutes",
})

_SAFE_DIAGNOSTIC_NODE_TYPES = frozenset({
    "Input",
    "LLM",
    "Document Reader",
    "Tool",
    "Condition",
    "Human Approval",
    "Output",
})
_SAFE_DIAGNOSTIC_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_SAFE_DIAGNOSTIC_STATUSES = frozenset(status.value for status in ExecutionStatus)
_SAFE_DIAGNOSTIC_ERROR_CODES = frozenset(code.value for code in ExecutionErrorCode)
_SAFE_DIAGNOSTIC_CONFIG_ENUMS = {
    "inputType": frozenset({"text", "json", "file_url", "number", "numeric", "float", "int"}),
    "model": frozenset({"gemini-1.5-pro", "gemini-1.5-flash", "gemini-2.0-flash-exp"}),
    "responseFormat": frozenset({"text", "json_object"}),
    "outputFormat": frozenset({"markdown", "json", "raw_text", "file_download", "text"}),
    "operator": frozenset({
        "is_empty", "is_not_empty", "is_true", "true", "is_false", "false",
        "==", "equals", "eq", "is", "!=", "not_equals", "neq", "is_not",
        ">", "greater_than", "gt", "<", "less_than", "lt",
        ">=", "greater_than_or_equal", "gte", "<=", "less_than_or_equal", "lte",
        "contains", "in", "not_contains", "not_in", "starts_with", "ends_with",
        "regex", "regex_match",
    }),
    "toolName": frozenset({"web_search", "python_interpreter", "http_request", "custom"}),
    "method": frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}),
    "defaultAction": frozenset({"reject", "escalate", "proceed"}),
}
_SAFE_DIAGNOSTIC_CONFIG_BOOLEAN_KEYS = frozenset({
    "required",
    "includeExecutionMetrics",
    "extractTables",
})
_SAFE_DIAGNOSTIC_CONFIG_INTEGER_BOUNDS = {
    "maxOutputTokens": (1, 8192),
    "timeoutSeconds": (1, 3600),
    "maxPages": (1, 1000),
    "chunkSize": (1, 100000),
    "chunkOverlap": (0, 10000),
    "timeoutMinutes": (1, 1440),
}
_SAFE_DIAGNOSTIC_CONFIG_FLOAT_BOUNDS = {
    "temperature": (0.0, 1.0),
}


def _is_safe_diagnostic_id(value: Any) -> bool:
    return isinstance(value, str) and _SAFE_DIAGNOSTIC_ID.fullmatch(value) is not None


def _trusted_snapshot_nodes(snapshot: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    trusted: Dict[str, Dict[str, Any]] = {}
    seen = set()
    nodes = snapshot.get("nodes")
    if not isinstance(nodes, list):
        return trusted

    for node in nodes:
        if not isinstance(node, dict):
            continue
        node_id = node.get("id")
        if not _is_safe_diagnostic_id(node_id):
            continue
        if node_id in seen:
            trusted.pop(node_id, None)
            continue
        seen.add(node_id)
        node_type = node.get("type")
        if type(node_type) is str and node_type in _SAFE_DIAGNOSTIC_NODE_TYPES:
            trusted[node_id] = node
    return trusted


def _trusted_snapshot_edge_ids(snapshot: Dict[str, Any]) -> frozenset:
    trusted = set()
    seen = set()
    edges = snapshot.get("edges")
    if not isinstance(edges, list):
        return frozenset()

    for edge in edges:
        if not isinstance(edge, dict):
            continue
        edge_id = edge.get("id")
        if not _is_safe_diagnostic_id(edge_id):
            continue
        if edge_id in seen:
            trusted.discard(edge_id)
            continue
        seen.add(edge_id)
        trusted.add(edge_id)
    return frozenset(trusted)


def _project_safe_diagnostic_config(config: Any) -> Dict[str, Any]:
    if not isinstance(config, dict):
        return {}

    projected: Dict[str, Any] = {}
    for key, value in config.items():
        if key not in _SAFE_DIAGNOSTIC_CONFIG_KEYS:
            continue
        if key in _SAFE_DIAGNOSTIC_CONFIG_ENUMS:
            if type(value) is str and value in _SAFE_DIAGNOSTIC_CONFIG_ENUMS[key]:
                projected[key] = value
        elif key in _SAFE_DIAGNOSTIC_CONFIG_BOOLEAN_KEYS:
            if type(value) is bool:
                projected[key] = value
        elif key in _SAFE_DIAGNOSTIC_CONFIG_INTEGER_BOUNDS:
            if type(value) is int:
                minimum, maximum = _SAFE_DIAGNOSTIC_CONFIG_INTEGER_BOUNDS[key]
                if minimum <= value <= maximum:
                    projected[key] = value
        elif key in _SAFE_DIAGNOSTIC_CONFIG_FLOAT_BOUNDS:
            if type(value) is int:
                minimum, maximum = _SAFE_DIAGNOSTIC_CONFIG_FLOAT_BOUNDS[key]
                if minimum <= value <= maximum:
                    projected[key] = value
            elif type(value) is float and math.isfinite(value):
                minimum, maximum = _SAFE_DIAGNOSTIC_CONFIG_FLOAT_BOUNDS[key]
                if minimum <= value <= maximum:
                    projected[key] = value
    return projected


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
        snapshot = record.workflow_snapshot
        if not isinstance(snapshot, dict) or not snapshot:
            # M4-04: no mutable fallback.
            return None

        snapshot_nodes = _trusted_snapshot_nodes(snapshot)
        snapshot_edge_ids = _trusted_snapshot_edge_ids(snapshot)
        trusted_failed_node_id = (
            record.failed_node_id
            if _is_safe_diagnostic_id(record.failed_node_id)
            and record.failed_node_id in snapshot_nodes
            else None
        )
        logs = record.logs if isinstance(record.logs, list) else []
        failed_log = next(
            (
                entry for entry in logs
                if isinstance(entry, dict)
                and entry.get("status") == ExecutionStatus.FAILED.value
            ),
            {},
        )
        failed_node = snapshot_nodes.get(trusted_failed_node_id)
        if (
            not isinstance(failed_node, dict)
            or failed_log.get("node_id") != trusted_failed_node_id
            or failed_log.get("node_type") != failed_node.get("type")
        ):
            failed_log = {}
        error_code_candidates = [
            failed_log.get("error_code"),
            record.metrics.get("error_code") if isinstance(record.metrics, dict) else None,
        ]
        err_code = next(
            (
                code for code in error_code_candidates
                if isinstance(code, str) and code in _SAFE_DIAGNOSTIC_ERROR_CODES
            ),
            ExecutionErrorCode.UNKNOWN_ERROR.value,
        )

        # Include only metadata corroborated by the immutable snapshot or stable enums.
        safe_evidence: List[str] = []
        for entry in logs[:20]:
            if not isinstance(entry, dict):
                continue
            node_id = entry.get("node_id")
            node = snapshot_nodes.get(node_id) if _is_safe_diagnostic_id(node_id) else None
            node_type = entry.get("node_type")
            status_value = entry.get("status")
            if (
                node is None
                or type(node_type) is not str
                or node_type != node.get("type")
                or not isinstance(status_value, str)
                or status_value not in _SAFE_DIAGNOSTIC_STATUSES
            ):
                continue
            parts = [
                f"node={node_id}",
                f"type={node_type}",
                f"status={status_value}",
            ]
            error_code = entry.get("error_code")
            if isinstance(error_code, str) and error_code in _SAFE_DIAGNOSTIC_ERROR_CODES:
                parts.append(f"error_code={error_code}")
            edge_id = entry.get("edge_id")
            if _is_safe_diagnostic_id(edge_id) and edge_id in snapshot_edge_ids:
                parts.append(f"edge_id={edge_id}")
            duration_ms = entry.get("duration_ms")
            if (
                (
                    type(duration_ms) is int
                    and duration_ms >= 0
                )
                or (
                    type(duration_ms) is float
                    and math.isfinite(duration_ms)
                    and duration_ms >= 0
                )
            ):
                parts.append(f"duration_ms={duration_ms}")
            safe_evidence.append(" ".join(parts))

        # Keep only recognized node metadata and validated, non-sensitive configuration values.
        context_nodes = []
        for node_id, node in snapshot_nodes.items():
            safe_cfg = _project_safe_diagnostic_config(node.get("config"))
            context_nodes.append({
                "node_id": node_id,
                "node_type": node["type"],
                "configuration": safe_cfg,
            })

        # Emit ConfigurationEvidence ONLY when a trusted non-empty config_field is recorded;
        # never emit an incomplete object with field_name=None.
        raw_config_field = failed_log.get("config_field")
        failed_node_config = failed_node.get("config") if isinstance(failed_node, dict) else None
        configuration_evidence = None
        if (
            trusted_failed_node_id
            and failed_log.get("node_id") == trusted_failed_node_id
            and isinstance(raw_config_field, str)
            and raw_config_field
            and raw_config_field == raw_config_field.strip()
            and _is_safe_diagnostic_id(raw_config_field)
            and isinstance(failed_node_config, dict)
            and raw_config_field in failed_node_config
        ):
            configuration_evidence = {
                "node_id": trusted_failed_node_id,
                "field_name": raw_config_field,
                "has_trusted_replacement": False,
            }

        node_type_label = snapshot_nodes[trusted_failed_node_id]["type"] if trusted_failed_node_id else None
        if trusted_failed_node_id and node_type_label:
            safe_error_message = (
                f"Execution failed at {node_type_label} node '{trusted_failed_node_id}' "
                f"with error code {err_code}."
            )
        elif trusted_failed_node_id:
            safe_error_message = (
                f"Execution failed at node '{trusted_failed_node_id}' with error code {err_code}."
            )
        else:
            safe_error_message = f"Execution failed with error code {err_code}."

        failure_information = {
            "workflow_id": record.workflow_id,
            "workflow_revision_id": record.workflow_revision_id,
            "execution_run_id": record.id,
            "failed_node_id": trusted_failed_node_id,
            "error_code": err_code,
            "error_message": safe_error_message,
            "safe_diagnostic_evidence": safe_evidence,
            "failed_test_ids": [],  # M2/M5 criterion binding not yet integrated (C-04 blocked)
        }
        diagnosis_context = {
            "workflow_id": record.workflow_id,
            "workflow_revision_id": record.workflow_revision_id,
            "execution_run_id": record.id,
            "nodes": context_nodes,
            "configuration_evidence": configuration_evidence,
            "affected_connection_id": (
                failed_log.get("edge_id")
                if _is_safe_diagnostic_id(failed_log.get("edge_id"))
                and failed_log.get("edge_id") in snapshot_edge_ids
                else None
            ),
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

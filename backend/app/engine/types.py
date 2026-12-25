from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Dict, Any, List, Optional, Set, Union
from app.schemas.execution import ExecutionStatus, TokenUsage, NodeExecutionLog


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class ExecutionErrorCode(str, Enum):
    """Machine-readable stable failure codes conforming to requirement M4-18."""
    CONFIG_ERROR = "CONFIG_ERROR"
    INPUT_VALIDATION_ERROR = "INPUT_VALIDATION_ERROR"
    CREDENTIAL_ERROR = "CREDENTIAL_ERROR"
    MAPPING_ERROR = "MAPPING_ERROR"
    UNSUPPORTED_TOOL = "UNSUPPORTED_TOOL"
    PROVIDER_FAILURE = "PROVIDER_FAILURE"
    DOCUMENT_READ_ERROR = "DOCUMENT_READ_ERROR"
    OUTPUT_FORMAT_ERROR = "OUTPUT_FORMAT_ERROR"
    EXECUTION_TIMEOUT = "EXECUTION_TIMEOUT"
    UNKNOWN_ERROR = "UNKNOWN_ERROR"


class ExecutionEngineError(Exception):
    """Base exception for workflow execution engine."""
    def __init__(
        self,
        message: str,
        node_id: Optional[str] = None,
        stage: Optional[str] = None,
        error_code: ExecutionErrorCode = ExecutionErrorCode.UNKNOWN_ERROR,
        edge_id: Optional[str] = None,
    ):
        super().__init__(message)
        self.message = message
        self.node_id = node_id
        self.stage = stage or "execution"
        self.error_code = error_code
        self.edge_id = edge_id


class WorkflowValidationError(ExecutionEngineError):
    """Raised when workflow structure or parameters fail validation."""
    def __init__(
        self,
        message: str,
        node_id: Optional[str] = None,
        edge_id: Optional[str] = None,
        structural: Optional[Union[Dict[str, Any], List[Dict[str, Any]]]] = None,
    ):
        super().__init__(
            message,
            node_id=node_id,
            stage="validation",
            error_code=ExecutionErrorCode.CONFIG_ERROR,
            edge_id=edge_id,
        )
        # Typed validator failure record(s) (classification, edge/node/ports).
        # This is set only by authoritative engine validation throw sites.
        # It holds either one finding mapping or a non-empty list of them.
        if isinstance(structural, dict):
            self.structural = dict(structural)
        elif (
            isinstance(structural, list)
            and structural
            and all(isinstance(item, dict) for item in structural)
        ):
            self.structural = [dict(item) for item in structural]
        else:
            self.structural = None


class CycleDetectedError(WorkflowValidationError):
    """Raised when cyclic dependencies are detected in a directed workflow."""
    pass


class NodeExecutionError(ExecutionEngineError):
    """Raised when an individual node execution fails."""
    def __init__(
        self,
        message: str,
        node_id: Optional[str] = None,
        error_code: ExecutionErrorCode = ExecutionErrorCode.UNKNOWN_ERROR,
        edge_id: Optional[str] = None,
    ):
        super().__init__(
            message,
            node_id=node_id,
            stage="execution",
            error_code=error_code,
            edge_id=edge_id,
        )


class MissingInputError(WorkflowValidationError):
    """Raised when required input for a workflow or node is missing."""
    def __init__(self, message: str, node_id: Optional[str] = None):
        super().__init__(message, node_id=node_id)
        self.error_code = ExecutionErrorCode.INPUT_VALIDATION_ERROR


class UnsupportedNodeTypeError(WorkflowValidationError):
    """Raised when encountering an unhandled or unsupported node type."""
    def __init__(self, message: str, node_id: Optional[str] = None):
        super().__init__(message, node_id=node_id)
        self.error_code = ExecutionErrorCode.CONFIG_ERROR


class ToolExecutionError(NodeExecutionError):
    """Raised when a predefined tool fails or is unauthorized."""
    def __init__(self, message: str, node_id: Optional[str] = None):
        super().__init__(
            message,
            node_id=node_id,
            error_code=ExecutionErrorCode.UNSUPPORTED_TOOL,
        )


class GeminiConfigError(NodeExecutionError):
    """Raised when Gemini API key or model configuration is missing."""
    def __init__(self, message: str, node_id: Optional[str] = None):
        super().__init__(
            message,
            node_id=node_id,
            error_code=ExecutionErrorCode.CREDENTIAL_ERROR,
        )


class HumanApprovalRequired(Exception):
    """Raised to pause execution when a human approval gate is reached."""
    def __init__(self, node_id: str, message: str = "Awaiting human sign-off"):
        super().__init__(message)
        self.node_id = node_id
        self.message = message


@dataclass
class ExecutionContext:
    """Shared execution context passed through the workflow runner."""
    workflow_id: Optional[str]
    execution_id: str
    workflow_version: str = "1.0.0"
    inputs: Dict[str, Any] = field(default_factory=dict)
    node_outputs: Dict[str, Any] = field(default_factory=dict)
    node_states: Dict[str, ExecutionStatus] = field(default_factory=dict)
    node_durations: Dict[str, float] = field(default_factory=dict)
    variables: Dict[str, Any] = field(default_factory=dict)
    logs: List[NodeExecutionLog] = field(default_factory=list)
    errors: Dict[str, str] = field(default_factory=dict)
    waiting_node_id: Optional[str] = None
    failed_node_id: Optional[str] = None
    total_api_calls: int = 0
    # M4-24: per-model token usage so a paused→resumed run prices each
    # model's tokens at its own rate across the restart boundary.
    model_token_usage: Dict[str, List[int]] = field(default_factory=dict)
    total_token_usage: TokenUsage = field(default_factory=TokenUsage)
    completed_nodes: Set[str] = field(default_factory=set)
    skipped_nodes: Set[str] = field(default_factory=set)
    start_time: str = field(default_factory=utc_now_iso)
    end_time: Optional[str] = None
    total_duration_ms: float = 0.0
    status: ExecutionStatus = ExecutionStatus.PENDING

    def record_node_log(self, log: NodeExecutionLog) -> None:
        # Replace or append log for node
        for i, existing in enumerate(self.logs):
            if existing.node_id == log.node_id:
                self.logs[i] = log
                return
        self.logs.append(log)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "workflow_id": self.workflow_id,
            "execution_id": self.execution_id,
            "workflow_version": self.workflow_version,
            "inputs": self.inputs,
            "node_outputs": self.node_outputs,
            "node_states": {k: v.value for k, v in self.node_states.items()},
            "node_durations": self.node_durations,
            "variables": self.variables,
            "logs": [log.model_dump() for log in self.logs],
            "errors": self.errors,
            "waiting_node_id": self.waiting_node_id,
            "failed_node_id": self.failed_node_id,
            "total_api_calls": self.total_api_calls,
            "total_token_usage": self.total_token_usage.model_dump(),
            "model_token_usage": self.model_token_usage,
            "completed_nodes": list(self.completed_nodes),
            "skipped_nodes": list(self.skipped_nodes),
            "start_time": self.start_time,
            "end_time": self.end_time,
            "total_duration_ms": self.total_duration_ms,
            "status": self.status.value,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ExecutionContext":
        ctx = cls(
            workflow_id=data.get("workflow_id"),
            execution_id=data["execution_id"],
            workflow_version=data.get("workflow_version", "1.0.0"),
            inputs=data.get("inputs", {}),
            node_outputs=data.get("node_outputs", {}),
            node_states={k: ExecutionStatus(v) for k, v in data.get("node_states", {}).items()},
            node_durations=data.get("node_durations", {}),
            variables=data.get("variables", {}),
            logs=[NodeExecutionLog(**item) for item in data.get("logs", [])],
            errors=data.get("errors", {}),
            waiting_node_id=data.get("waiting_node_id"),
            failed_node_id=data.get("failed_node_id"),
            total_api_calls=data.get("total_api_calls", 0),
            total_token_usage=TokenUsage(**data.get("total_token_usage", {})),
            model_token_usage={
                k: list(v) for k, v in (data.get("model_token_usage") or {}).items()
            },
            completed_nodes=set(data.get("completed_nodes", [])),
            skipped_nodes=set(data.get("skipped_nodes", [])),
            start_time=data.get("start_time", utc_now_iso()),
            end_time=data.get("end_time"),
            total_duration_ms=data.get("total_duration_ms", 0.0),
            status=ExecutionStatus(data.get("status", ExecutionStatus.PENDING.value)),
        )
        return ctx

from datetime import datetime
from enum import Enum
from typing import Dict, Any, List, Optional
from pydantic import BaseModel, Field


class ExecutionStatus(str, Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    WAITING_FOR_APPROVAL = "WAITING_FOR_APPROVAL"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    SKIPPED = "SKIPPED"
    CANCELLED = "CANCELLED"


class TokenUsage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class NodeExecutionLog(BaseModel):
    node_id: str
    node_name: str = ""
    node_type: str
    status: ExecutionStatus
    start_time: str
    end_time: Optional[str] = None
    duration_ms: float = 0.0
    input_summary: Optional[Dict[str, Any]] = None
    output_summary: Optional[Dict[str, Any]] = None
    error_message: Optional[str] = None
    error_code: Optional[str] = None
    edge_id: Optional[str] = None
    api_call_count: int = 0
    token_usage: Optional[TokenUsage] = None


class ExecutionMetrics(BaseModel):
    execution_id: str
    workflow_id: Optional[str] = None
    total_duration_ms: float = 0.0
    node_durations_ms: Dict[str, float] = Field(default_factory=dict)
    total_api_calls: int = 0
    successful_api_calls: int = 0
    failed_api_calls: int = 0
    total_token_usage: Optional[TokenUsage] = None
    estimated_cost_usd: Optional[float] = Field(
        default=None,
        description="Estimated execution cost in USD based on provider model rates. Labeled as estimated.",
    )
    # M4-23: Pricing basis, version, and currency for the estimated cost
    cost_currency: Optional[str] = Field(
        default=None,
        description="Currency of estimated_cost_usd (USD when cost is available).",
    )
    pricing_basis_version: Optional[str] = Field(
        default=None,
        description="Version identifier of the approved model pricing table used for the estimate.",
    )
    # M4-22: Per-attempt provider transport records
    provider_attempts: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="Individual provider transport attempts with attempt_id, provider, model, status, error_code, tokens, retry info.",
    )
    nodes_executed: int = 0
    nodes_skipped: int = 0
    nodes_failed: int = 0
    failed_node_id: Optional[str] = None
    failed_edge_id: Optional[str] = None
    structural_failure: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Authoritative M4 structural validation failure evidence, when available.",
    )
    reexecution_overhead_ms: Optional[float] = None


class WorkflowExecuteRequest(BaseModel):
    inputs: Dict[str, Any] = Field(default_factory=dict)
    version: Optional[str] = "1.0.0"


class ApprovalActionRequest(BaseModel):
    comment: Optional[str] = None
    data: Optional[Dict[str, Any]] = None


class ExecutionReportResponse(BaseModel):
    execution_id: str
    workflow_id: Optional[str] = None
    workflow_version: str = "1.0.0"
    workflow_revision_id: Optional[str] = None
    status: ExecutionStatus
    start_time: str
    end_time: Optional[str] = None
    total_duration_ms: float = 0.0
    result: Optional[Dict[str, Any]] = None
    error_message: Optional[str] = None
    error_code: Optional[str] = None
    failed_node_id: Optional[str] = None
    failed_edge_id: Optional[str] = None
    waiting_node_id: Optional[str] = None
    node_logs: List[NodeExecutionLog] = Field(default_factory=list)
    metrics: ExecutionMetrics

from datetime import datetime
from enum import Enum
from typing import List, Dict, Any, Optional, Literal
from pydantic import BaseModel, Field, field_validator, model_validator

from app.models.workflow import normalize_workflow_snapshot
from app.schemas.canonical_workflow import RequirementsBaselineReference

NodeType = Literal[
    "Input",
    "LLM",
    "Document Reader",
    "Tool",
    "Condition",
    "Human Approval",
    "Output",
]


class NodePosition(BaseModel):
    x: float
    y: float


class WorkflowNodeSchema(BaseModel):
    id: str
    type: Optional[str] = "customWorkflow"
    name: Optional[str] = None
    position: Optional[NodePosition] = None
    data: Optional[Dict[str, Any]] = None
    config: Optional[Dict[str, Any]] = Field(default_factory=dict)
    inputHandles: Optional[List[str]] = Field(default_factory=list)
    outputHandles: Optional[List[str]] = Field(default_factory=list)


class WorkflowEdgeSchema(BaseModel):
    id: str
    source: str
    target: str
    sourceHandle: Optional[str] = None
    targetHandle: Optional[str] = None
    condition: Optional[str] = None
    animated: Optional[bool] = True


class WorkflowConfigurationSchema(BaseModel):
    timeoutSeconds: int = Field(default=300, ge=1, le=3600)
    maxRetries: int = Field(default=2, ge=0, le=5)
    autoRepairEnabled: bool = True
    executionMode: Literal["sequential", "dag", "langgraph"] = "langgraph"


class WorkflowBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    description: Optional[str] = None
    version: str = "1.0.0"
    configuration: WorkflowConfigurationSchema = Field(default_factory=WorkflowConfigurationSchema)
    nodes: List[Dict[str, Any]] = Field(default_factory=list)
    edges: List[Dict[str, Any]] = Field(default_factory=list)
    tags: List[str] = Field(default_factory=list)


class WorkflowCreate(WorkflowBase):
    """Canonical create payload; optionally carries a typed authoritative baseline reference."""

    requirements_baseline: Optional[RequirementsBaselineReference] = None


class WorkflowUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    version: Optional[str] = None
    configuration: Optional[WorkflowConfigurationSchema] = None
    nodes: Optional[List[Dict[str, Any]]] = None
    edges: Optional[List[Dict[str, Any]]] = None
    tags: Optional[List[str]] = None
    # Optional strict concurrency guard for the expected active revision.
    expected_active_revision_id: Optional[str] = None


class WorkflowRead(WorkflowBase):
    id: str
    status: str = "active"
    owner_id: str = "default-owner"
    active_revision_id: Optional[str] = None
    current_revision_number: int = 1
    is_active: bool
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class WorkflowValidateRequest(BaseModel):
    nodes: List[Dict[str, Any]]
    edges: List[Dict[str, Any]]


class WorkflowValidateResponse(BaseModel):
    is_valid: bool
    readiness_score: int
    issues: List[Dict[str, Any]] = Field(default_factory=list)
    metrics: Dict[str, Any] = Field(default_factory=dict)


class WorkflowRevisionRead(BaseModel):
    id: str
    workflow_id: str
    revision_number: int
    version: str
    snapshot: Dict[str, Any]
    graph_digest: Optional[str] = None
    change_summary: Optional[str] = None
    created_by: str
    is_active: bool
    is_verified: bool
    is_candidate: bool = False
    source_revision_id: Optional[str] = None
    requirements_baseline: Optional[Dict[str, Any]] = None
    last_execution_id: Optional[str] = None
    created_at: datetime

    @field_validator("snapshot", mode="before")
    @classmethod
    def _normalize_snapshot(cls, value: Any) -> Dict[str, Any]:
        return normalize_workflow_snapshot(value if isinstance(value, dict) else {})

    class Config:
        from_attributes = True


class WorkflowCandidateRevisionCreate(BaseModel):
    snapshot: Dict[str, Any]
    source_revision_id: str = Field(min_length=1)
    expected_graph_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    requirements_baseline: Optional[RequirementsBaselineReference] = None
    change_summary: Optional[str] = "Candidate revision registered"
    version: Optional[str] = None


class WorkflowRevisionPromoteRequest(BaseModel):
    expected_active_revision_id: Optional[str] = None
    expected_revision_id: Optional[str] = None
    execution_id: Optional[str] = None

    @model_validator(mode="after")
    def _require_expected_active_revision_id(self) -> "WorkflowRevisionPromoteRequest":
        resolved = (
            self.expected_active_revision_id
            if self.expected_active_revision_id is not None
            else self.expected_revision_id
        )
        if not isinstance(resolved, str) or not resolved.strip():
            raise ValueError("expected_active_revision_id is required and cannot be null or empty.")
        clean = resolved.strip()
        self.expected_active_revision_id = clean
        self.expected_revision_id = clean
        return self


class WorkflowRevisionRestoreRequest(BaseModel):
    expected_active_revision_id: Optional[str] = None
    expected_revision_id: Optional[str] = None
    summary: Optional[str] = None

    @model_validator(mode="after")
    def _require_expected_active_revision_id(self) -> "WorkflowRevisionRestoreRequest":
        resolved = (
            self.expected_active_revision_id
            if self.expected_active_revision_id is not None
            else self.expected_revision_id
        )
        if not isinstance(resolved, str) or not resolved.strip():
            raise ValueError("expected_active_revision_id is required and cannot be null or empty.")
        clean = resolved.strip()
        self.expected_active_revision_id = clean
        self.expected_revision_id = clean
        return self


class WorkflowExecutionCreate(BaseModel):
    workflow_id: Optional[str] = None
    revision_id: Optional[str] = None
    idempotency_key: Optional[str] = None
    status: str = "completed"
    input_payload: Optional[Dict[str, Any]] = None
    output_result: Optional[Dict[str, Any]] = None
    output: Optional[Dict[str, Any]] = None
    error_message: Optional[str] = None
    error_code: Optional[str] = None
    failed_node_id: Optional[str] = None
    execution_duration: Optional[float] = None
    repair_attempts: int = 0
    node_logs: Optional[List[Dict[str, Any]]] = None
    metrics: Optional[Dict[str, Any]] = None
    token_usage: Optional[Dict[str, Any]] = None
    ai_provider: Optional[str] = None
    ai_model: Optional[str] = None
    estimated_cost: Optional[float] = None

    @model_validator(mode="after")
    def _sync_output_alias(self) -> "WorkflowExecutionCreate":
        if self.output_result is None and self.output is not None:
            self.output_result = self.output
        return self


class WorkflowExecutionUpdate(BaseModel):
    status: Optional[str] = None
    output_result: Optional[Dict[str, Any]] = None
    output: Optional[Dict[str, Any]] = None
    error_message: Optional[str] = None
    error_code: Optional[str] = None
    failed_node_id: Optional[str] = None
    execution_duration: Optional[float] = None
    node_logs: Optional[List[Dict[str, Any]]] = None
    metrics: Optional[Dict[str, Any]] = None
    token_usage: Optional[Dict[str, Any]] = None
    ai_provider: Optional[str] = None
    ai_model: Optional[str] = None
    estimated_cost: Optional[float] = None
    completed_at: Optional[datetime] = None

    @model_validator(mode="after")
    def _sync_output_alias(self) -> "WorkflowExecutionUpdate":
        if self.output_result is None and self.output is not None:
            self.output_result = self.output
        return self


class WorkflowExecutionRead(BaseModel):
    id: str
    workflow_id: str
    revision_id: Optional[str] = None
    idempotency_key: Optional[str] = None
    input_digest: Optional[str] = None
    is_trusted: bool = False
    status: str
    input_payload: Optional[Dict[str, Any]] = None
    output_result: Optional[Dict[str, Any]] = None
    output: Optional[Dict[str, Any]] = None
    error_message: Optional[str] = None
    error_code: Optional[str] = None
    failed_node_id: Optional[str] = None
    execution_duration: Optional[float] = None
    repair_attempts: int
    node_logs: Optional[List[Dict[str, Any]]] = None
    metrics: Optional[Dict[str, Any]] = None
    token_usage: Optional[Dict[str, Any]] = None
    ai_provider: Optional[str] = None
    ai_model: Optional[str] = None
    estimated_cost: Optional[float] = None
    started_at: datetime
    completed_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class ExecutionClaimOutcome(str, Enum):
    NEWLY_CLAIMED = "NEWLY_CLAIMED"
    IN_PROGRESS = "IN_PROGRESS"
    COMPLETED = "COMPLETED"
    CONFLICT = "CONFLICT"


class ExecutionClaimRequest(BaseModel):
    idempotency_key: str = Field(..., min_length=1, max_length=128)
    revision_id: Optional[str] = None
    input_payload: Optional[Dict[str, Any]] = None
    initial_status: str = "running"
    ai_provider: Optional[str] = None
    ai_model: Optional[str] = None


class ExecutionClaimResponse(BaseModel):
    outcome: ExecutionClaimOutcome
    should_dispatch: bool
    execution_id: Optional[str] = None
    execution: Optional[WorkflowExecutionRead] = None
    idempotency_key: str
    input_digest: str
    revision_id: Optional[str] = None
    conflict_reason: Optional[str] = None

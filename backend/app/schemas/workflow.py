from datetime import datetime
from typing import List, Dict, Any, Optional, Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_serializer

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
    type: str = Field(..., description="Component type, validated against supported NodeType")
    name: str
    position: NodePosition
    config: Dict[str, Any] = Field(default_factory=dict)
    inputHandles: Optional[List[str]] = Field(default_factory=list)
    outputHandles: Optional[List[str]] = Field(default_factory=list)


class WorkflowEdgeSchema(BaseModel):
    id: str
    source: str
    target: str
    sourceHandle: Optional[str] = None
    targetHandle: Optional[str] = None
    condition: Optional[str] = None


class WorkflowConfigurationSchema(BaseModel):
    timeoutSeconds: int = Field(default=300, ge=1, le=3600)
    maxRetries: int = Field(default=2, ge=0, le=5)
    autoRepairEnabled: bool = True
    executionMode: Literal["sequential", "dag", "langgraph"] = "langgraph"
    collectMetrics: bool = Field(
        default=True,
        description="Enables runtime performance tracking (execution duration, node status, timestamps, latency)"
    )


class RequirementsBaselineReference(BaseModel):
    """Producer reference to an immutable baseline, without an assertion of authorization."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    baseline_id: str = Field(strict=True, pattern=r"^bl-[0-9a-f]{16}$")
    baseline_digest: str = Field(strict=True, pattern=r"^[0-9a-f]{64}$")


class WorkflowBaselineCarrier(BaseModel):
    requirements_baseline: Optional[RequirementsBaselineReference] = Field(default=None, frozen=True)

    @field_validator("requirements_baseline")
    @classmethod
    def require_pair_if_present(cls, reference):
        if reference is None:
            raise ValueError("Omit requirements_baseline for a graph without a baseline.")
        return reference

    @model_serializer(mode="wrap")
    def serialize_baseline(self, handler):
        payload = handler(self)
        if self.requirements_baseline is None:
            payload.pop("requirements_baseline", None)
        return payload


class WorkflowBase(WorkflowBaselineCarrier):
    name: str = Field(..., min_length=1, max_length=120)
    description: Optional[str] = None
    version: str = "1.0.0"
    configuration: WorkflowConfigurationSchema = Field(default_factory=WorkflowConfigurationSchema)
    nodes: List[WorkflowNodeSchema] = Field(default_factory=list)
    edges: List[WorkflowEdgeSchema] = Field(default_factory=list)
    tags: List[str] = Field(default_factory=list)


class WorkflowCreate(WorkflowBase):
    pass


class WorkflowRead(WorkflowBase):
    id: str
    is_active: bool
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


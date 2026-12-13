import uuid
from datetime import datetime, timezone
from typing import Optional, Dict, Any, List
from sqlalchemy import (
    Column,
    String,
    DateTime,
    Text,
    JSON,
    Boolean,
    Integer,
    Float,
    ForeignKey,
    Index,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship
from app.database.base import Base


def generate_uuid() -> str:
    return str(uuid.uuid4())


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def normalize_workflow_snapshot(
    snapshot: Optional[Dict[str, Any]],
    *,
    workflow_id: Optional[str] = None,
    workflow_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Ensure a workflow snapshot exposes top-level id and name alongside metadata.id and metadata.name."""
    base: Dict[str, Any] = dict(snapshot) if isinstance(snapshot, dict) else {}
    raw_meta = base.get("metadata")
    metadata: Dict[str, Any] = dict(raw_meta) if isinstance(raw_meta, dict) else {}

    resolved_id = workflow_id or base.get("id") or metadata.get("id")
    resolved_name = workflow_name or base.get("name") or metadata.get("name")

    if resolved_id is not None:
        base["id"] = resolved_id
        metadata["id"] = resolved_id
    if resolved_name is not None:
        base["name"] = resolved_name
        metadata["name"] = resolved_name

    base["metadata"] = metadata
    return base


class WorkflowModel(Base):
    """SQLAlchemy model for storing workflow graphs and metadata.

    Adheres to the canonical specification in shared/workflow.schema.json.
    """

    __tablename__ = "workflows"

    id = Column(String(36), primary_key=True, default=generate_uuid, index=True)
    name = Column(String(120), nullable=False, index=True)
    description = Column(Text, nullable=True)
    status = Column(String(30), default="active", nullable=False, index=True)
    version = Column(String(20), default="1.0.0", nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)

    # Ownership & Security
    owner_id = Column(String(100), default="default-owner", nullable=False, index=True)

    # Revisions tracking
    active_revision_id = Column(String(36), nullable=True, index=True)
    current_revision_number = Column(Integer, default=1, nullable=False)

    # Canonical full structured JSON graph adhering to shared/workflow.schema.json
    workflow_json = Column(JSON, nullable=True)

    # Topology components stored as native JSON for query and frontend compatibility
    nodes = Column(JSON, nullable=False, default=list)
    edges = Column(JSON, nullable=False, default=list)
    configuration = Column(JSON, nullable=False, default=dict)
    tags = Column(JSON, nullable=False, default=list)

    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False, index=True)
    updated_at = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)

    # Relationships
    executions = relationship(
        "WorkflowExecutionModel",
        back_populates="workflow",
        cascade="all, delete-orphan",
        order_by="desc(WorkflowExecutionModel.started_at)",
    )
    revisions = relationship(
        "WorkflowRevisionModel",
        back_populates="workflow",
        cascade="all, delete-orphan",
        order_by="desc(WorkflowRevisionModel.revision_number)",
    )
    recoveries = relationship(
        "WorkflowRecoveryModel",
        back_populates="workflow",
        cascade="all, delete-orphan",
        order_by="desc(WorkflowRecoveryModel.reserved_at)",
    )

    def to_canonical_dict(self) -> Dict[str, Any]:
        """Construct full structured JSON adhering to shared/workflow.schema.json."""
        if self.workflow_json and isinstance(self.workflow_json, dict):
            payload = dict(self.workflow_json)
            metadata = dict(payload["metadata"]) if isinstance(payload.get("metadata"), dict) else {}
            metadata["id"] = self.id
            metadata["name"] = self.name
            metadata["description"] = self.description
            metadata["version"] = self.version
            metadata["tags"] = self.tags or []
            metadata["ownerId"] = self.owner_id
            metadata["activeRevisionId"] = self.active_revision_id
            metadata["currentRevisionNumber"] = self.current_revision_number
            metadata["updatedAt"] = (
                self.updated_at.isoformat() if self.updated_at else None
            )
            payload["metadata"] = metadata
            payload["nodes"] = self.nodes or []
            payload["edges"] = self.edges or []
            payload["configuration"] = self.configuration or {}
            return normalize_workflow_snapshot(
                payload, workflow_id=self.id, workflow_name=self.name
            )

        return normalize_workflow_snapshot(
            {
                "schemaVersion": "1.0.0",
                "metadata": {
                    "id": self.id,
                    "name": self.name,
                    "description": self.description or "",
                    "version": self.version or "1.0.0",
                    "tags": self.tags or [],
                    "author": self.owner_id or "AgentForge AI",
                    "ownerId": self.owner_id or "default-owner",
                    "activeRevisionId": self.active_revision_id,
                    "currentRevisionNumber": self.current_revision_number,
                    "createdAt": self.created_at.isoformat() if self.created_at else None,
                    "updatedAt": self.updated_at.isoformat() if self.updated_at else None,
                },
                "configuration": self.configuration or {
                    "timeoutSeconds": 300,
                    "maxRetries": 2,
                    "autoRepairEnabled": True,
                    "executionMode": "langgraph",
                },
                "nodes": self.nodes or [],
                "edges": self.edges or [],
            },
            workflow_id=self.id,
            workflow_name=self.name,
        )


class WorkflowRevisionModel(Base):
    """SQLAlchemy model tracking immutable workflow graph revisions."""

    __tablename__ = "workflow_revisions"
    __table_args__ = (
        UniqueConstraint("workflow_id", "revision_number", name="uq_workflow_revisions_workflow_num"),
    )

    id = Column(String(36), primary_key=True, default=generate_uuid, index=True)
    workflow_id = Column(
        String(36),
        ForeignKey("workflows.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    revision_number = Column(Integer, nullable=False, index=True)
    version = Column(String(20), default="1.0.0", nullable=False)
    snapshot = Column(JSON, nullable=False)
    graph_digest = Column(String(64), nullable=True, index=True)
    change_summary = Column(Text, nullable=True)
    created_by = Column(String(100), default="default-owner", nullable=False)
    is_active = Column(Boolean, default=False, nullable=False)
    is_verified = Column(Boolean, default=False, nullable=False)
    is_candidate = Column(Boolean, default=False, nullable=False)
    source_revision_id = Column(String(36), nullable=True)
    requirements_baseline = Column(JSON, nullable=True)
    baseline_id = Column(String(64), nullable=True, index=True)
    baseline_digest = Column(String(64), nullable=True, index=True)
    last_execution_id = Column(String(36), nullable=True)

    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False, index=True)

    # Relationships
    workflow = relationship("WorkflowModel", back_populates="revisions")
    executions = relationship("WorkflowExecutionModel", back_populates="revision")
    recoveries = relationship(
        "WorkflowRecoveryModel",
        back_populates="revision",
        foreign_keys="WorkflowRecoveryModel.revision_id",
    )


class WorkflowRecoveryModel(Base):
    """SQLAlchemy model tracking durable recovery attempts and repair life cycle."""

    __tablename__ = "workflow_recoveries"
    __table_args__ = (
        UniqueConstraint(
            "workflow_id",
            "revision_id",
            "execution_id",
            "attempt_number",
            name="uq_workflow_recoveries_scope_attempt",
        ),
    )

    id = Column(String(36), primary_key=True, default=generate_uuid, index=True)
    workflow_id = Column(
        String(36),
        ForeignKey("workflows.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    revision_id = Column(
        String(36),
        ForeignKey("workflow_revisions.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    execution_id = Column(
        String(36),
        ForeignKey("workflow_executions.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    archived_execution_id = Column(
        String(36),
        ForeignKey("orphaned_workflow_executions.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    candidate_revision_id = Column(
        String(36),
        ForeignKey("workflow_revisions.id", ondelete="SET NULL", name="fk_workflow_recoveries_candidate_revision"),
        nullable=True,
        index=True,
    )
    candidate_graph_digest = Column(String(64), nullable=True, index=True)
    candidate_execution_id = Column(
        String(36),
        ForeignKey("workflow_executions.id", ondelete="SET NULL", name="fk_workflow_recoveries_candidate_execution"),
        nullable=True,
        index=True,
    )
    attempt_number = Column(Integer, nullable=False, default=1)
    status = Column(String(30), default="reserved", nullable=False, index=True)
    attempt_status = Column(String(30), nullable=True, index=True)
    idempotency_key = Column(String(100), unique=True, index=True, nullable=True)
    verification_status = Column(String(30), nullable=True, index=True)
    verification_payload = Column(JSON, nullable=True)
    requirements_baseline_ref = Column(JSON, nullable=True)
    error_context = Column(JSON, nullable=True)
    proposed_patch = Column(JSON, nullable=True)

    reserved_at = Column(DateTime(timezone=True), default=utc_now, nullable=False, index=True)
    verified_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    promoted_at = Column(DateTime(timezone=True), nullable=True)
    rolled_back_at = Column(DateTime(timezone=True), nullable=True)
    restored_revision_id = Column(
        String(36),
        ForeignKey("workflow_revisions.id", ondelete="SET NULL", name="fk_workflow_recoveries_restored_revision"),
        nullable=True,
        index=True,
    )

    # Relationships
    workflow = relationship("WorkflowModel", back_populates="recoveries")
    revision = relationship(
        "WorkflowRevisionModel",
        back_populates="recoveries",
        foreign_keys=[revision_id],
    )


class WorkflowExecutionModel(Base):
    """SQLAlchemy model tracking runtime execution telemetry and recovery links."""

    __tablename__ = "workflow_executions"
    __table_args__ = (
        UniqueConstraint(
            "workflow_id",
            "idempotency_key",
            name="uq_workflow_executions_workflow_idempotency",
        ),
    )

    id = Column(String(36), primary_key=True, default=generate_uuid, index=True)
    workflow_id = Column(
        String(36),
        ForeignKey("workflows.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    revision_id = Column(
        String(36),
        ForeignKey("workflow_revisions.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    idempotency_key = Column(String(128), nullable=True, index=True)
    input_digest = Column(String(64), nullable=True, index=True)
    is_trusted = Column(Boolean, default=False, nullable=False)
    status = Column(String(30), default="pending", nullable=False, index=True)
    input_data = Column(JSON, nullable=True)
    output_data = Column(JSON, nullable=True)
    error_message = Column(Text, nullable=True)
    error_code = Column(String(100), nullable=True)
    failed_node_id = Column(String(100), nullable=True)
    execution_duration = Column(Float, nullable=True)
    repair_attempts = Column(Integer, default=0, nullable=False)

    # Telemetry & Monitoring
    node_logs = Column(JSON, nullable=True, default=list)
    metrics = Column(JSON, nullable=True)
    token_usage = Column(JSON, nullable=True)
    ai_provider = Column(String(50), nullable=True)
    ai_model = Column(String(100), nullable=True)
    estimated_cost = Column(Float, nullable=True)
    reliability_report = Column(JSON, nullable=True)
    repair_report = Column(JSON, nullable=True)

    started_at = Column(DateTime(timezone=True), default=utc_now, nullable=False, index=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)

    # Relationships
    workflow = relationship("WorkflowModel", back_populates="executions")
    revision = relationship("WorkflowRevisionModel", back_populates="executions")

    @property
    def input_payload(self) -> Optional[Dict[str, Any]]:
        return self.input_data

    @input_payload.setter
    def input_payload(self, val: Optional[Dict[str, Any]]) -> None:
        self.input_data = val

    @property
    def output_result(self) -> Optional[Dict[str, Any]]:
        return self.output_data

    @output_result.setter
    def output_result(self, val: Optional[Dict[str, Any]]) -> None:
        self.output_data = val

    @property
    def output(self) -> Optional[Dict[str, Any]]:
        return self.output_data

    @output.setter
    def output(self, val: Optional[Dict[str, Any]]) -> None:
        self.output_data = val


class OrphanedWorkflowExecutionModel(Base):
    """Durable archive for orphaned executions whose parent workflow was missing."""

    __tablename__ = "orphaned_workflow_executions"

    id = Column(String(36), primary_key=True, index=True)
    original_workflow_id = Column(String(36), nullable=False, index=True)
    revision_id = Column(String(36), nullable=True, index=True)
    input_digest = Column(String(64), nullable=True, index=True)
    is_trusted = Column(Boolean, default=False, nullable=False)
    status = Column(String(30), default="pending", nullable=False, index=True)
    input_data = Column(JSON, nullable=True)
    output_data = Column(JSON, nullable=True)
    input_payload = Column(JSON, nullable=True)
    output_result = Column(JSON, nullable=True)
    error_message = Column(Text, nullable=True)
    error_code = Column(String(100), nullable=True)
    failed_node_id = Column(String(100), nullable=True)
    execution_duration = Column(Float, nullable=True)
    repair_attempts = Column(Integer, default=0, nullable=False)
    node_logs = Column(JSON, nullable=True)
    metrics = Column(JSON, nullable=True)
    token_usage = Column(JSON, nullable=True)
    ai_provider = Column(String(50), nullable=True)
    ai_model = Column(String(100), nullable=True)
    estimated_cost = Column(Float, nullable=True)
    reliability_report = Column(JSON, nullable=True)
    repair_report = Column(JSON, nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=False, index=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    archived_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)
    archive_reason = Column(String(200), default="missing_parent_workflow", nullable=False)


class OrphanedWorkflowRecoveryModel(Base):
    """Durable archive for orphaned recovery records whose parent workflow was missing."""

    __tablename__ = "orphaned_workflow_recoveries"

    id = Column(String(36), primary_key=True, index=True)
    original_workflow_id = Column(String(36), nullable=False, index=True)
    revision_id = Column(String(36), nullable=True)
    execution_id = Column(String(36), nullable=True)
    archived_execution_id = Column(String(36), nullable=True)
    attempt_number = Column(Integer, nullable=False, default=1)
    status = Column(String(30), default="reserved", nullable=False)
    idempotency_key = Column(String(100), nullable=True)
    error_context = Column(JSON, nullable=True)
    proposed_patch = Column(JSON, nullable=True)
    reserved_at = Column(DateTime(timezone=True), nullable=False)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    promoted_at = Column(DateTime(timezone=True), nullable=True)
    rolled_back_at = Column(DateTime(timezone=True), nullable=True)
    archived_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)
    archive_reason = Column(String(200), default="missing_parent_workflow", nullable=False)


Index("ix_executions_workflow_started", WorkflowExecutionModel.workflow_id, WorkflowExecutionModel.started_at.desc())
Index("ix_executions_revision_started", WorkflowExecutionModel.revision_id, WorkflowExecutionModel.started_at.desc())
Index("ix_recoveries_workflow_attempt", WorkflowRecoveryModel.workflow_id, WorkflowRecoveryModel.attempt_number)

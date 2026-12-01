"""Immutable Requirement Baseline Models (BRIEF-2-05).

Stores deterministic, append-only requirement baselines and binds them to
Member 1 workflow_id + revision_id scopes so Member 5 and Member 6 always read
authoritative, tamper-evident original requirements and criteria.
"""

import uuid
from datetime import datetime, timezone
from sqlalchemy import Column, String, DateTime, Text, JSON, Index
from app.database.base import Base


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _uuid() -> str:
    return str(uuid.uuid4())


class RequirementBaselineModel(Base):
    """Immutable snapshot of analyzed requirements, criteria, and scenarios."""

    __tablename__ = "requirement_baselines"

    baseline_id = Column(String(64), primary_key=True, index=True)
    baseline_digest = Column(String(64), nullable=False, unique=True, index=True)
    source_text_digest = Column(String(64), nullable=False, index=True)
    clarification_fingerprint = Column(String(64), nullable=False)
    parent_baseline_id = Column(String(64), nullable=True, index=True)

    original_text = Column(Text, nullable=False)
    project_objective = Column(Text, nullable=False)
    clarification_answers = Column(JSON, nullable=False, default=dict)
    requirements_json = Column(JSON, nullable=False, default=dict)
    acceptance_criteria_json = Column(JSON, nullable=False, default=list)
    edge_cases_json = Column(JSON, nullable=False, default=list)
    test_scenarios_json = Column(JSON, nullable=False, default=list)
    plan_snapshot_json = Column(JSON, nullable=False, default=dict)

    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)


class WorkflowBaselineBindingModel(Base):
    """Associates a saved workflow + revision with its immutable requirement baseline."""

    __tablename__ = "workflow_baseline_bindings"

    id = Column(String(36), primary_key=True, default=_uuid, index=True)
    workflow_id = Column(String(64), nullable=False, index=True)
    revision_id = Column(String(64), nullable=False, index=True)
    baseline_id = Column(String(64), nullable=False, index=True)
    baseline_digest = Column(String(64), nullable=False)

    bound_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)


Index(
    "ix_wf_baseline_binding_unique",
    WorkflowBaselineBindingModel.workflow_id,
    WorkflowBaselineBindingModel.revision_id,
    unique=True,
)

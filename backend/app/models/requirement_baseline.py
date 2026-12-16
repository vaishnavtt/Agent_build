"""Immutable Requirement Baseline Models (BRIEF-2-05, Member 2 parity).

Mirrors Member 2's authoritative storage contract exactly (table and column
names) so the stores converge on merge, and adds the Member 1 ownership column
(``owner_principal_id``) required for verified-owner registration and
owner-scoped authorized lookup. Storage stays append-only: baselines are keyed
by canonical digest and revisions bind to exactly one immutable baseline.
"""
import uuid
from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, ForeignKey, ForeignKeyConstraint, Index, JSON, String, Text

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
    # Member 1 ownership scope for verified-owner registration and lookup.
    owner_principal_id = Column(String(100), nullable=True, index=True)
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)


class WorkflowBaselineBindingModel(Base):
    """Associates a saved workflow + revision with its immutable requirement baseline."""

    __tablename__ = "workflow_baseline_bindings"
    __table_args__ = (
        ForeignKeyConstraint(
            ["revision_id", "workflow_id"],
            ["workflow_revisions.id", "workflow_revisions.workflow_id"],
            name="fk_wf_baseline_bindings_revision_workflow",
            ondelete="CASCADE",
        ),
        Index(
            "ix_wf_baseline_binding_unique",
            "workflow_id",
            "revision_id",
            unique=True,
        ),
    )

    id = Column(String(36), primary_key=True, default=_uuid, index=True)
    workflow_id = Column(
        String(64),
        ForeignKey(
            "workflows.id",
            name="fk_wf_baseline_bindings_workflow",
            ondelete="CASCADE",
        ),
        nullable=False,
        index=True,
    )
    revision_id = Column(String(64), nullable=False, index=True)
    baseline_id = Column(
        String(64),
        ForeignKey(
            "requirement_baselines.baseline_id",
            name="fk_wf_baseline_bindings_baseline",
            ondelete="RESTRICT",
        ),
        nullable=False,
        index=True,
    )
    baseline_digest = Column(String(64), nullable=False)
    owner_principal_id = Column(String(100), nullable=True, index=True)
    bound_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)

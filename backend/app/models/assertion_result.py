"""M1-owned durable persistence for M5 assertion results."""

from datetime import datetime, timezone
from typing import Any, Callable, Optional

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, JSON, String, UniqueConstraint
from sqlalchemy.orm import relationship

from app.database.session import Base
from app.models.workflow import generate_uuid, utc_now


class AssertionResultModel(Base):
    __tablename__ = "assertion_results"

    __table_args__ = (
        UniqueConstraint(
            "principal_id",
            "execution_id",
            "case_id",
            "definition_digest",
            name="uq_assertion_results_principal_execution_case_definition",
        ),
        Index("ix_assertion_results_principal_id", "principal_id"),
        Index("ix_assertion_results_execution_id", "execution_id"),
        Index("ix_assertion_results_workflow_id", "workflow_id"),
    )

    id = Column(String(36), primary_key=True, default=generate_uuid, index=True)
    principal_id = Column(String(128), nullable=False)
    workflow_id = Column(String(36), nullable=False)
    workflow_revision_id = Column(String(36), nullable=False)
    baseline_id = Column(String(128), nullable=False)
    baseline_digest = Column(String(64), nullable=False)
    case_id = Column(String(128), nullable=False)
    definition_digest = Column(String(64), nullable=False)
    definition_revision_id = Column(String(128), nullable=False)
    input_digest = Column(String(64), nullable=False)
    execution_id = Column(String(36), nullable=False)
    outcomes_json = Column(JSON, nullable=False, default=list)
    accepted = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), default=utc_now, nullable=False)

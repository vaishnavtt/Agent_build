"""Additive migration 012: durable M5 assertion result persistence.

Revision ID: 012_assertion_result_persistence
Revises: 011_workflow_create_idempotency
Create Date: 2026-12-22 00:00:00.000000
"""

from alembic import op
import sqlalchemy as sa

revision = "012_assertion_result_persistence"
down_revision = "011_workflow_create_idempotency"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "assertion_results" in set(inspector.get_table_names()):
        return
    op.create_table(
        "assertion_results",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("principal_id", sa.String(length=128), nullable=False),
        sa.Column("workflow_id", sa.String(length=36), nullable=False),
        sa.Column("workflow_revision_id", sa.String(length=36), nullable=False),
        sa.Column("baseline_id", sa.String(length=128), nullable=False),
        sa.Column("baseline_digest", sa.String(length=64), nullable=False),
        sa.Column("case_id", sa.String(length=128), nullable=False),
        sa.Column("definition_digest", sa.String(length=64), nullable=False),
        sa.Column("definition_revision_id", sa.String(length=128), nullable=False),
        sa.Column("input_digest", sa.String(length=64), nullable=False),
        sa.Column("execution_id", sa.String(length=36), nullable=False),
        sa.Column("outcomes_json", sa.JSON(), nullable=False),
        sa.Column("accepted", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "principal_id",
            "execution_id",
            "case_id",
            "definition_digest",
            name="uq_assertion_results_principal_execution_case_definition",
        ),
    )
    op.create_index("ix_assertion_results_principal_id", "assertion_results", ["principal_id"])
    op.create_index("ix_assertion_results_execution_id", "assertion_results", ["execution_id"])
    op.create_index("ix_assertion_results_workflow_id", "assertion_results", ["workflow_id"])


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "assertion_results" not in set(inspector.get_table_names()):
        return
    op.drop_table("assertion_results")

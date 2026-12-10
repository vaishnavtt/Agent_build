"""Additive migration 004: atomic execution idempotency key

Revision ID: 004_execution_idempotency_key
Revises: 003_legacy_backfill_fks_and_constraints
Create Date: 2026-12-10 22:00:00.000000

"""
from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "004_execution_idempotency_key"
down_revision = "003_legacy_backfill_fks_and_constraints"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    if "workflow_executions" not in existing_tables:
        return

    exec_cols = {c["name"] for c in inspector.get_columns("workflow_executions")}
    existing_uqs = {uq["name"] for uq in inspector.get_unique_constraints("workflow_executions")}
    has_idem_uq = "uq_workflow_executions_workflow_idempotency" in existing_uqs

    if "idempotency_key" not in exec_cols or not has_idem_uq:
        with op.batch_alter_table("workflow_executions") as batch_op:
            if "idempotency_key" not in exec_cols:
                batch_op.add_column(sa.Column("idempotency_key", sa.String(length=128), nullable=True))
                batch_op.create_index(
                    "ix_workflow_executions_idempotency_key",
                    ["idempotency_key"],
                    unique=False,
                )
            if not has_idem_uq:
                batch_op.create_unique_constraint(
                    "uq_workflow_executions_workflow_idempotency",
                    ["workflow_id", "idempotency_key"],
                )


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    if "workflow_executions" not in existing_tables:
        return

    exec_cols = {c["name"] for c in inspector.get_columns("workflow_executions")}
    existing_uqs = {uq["name"] for uq in inspector.get_unique_constraints("workflow_executions")}
    if "idempotency_key" in exec_cols or "uq_workflow_executions_workflow_idempotency" in existing_uqs:
        with op.batch_alter_table("workflow_executions") as batch_op:
            if "uq_workflow_executions_workflow_idempotency" in existing_uqs:
                batch_op.drop_constraint("uq_workflow_executions_workflow_idempotency", type_="unique")
            if "idempotency_key" in exec_cols:
                batch_op.drop_index("ix_workflow_executions_idempotency_key")
                batch_op.drop_column("idempotency_key")


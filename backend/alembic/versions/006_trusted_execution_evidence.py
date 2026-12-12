"""Additive migration 006: trusted execution evidence flag

Revision ID: 006_trusted_execution_evidence
Revises: 005_execution_claim_and_receipt_fields
Create Date: 2026-12-12 11:30:00.000000

"""
from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "006_trusted_execution_evidence"
down_revision = "005_execution_claim_and_receipt_fields"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    for table_name in ("workflow_executions", "orphaned_workflow_executions"):
        if table_name not in existing_tables:
            continue
        existing_cols = {c["name"] for c in inspector.get_columns(table_name)}
        if "is_trusted" not in existing_cols:
            with op.batch_alter_table(table_name) as batch_op:
                batch_op.add_column(
                    sa.Column(
                        "is_trusted",
                        sa.Boolean(),
                        nullable=False,
                        server_default=sa.false(),
                    )
                )


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    for table_name in ("workflow_executions", "orphaned_workflow_executions"):
        if table_name not in existing_tables:
            continue
        existing_cols = {c["name"] for c in inspector.get_columns(table_name)}
        if "is_trusted" in existing_cols:
            with op.batch_alter_table(table_name) as batch_op:
                batch_op.drop_column("is_trusted")


"""Additive migration 005: execution input digest and receipt fields

Revision ID: 005_execution_claim_and_receipt_fields
Revises: 004_execution_idempotency_key
Create Date: 2026-12-11 23:55:00.000000

"""
from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "005_execution_claim_and_receipt_fields"
down_revision = "004_execution_idempotency_key"
branch_labels = None
depends_on = None

_NEW_COLUMNS = (
    ("input_digest", sa.String(length=64)),
    ("metrics", sa.JSON()),
    ("error_code", sa.String(length=100)),
    ("failed_node_id", sa.String(length=100)),
)


def _add_missing_columns(table_name: str, inspector: sa.Inspector) -> None:
    existing_cols = {c["name"] for c in inspector.get_columns(table_name)}
    missing = [(name, col_type) for name, col_type in _NEW_COLUMNS if name not in existing_cols]
    if not missing:
        return
    with op.batch_alter_table(table_name) as batch_op:
        for name, col_type in missing:
            batch_op.add_column(sa.Column(name, col_type, nullable=True))
            if name == "input_digest":
                batch_op.create_index(f"ix_{table_name}_input_digest", ["input_digest"], unique=False)


def _drop_existing_columns(table_name: str, inspector: sa.Inspector) -> None:
    existing_cols = {c["name"] for c in inspector.get_columns(table_name)}
    existing_indexes = {ix["name"] for ix in inspector.get_indexes(table_name)}
    present = [name for name, _ in _NEW_COLUMNS if name in existing_cols]
    if not present:
        return
    with op.batch_alter_table(table_name) as batch_op:
        ix_name = f"ix_{table_name}_input_digest"
        if ix_name in existing_indexes:
            batch_op.drop_index(ix_name)
        for name in reversed(present):
            batch_op.drop_column(name)


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    for table_name in ("workflow_executions", "orphaned_workflow_executions"):
        if table_name in existing_tables:
            _add_missing_columns(table_name, inspector)


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    for table_name in ("workflow_executions", "orphaned_workflow_executions"):
        if table_name in existing_tables:
            _drop_existing_columns(table_name, inspector)


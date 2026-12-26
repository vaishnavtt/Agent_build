"""Additive migration 011: durable workflow create idempotency.

Revision ID: 011_workflow_create_idempotency
Revises: 010_registered_case_persistence
Create Date: 2026-12-22 00:00:00.000000
"""

from alembic import op
import sqlalchemy as sa

revision = "011_workflow_create_idempotency"
down_revision = "010_registered_case_persistence"
branch_labels = None
depends_on = None


_NEW_COLUMNS = (
    ("create_idempotency_key", sa.Column("create_idempotency_key", sa.String(length=255), nullable=True)),
    ("create_request_digest", sa.Column("create_request_digest", sa.String(length=64), nullable=True)),
)


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "workflows" not in set(inspector.get_table_names()):
        return
    existing = {col["name"] for col in inspector.get_columns("workflows")}
    with op.batch_alter_table("workflows") as batch_op:
        for name, column in _NEW_COLUMNS:
            if name not in existing:
                batch_op.add_column(column)

    inspector = sa.inspect(conn)
    indexes = {ix["name"] for ix in inspector.get_indexes("workflows")}
    if "ix_workflows_create_idempotency_key" not in indexes:
        with op.batch_alter_table("workflows") as batch_op:
            batch_op.create_index(
                "ix_workflows_create_idempotency_key",
                ["create_idempotency_key"],
                unique=False,
            )

    inspector = sa.inspect(conn)
    indexes = {ix["name"] for ix in inspector.get_indexes("workflows")}
    if "uq_workflows_owner_create_idempotency" not in indexes:
        op.create_index(
            "uq_workflows_owner_create_idempotency",
            "workflows",
            ["owner_id", "create_idempotency_key"],
            unique=True,
            sqlite_where=sa.text("create_idempotency_key IS NOT NULL"),
            postgresql_where=sa.text("create_idempotency_key IS NOT NULL"),
        )


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "workflows" not in set(inspector.get_table_names()):
        return
    indexes = {ix["name"] for ix in inspector.get_indexes("workflows")}
    if "uq_workflows_owner_create_idempotency" in indexes:
        op.drop_index("uq_workflows_owner_create_idempotency", table_name="workflows")
    if "ix_workflows_create_idempotency_key" in indexes:
        with op.batch_alter_table("workflows") as batch_op:
            batch_op.drop_index("ix_workflows_create_idempotency_key")

    inspector = sa.inspect(conn)
    existing = {col["name"] for col in inspector.get_columns("workflows")}
    with op.batch_alter_table("workflows") as batch_op:
        for name, _column in reversed(_NEW_COLUMNS):
            if name in existing:
                batch_op.drop_column(name)

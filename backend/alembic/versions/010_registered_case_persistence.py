"""Additive migration 010: registered-case execution persistence and provenance.

Revision ID: 010_registered_case_persistence
Revises: 009_baseline_authoritative_binding
Create Date: 2026-12-16 00:00:00.000000
"""

from alembic import op
import sqlalchemy as sa

revision = "010_registered_case_persistence"
down_revision = "009_baseline_authoritative_binding"
branch_labels = None
depends_on = None


_NEW_COLUMNS = (
    ("case_id", sa.Column("case_id", sa.String(length=128), nullable=True)),
    ("definition_digest", sa.Column("definition_digest", sa.String(length=64), nullable=True)),
    ("claim_id", sa.Column("claim_id", sa.String(length=128), nullable=True)),
    ("baseline_id", sa.Column("baseline_id", sa.String(length=128), nullable=True)),
    ("baseline_digest", sa.Column("baseline_digest", sa.String(length=64), nullable=True)),
    ("definition_revision_id", sa.Column("definition_revision_id", sa.String(length=128), nullable=True)),
)


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing = {col["name"] for col in inspector.get_columns("workflow_executions")}
    with op.batch_alter_table("workflow_executions") as batch_op:
        for name, column in _NEW_COLUMNS:
            if name not in existing:
                batch_op.add_column(column)
    try:
        with op.batch_alter_table("workflow_executions") as batch_op:
            batch_op.create_check_constraint(
                "ck_workflow_executions_case_binding_both_or_neither",
                "(case_id IS NULL) = (definition_digest IS NULL)",
            )
    except Exception:
        pass


def downgrade() -> None:
    try:
        with op.batch_alter_table("workflow_executions") as batch_op:
            batch_op.drop_constraint(
                "ck_workflow_executions_case_binding_both_or_neither", type_="check"
            )
    except Exception:
        pass
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing = {col["name"] for col in inspector.get_columns("workflow_executions")}
    with op.batch_alter_table("workflow_executions") as batch_op:
        for name, _column in reversed(_NEW_COLUMNS):
            if name in existing:
                batch_op.drop_column(name)

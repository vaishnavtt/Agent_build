"""Additive migration 008: recovery verification bindings and scope uniqueness

Revision ID: 008_recovery_verification_bindings
Revises: 007_revision_graph_digest_and_candidate_registration
Create Date: 2026-12-12 13:30:00.000000

Adds durable recovery-verification binding columns to the existing
``workflow_recoveries`` table (no duplicate recovery model, no destructive
changes). Existing historical rows are preserved; every added column is
nullable, so the downgrade simply drops the additive bindings again.
"""
from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "008_recovery_verification_bindings"
down_revision = "007_revision_graph_digest_and_candidate_registration"
branch_labels = None
depends_on = None


_ADDED_COLUMNS = (
    ("candidate_revision_id", sa.Column("candidate_revision_id", sa.String(length=36), nullable=True)),
    ("candidate_graph_digest", sa.Column("candidate_graph_digest", sa.String(length=64), nullable=True)),
    ("candidate_execution_id", sa.Column("candidate_execution_id", sa.String(length=36), nullable=True)),
    ("attempt_status", sa.Column("attempt_status", sa.String(length=30), nullable=True)),
    ("verification_status", sa.Column("verification_status", sa.String(length=30), nullable=True)),
    ("verification_payload", sa.Column("verification_payload", sa.JSON(), nullable=True)),
    ("requirements_baseline_ref", sa.Column("requirements_baseline_ref", sa.JSON(), nullable=True)),
    ("verified_at", sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True)),
    ("restored_revision_id", sa.Column("restored_revision_id", sa.String(length=36), nullable=True)),
)

_ADDED_INDEXES = (
    ("ix_workflow_recoveries_candidate_revision_id", ["candidate_revision_id"]),
    ("ix_workflow_recoveries_candidate_graph_digest", ["candidate_graph_digest"]),
    ("ix_workflow_recoveries_candidate_execution_id", ["candidate_execution_id"]),
    ("ix_workflow_recoveries_attempt_status", ["attempt_status"]),
    ("ix_workflow_recoveries_verification_status", ["verification_status"]),
    ("ix_workflow_recoveries_restored_revision_id", ["restored_revision_id"]),
)

_ADDED_FKS = (
    (
        "fk_workflow_recoveries_candidate_revision",
        "workflow_revisions",
        ["candidate_revision_id"],
    ),
    (
        "fk_workflow_recoveries_candidate_execution",
        "workflow_executions",
        ["candidate_execution_id"],
    ),
    (
        "fk_workflow_recoveries_restored_revision",
        "workflow_revisions",
        ["restored_revision_id"],
    ),
)


def _snapshot(conn):
    inspector = sa.inspect(conn)
    if "workflow_recoveries" not in inspector.get_table_names():
        return None
    table = "workflow_recoveries"
    return {
        "columns": {c["name"] for c in inspector.get_columns(table)},
        "indexes": {ix["name"] for ix in inspector.get_indexes(table)},
        "uniques": {uq["name"] for uq in inspector.get_unique_constraints(table)},
        "fks": {fk["name"] for fk in inspector.get_foreign_keys(table) if fk.get("name")},
    }


def upgrade() -> None:
    conn = op.get_bind()
    state = _snapshot(conn)
    if state is None:
        return

    with op.batch_alter_table("workflow_recoveries") as batch_op:
        for _name, column in _ADDED_COLUMNS:
            if _name not in state["columns"]:
                batch_op.add_column(column)
        for ix_name, cols in _ADDED_INDEXES:
            if ix_name not in state["indexes"]:
                batch_op.create_index(ix_name, cols, unique=False)
        for fk_name, referent, local_cols in _ADDED_FKS:
            if fk_name not in state["fks"]:
                batch_op.create_foreign_key(
                    fk_name,
                    referent,
                    local_cols,
                    ["id"],
                    ondelete="SET NULL",
                )
        if "uq_workflow_recoveries_scope_attempt" not in state["uniques"]:
            batch_op.create_unique_constraint(
                "uq_workflow_recoveries_scope_attempt",
                ["workflow_id", "revision_id", "execution_id", "attempt_number"],
            )


def downgrade() -> None:
    conn = op.get_bind()
    state = _snapshot(conn)
    if state is None:
        return

    with op.batch_alter_table("workflow_recoveries") as batch_op:
        if "uq_workflow_recoveries_scope_attempt" in state["uniques"]:
            batch_op.drop_constraint("uq_workflow_recoveries_scope_attempt", type_="unique")
        for fk_name, _referent, _local_cols in reversed(_ADDED_FKS):
            if fk_name in state["fks"]:
                batch_op.drop_constraint(fk_name, type_="foreignkey")
        for ix_name, _cols in reversed(_ADDED_INDEXES):
            if ix_name in state["indexes"]:
                batch_op.drop_index(ix_name)
        for name, _column in reversed(_ADDED_COLUMNS):
            if name in state["columns"]:
                batch_op.drop_column(name)

"""Additive migration 007: revision graph_digest and durable candidate registration

Revision ID: 007_revision_graph_digest_and_candidate_registration
Revises: 006_trusted_execution_evidence
Create Date: 2026-12-12 13:05:00.000000

"""
import hashlib
import json
from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "007_revision_graph_digest_and_candidate_registration"
down_revision = "006_trusted_execution_evidence"
branch_labels = None
depends_on = None


def _canonical_graph_digest(snapshot_val) -> str:
    if isinstance(snapshot_val, str):
        parsed = json.loads(snapshot_val)
    else:
        parsed = snapshot_val if snapshot_val is not None else {}
    canonical = json.dumps(parsed, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    if "workflow_revisions" not in existing_tables:
        return

    existing_cols = {c["name"] for c in inspector.get_columns("workflow_revisions")}
    with op.batch_alter_table("workflow_revisions") as batch_op:
        if "graph_digest" not in existing_cols:
            batch_op.add_column(sa.Column("graph_digest", sa.String(length=64), nullable=True))
            batch_op.create_index("ix_workflow_revisions_graph_digest", ["graph_digest"], unique=False)
        if "is_candidate" not in existing_cols:
            batch_op.add_column(
                sa.Column(
                    "is_candidate",
                    sa.Boolean(),
                    nullable=False,
                    server_default=sa.false(),
                )
            )
        if "source_revision_id" not in existing_cols:
            batch_op.add_column(sa.Column("source_revision_id", sa.String(length=36), nullable=True))
        if "requirements_baseline" not in existing_cols:
            batch_op.add_column(sa.Column("requirements_baseline", sa.JSON(), nullable=True))

    # Backfill graph_digest for existing immutable revisions when missing
    rows = conn.execute(
        sa.text("SELECT id, snapshot, graph_digest FROM workflow_revisions")
    ).fetchall()
    for row in rows:
        rev_id, snapshot_val, current_digest = row[0], row[1], row[2]
        if current_digest is None:
            try:
                digest = _canonical_graph_digest(snapshot_val)
            except (TypeError, ValueError):
                continue
            conn.execute(
                sa.text("UPDATE workflow_revisions SET graph_digest = :digest WHERE id = :id"),
                {"digest": digest, "id": rev_id},
            )


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    if "workflow_revisions" not in existing_tables:
        return

    existing_cols = {c["name"] for c in inspector.get_columns("workflow_revisions")}
    existing_indexes = {ix["name"] for ix in inspector.get_indexes("workflow_revisions")}
    with op.batch_alter_table("workflow_revisions") as batch_op:
        if "ix_workflow_revisions_graph_digest" in existing_indexes:
            batch_op.drop_index("ix_workflow_revisions_graph_digest")
        for col_name in ("requirements_baseline", "source_revision_id", "is_candidate", "graph_digest"):
            if col_name in existing_cols:
                batch_op.drop_column(col_name)

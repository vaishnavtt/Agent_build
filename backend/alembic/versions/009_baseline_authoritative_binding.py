"""Additive migration 009: authoritative baseline storage and revision binding

Revision ID: 009_baseline_authoritative_binding
Revises: 008_recovery_verification_bindings
Create Date: 2026-12-14 09:00:00.000000

Creates Member 2's authoritative baseline tables (``requirement_baselines``,
``workflow_baseline_bindings``) with Member 1's ownership columns when they are
absent, and adds the immutable revision-side baseline identity columns
(``baseline_id``, ``baseline_digest``) to ``workflow_revisions``. Everything is
additive and nullable; historical rows and digests are untouched.

Downgrade safety: revision columns and the Member 1 ownership columns are
dropped; the two baseline tables are dropped only when this migration created
them in the same database and they hold no rows, so a pre-existing Member 2
store is never destroyed by an M1 downgrade.
"""
from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "009_baseline_authoritative_binding"
down_revision = "008_recovery_verification_bindings"
branch_labels = None
depends_on = None


_BASELINE_COLUMNS = (
    sa.Column("baseline_id", sa.String(length=64), primary_key=True),
    sa.Column("baseline_digest", sa.String(length=64), nullable=False, unique=True),
    sa.Column("source_text_digest", sa.String(length=64), nullable=False),
    sa.Column("clarification_fingerprint", sa.String(length=64), nullable=False),
    sa.Column("parent_baseline_id", sa.String(length=64), nullable=True),
    sa.Column("original_text", sa.Text(), nullable=False),
    sa.Column("project_objective", sa.Text(), nullable=False),
    sa.Column("clarification_answers", sa.JSON(), nullable=False),
    sa.Column("requirements_json", sa.JSON(), nullable=False),
    sa.Column("acceptance_criteria_json", sa.JSON(), nullable=False),
    sa.Column("edge_cases_json", sa.JSON(), nullable=False),
    sa.Column("test_scenarios_json", sa.JSON(), nullable=False),
    sa.Column("plan_snapshot_json", sa.JSON(), nullable=False),
    sa.Column("owner_principal_id", sa.String(length=100), nullable=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
)

_BINDING_COLUMNS = (
    sa.Column("id", sa.String(length=36), primary_key=True),
    sa.Column("workflow_id", sa.String(length=64), nullable=False),
    sa.Column("revision_id", sa.String(length=64), nullable=False),
    sa.Column("baseline_id", sa.String(length=64), nullable=False),
    sa.Column("baseline_digest", sa.String(length=64), nullable=False),
    sa.Column("owner_principal_id", sa.String(length=100), nullable=True),
    sa.Column("bound_at", sa.DateTime(timezone=True), nullable=False),
)

_REVISION_BASELINE_COLUMNS = (
    ("baseline_id", sa.Column("baseline_id", sa.String(length=64), nullable=True)),
    ("baseline_digest", sa.Column("baseline_digest", sa.String(length=64), nullable=True)),
)

_OWNER_COLUMNS = (
    ("requirement_baselines", "owner_principal_id"),
    ("workflow_baseline_bindings", "owner_principal_id"),
)


def _tables(conn) -> set:
    return set(sa.inspect(conn).get_table_names())


def _columns(conn, table: str) -> set:
    return {c["name"] for c in sa.inspect(conn).get_columns(table)}


def _create_baseline_indexes() -> None:
    op.create_index("ix_requirement_baselines_baseline_id", "requirement_baselines", ["baseline_id"])
    op.create_index("ix_requirement_baselines_baseline_digest", "requirement_baselines", ["baseline_digest"])
    op.create_index("ix_requirement_baselines_source_text_digest", "requirement_baselines", ["source_text_digest"])
    op.create_index("ix_requirement_baselines_parent_baseline_id", "requirement_baselines", ["parent_baseline_id"])
    op.create_index("ix_requirement_baselines_owner_principal_id", "requirement_baselines", ["owner_principal_id"])
    op.create_index("ix_workflow_baseline_bindings_workflow_id", "workflow_baseline_bindings", ["workflow_id"])
    op.create_index("ix_workflow_baseline_bindings_revision_id", "workflow_baseline_bindings", ["revision_id"])
    op.create_index("ix_workflow_baseline_bindings_baseline_id", "workflow_baseline_bindings", ["baseline_id"])
    op.create_index("ix_workflow_baseline_bindings_owner_principal_id", "workflow_baseline_bindings", ["owner_principal_id"])
    op.create_index(
        "ix_wf_baseline_binding_unique",
        "workflow_baseline_bindings",
        ["workflow_id", "revision_id"],
        unique=True,
    )


def upgrade() -> None:
    conn = op.get_bind()
    tables = _tables(conn)
    created: list[str] = []

    if "requirement_baselines" not in tables:
        op.create_table("requirement_baselines", *_BASELINE_COLUMNS)
        created.append("requirement_baselines")
    else:
        existing = _columns(conn, "requirement_baselines")
        if "owner_principal_id" not in existing:
            with op.batch_alter_table("requirement_baselines") as batch_op:
                batch_op.add_column(sa.Column("owner_principal_id", sa.String(length=100), nullable=True))

    if "workflow_baseline_bindings" not in tables:
        op.create_table("workflow_baseline_bindings", *_BINDING_COLUMNS)
        created.append("workflow_baseline_bindings")
    else:
        existing = _columns(conn, "workflow_baseline_bindings")
        if "owner_principal_id" not in existing:
            with op.batch_alter_table("workflow_baseline_bindings") as batch_op:
                batch_op.add_column(sa.Column("owner_principal_id", sa.String(length=100), nullable=True))

    _create_baseline_indexes()

    if "workflow_revisions" in tables:
        existing = _columns(conn, "workflow_revisions")
        with op.batch_alter_table("workflow_revisions") as batch_op:
            for name, column in _REVISION_BASELINE_COLUMNS:
                if name not in existing:
                    batch_op.add_column(column)
            if "baseline_id" not in existing:
                batch_op.create_index("ix_workflow_revisions_baseline_id", ["baseline_id"])
            if "baseline_digest" not in existing:
                batch_op.create_index("ix_workflow_revisions_baseline_digest", ["baseline_digest"])

    if created:
        marker = sa.table(
            "alembic_baseline_009_created",
            sa.column("table_name", sa.String(64)),
        )
        op.create_table(
            "alembic_baseline_009_created",
            sa.Column("table_name", sa.String(64), primary_key=True),
        )
        for table in created:
            op.execute(marker.insert().values(table_name=table))


def downgrade() -> None:
    conn = op.get_bind()
    tables = _tables(conn)

    if "workflow_revisions" in tables:
        existing = _columns(conn, "workflow_revisions")
        with op.batch_alter_table("workflow_revisions") as batch_op:
            if "baseline_digest" in existing:
                batch_op.drop_index("ix_workflow_revisions_baseline_digest")
            if "baseline_id" in existing:
                batch_op.drop_index("ix_workflow_revisions_baseline_id")
            for name, _column in reversed(_REVISION_BASELINE_COLUMNS):
                if name in existing:
                    batch_op.drop_column(name)

    created_by_009: set = set()
    if "alembic_baseline_009_created" in tables:
        result = conn.execute(
            sa.text("SELECT table_name FROM alembic_baseline_009_created")
        )
        created_by_009 = {row[0] for row in result}

    for table in ("workflow_baseline_bindings", "requirement_baselines"):
        if table not in tables:
            continue
        if table in created_by_009:
            row_count = conn.execute(sa.text(f"SELECT COUNT(*) FROM {table}")).scalar()
            if not row_count:
                op.drop_table(table)
                continue
        existing = _columns(conn, table)
        with op.batch_alter_table(table) as batch_op:
            if "owner_principal_id" in existing:
                batch_op.drop_column("owner_principal_id")

    if "alembic_baseline_009_created" in tables:
        op.drop_table("alembic_baseline_009_created")

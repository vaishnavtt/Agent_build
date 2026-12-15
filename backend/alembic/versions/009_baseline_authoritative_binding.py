"""Additive migration 009: authoritative baseline storage and revision binding

Revision ID: 009_baseline_authoritative_binding
Revises: 008_recovery_verification_bindings
Create Date: 2026-12-14 09:00:00.000000

Creates Member 2's authoritative baseline tables (``requirement_baselines``,
``workflow_baseline_bindings``) with Member 1's ownership columns when they are
absent, and adds the immutable revision-side baseline identity columns
(``baseline_id``, ``baseline_digest``) to ``workflow_revisions``. Everything is
additive and nullable; historical rows and digests are untouched.

Compatibility with an existing Member 2 baseline schema:
- Existing tables and rows are preserved.  Missing ownership columns and
  indexes are added only when absent.
- Downgrade removes only what this migration created or added.  Pre-existing
  Member 2 tables and columns are never dropped, and a table created by 009 is
  dropped only when it holds no rows.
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

_BASELINE_INDEXES = (
    ("ix_requirement_baselines_baseline_id", "requirement_baselines", ["baseline_id"], False),
    ("ix_requirement_baselines_baseline_digest", "requirement_baselines", ["baseline_digest"], False),
    ("ix_requirement_baselines_source_text_digest", "requirement_baselines", ["source_text_digest"], False),
    ("ix_requirement_baselines_parent_baseline_id", "requirement_baselines", ["parent_baseline_id"], False),
    ("ix_requirement_baselines_owner_principal_id", "requirement_baselines", ["owner_principal_id"], False),
    ("ix_workflow_baseline_bindings_workflow_id", "workflow_baseline_bindings", ["workflow_id"], False),
    ("ix_workflow_baseline_bindings_revision_id", "workflow_baseline_bindings", ["revision_id"], False),
    ("ix_workflow_baseline_bindings_baseline_id", "workflow_baseline_bindings", ["baseline_id"], False),
    ("ix_workflow_baseline_bindings_owner_principal_id", "workflow_baseline_bindings", ["owner_principal_id"], False),
    ("ix_wf_baseline_binding_unique", "workflow_baseline_bindings", ["workflow_id", "revision_id"], True),
)

_REVISION_BASELINE_INDEXES = (
    ("ix_workflow_revisions_baseline_id", ["baseline_id"]),
    ("ix_workflow_revisions_baseline_digest", ["baseline_digest"]),
)

_MARKER_TABLE = "alembic_baseline_009_created"


def _tables(conn) -> set:
    return set(sa.inspect(conn).get_table_names())


def _columns(conn, table: str) -> set:
    return {c["name"] for c in sa.inspect(conn).get_columns(table)}


def _indexes(conn, table: str) -> set:
    return {ix["name"] for ix in sa.inspect(conn).get_indexes(table)}


def _read_marker(conn) -> set:
    if _MARKER_TABLE not in _tables(conn):
        return set()
    result = conn.execute(sa.text(f"SELECT table_name FROM {_MARKER_TABLE}"))
    return {row[0] for row in result}


def _write_marker(conn, tokens: set) -> None:
    if not tokens:
        return
    if _MARKER_TABLE not in _tables(conn):
        op.create_table(
            _MARKER_TABLE,
            sa.Column("table_name", sa.String(64), primary_key=True),
        )
    existing = _read_marker(conn)
    marker = sa.table(
        _MARKER_TABLE,
        sa.column("table_name", sa.String(64)),
    )
    for token in sorted(tokens - existing):
        op.execute(marker.insert().values(table_name=token))


def upgrade() -> None:
    conn = op.get_bind()
    tables = _tables(conn)
    tokens: set = set()

    if "requirement_baselines" not in tables:
        op.create_table("requirement_baselines", *_BASELINE_COLUMNS)
        tokens.add("table:requirement_baselines")
    else:
        existing = _columns(conn, "requirement_baselines")
        if "owner_principal_id" not in existing:
            with op.batch_alter_table("requirement_baselines") as batch_op:
                batch_op.add_column(sa.Column("owner_principal_id", sa.String(length=100), nullable=True))
            tokens.add("column:requirement_baselines.owner_principal_id")

    if "workflow_baseline_bindings" not in tables:
        op.create_table("workflow_baseline_bindings", *_BINDING_COLUMNS)
        tokens.add("table:workflow_baseline_bindings")
    else:
        existing = _columns(conn, "workflow_baseline_bindings")
        if "owner_principal_id" not in existing:
            with op.batch_alter_table("workflow_baseline_bindings") as batch_op:
                batch_op.add_column(sa.Column("owner_principal_id", sa.String(length=100), nullable=True))
            tokens.add("column:workflow_baseline_bindings.owner_principal_id")

    for ix_name, table, cols, unique in _BASELINE_INDEXES:
        if ix_name not in _indexes(conn, table):
            op.create_index(ix_name, table, cols, unique=unique)
            tokens.add(f"index:{table}.{ix_name}")

    if "workflow_revisions" in tables:
        existing = _columns(conn, "workflow_revisions")
        existing_indexes = _indexes(conn, "workflow_revisions")
        missing_columns = [
            (name, column) for name, column in _REVISION_BASELINE_COLUMNS if name not in existing
        ]
        missing_indexes = [
            (ix_name, cols)
            for ix_name, cols in _REVISION_BASELINE_INDEXES
            if ix_name not in existing_indexes
        ]
        if missing_columns or missing_indexes:
            with op.batch_alter_table("workflow_revisions") as batch_op:
                for name, column in missing_columns:
                    batch_op.add_column(column)
                    tokens.add(f"column:workflow_revisions.{name}")
                for ix_name, cols in missing_indexes:
                    batch_op.create_index(ix_name, cols)
                    tokens.add(f"index:workflow_revisions.{ix_name}")

    _write_marker(conn, tokens)


def downgrade() -> None:
    conn = op.get_bind()
    tables = _tables(conn)
    tokens = _read_marker(conn)
    created_tables = {
        token.split(":", 1)[1]
        for token in tokens
        if token.startswith("table:")
    }
    # Backward-compatible plain table names from older marker rows.
    created_tables |= {token for token in tokens if ":" not in token}
    added_columns = {
        tuple(token.split(":", 1)[1].split(".", 1))
        for token in tokens
        if token.startswith("column:")
    }
    added_indexes = {
        tuple(token.split(":", 1)[1].split(".", 1))
        for token in tokens
        if token.startswith("index:")
    }

    if "workflow_revisions" in tables:
        existing = _columns(conn, "workflow_revisions")
        existing_indexes = _indexes(conn, "workflow_revisions")
        drop_indexes = [
            ix_name
            for ix_name, _cols in reversed(_REVISION_BASELINE_INDEXES)
            if ("workflow_revisions", ix_name) in added_indexes
            and ix_name in existing_indexes
        ]
        drop_columns = [
            name
            for name, _column in reversed(_REVISION_BASELINE_COLUMNS)
            if ("workflow_revisions", name) in added_columns and name in existing
        ]
        # SQLite batch rebuilds cannot drop an index in the same batch after
        # its column disappears. Drop indexes first, then rebuild the table.
        for ix_name in drop_indexes:
            op.drop_index(ix_name, table_name="workflow_revisions")
        if drop_columns:
            with op.batch_alter_table("workflow_revisions") as batch_op:
                for name in drop_columns:
                    batch_op.drop_column(name)

    for table in ("workflow_baseline_bindings", "requirement_baselines"):
        if table not in tables:
            continue
        if table in created_tables:
            row_count = conn.execute(sa.text(f"SELECT COUNT(*) FROM {table}")).scalar()
            if not row_count:
                op.drop_table(table)
                continue
            # A table created by 009 that holds data is preserved intact; do
            # not drop its columns or indexes underneath existing rows.
            continue

        existing = _columns(conn, table)
        existing_indexes = _indexes(conn, table)
        drop_indexes = [
            ix_name
            for added_table, ix_name in sorted(added_indexes)
            if added_table == table and ix_name in existing_indexes
        ]
        # Drop every index added by 009 before removing owner_principal_id,
        # so SQLite never tries to drop an index on a vanished column.
        for ix_name in drop_indexes:
            op.drop_index(ix_name, table_name=table)
        if (table, "owner_principal_id") in added_columns:
            if "owner_principal_id" in existing:
                with op.batch_alter_table(table) as batch_op:
                    batch_op.drop_column("owner_principal_id")

    if _MARKER_TABLE in tables:
        op.drop_table(_MARKER_TABLE)

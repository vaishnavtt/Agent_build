"""Additive migration 009: authoritative baseline storage and revision binding

Revision ID: 009_baseline_authoritative_binding
Revises: 008_recovery_verification_bindings
Create Date: 2026-12-14 09:00:00.000000

Creates Member 2's authoritative baseline tables (``requirement_baselines``,
``workflow_baseline_bindings``) with Member 1's ownership columns and internal
referential integrity when they are absent, and adds the immutable
revision-side baseline identity columns (``baseline_id``, ``baseline_digest``)
to ``workflow_revisions``. Everything is additive and nullable; historical
rows and digests are untouched.

Internal binding integrity:
- ``workflow_baseline_bindings.workflow_id`` references ``workflows.id``.
- ``workflow_baseline_bindings.baseline_id`` references
  ``requirement_baselines.baseline_id``.
- ``(revision_id, workflow_id)`` references
  ``workflow_revisions(id, workflow_id)`` so a binding can only attach a
  revision that belongs to the exact workflow.
- ``(workflow_id, revision_id)`` stays unique.

Compatibility with an existing Member 2 baseline schema:
- Existing tables and rows are preserved.  Missing ownership columns,
  indexes, and foreign keys are added only when absent and when existing rows
  satisfy the new constraints.  Orphaned historical rows are preserved as-is
  instead of being deleted or rewritten.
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

# (constraint name, referred table, local columns, remote columns, ondelete)
_BINDING_FKS = (
    (
        "fk_wf_baseline_bindings_workflow",
        "workflows",
        ["workflow_id"],
        ["id"],
        "CASCADE",
    ),
    (
        "fk_wf_baseline_bindings_baseline",
        "requirement_baselines",
        ["baseline_id"],
        ["baseline_id"],
        "RESTRICT",
    ),
    (
        "fk_wf_baseline_bindings_revision_workflow",
        "workflow_revisions",
        ["revision_id", "workflow_id"],
        ["id", "workflow_id"],
        "CASCADE",
    ),
)

_REVISION_COMPOSITE_UNIQUE = "uq_workflow_revisions_id_workflow"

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


def _fks(conn, table: str) -> dict:
    return {
        fk["name"]: fk
        for fk in sa.inspect(conn).get_foreign_keys(table)
        if fk.get("name")
    }


def _binding_rows_satisfy_fks(conn) -> bool:
    """Return True when every existing binding row references real parents."""
    rows = conn.execute(
        sa.text(
            "SELECT workflow_id, revision_id, baseline_id "
            "FROM workflow_baseline_bindings"
        )
    ).fetchall()
    for workflow_id, revision_id, baseline_id in rows:
        workflow = conn.execute(
            sa.text("SELECT 1 FROM workflows WHERE id = :id"),
            {"id": workflow_id},
        ).first()
        if workflow is None:
            return False
        revision = conn.execute(
            sa.text(
                "SELECT workflow_id FROM workflow_revisions WHERE id = :id"
            ),
            {"id": revision_id},
        ).first()
        if revision is None or revision[0] != workflow_id:
            return False
        baseline = conn.execute(
            sa.text(
                "SELECT 1 FROM requirement_baselines WHERE baseline_id = :id"
            ),
            {"id": baseline_id},
        ).first()
        if baseline is None:
            return False
    return True


def _toolkit_fk_constraint(name: str, referent: str, local_cols, remote_cols, ondelete: str):
    return sa.ForeignKeyConstraint(
        local_cols,
        [f"{referent}.{col}" for col in remote_cols],
        name=name,
        ondelete=ondelete,
    )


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


def _ensure_revision_composite_unique(conn, tables: set, tokens: set) -> None:
    if "workflow_revisions" not in tables:
        return
    if _REVISION_COMPOSITE_UNIQUE in _indexes(conn, "workflow_revisions"):
        return
    uniques = sa.inspect(conn).get_unique_constraints("workflow_revisions")
    if any(
        set(uq.get("column_names") or []) == {"id", "workflow_id"}
        for uq in uniques
    ):
        return
    op.create_index(
        _REVISION_COMPOSITE_UNIQUE,
        "workflow_revisions",
        ["id", "workflow_id"],
        unique=True,
    )
    tokens.add(f"index:workflow_revisions.{_REVISION_COMPOSITE_UNIQUE}")


def _create_binding_table(tokens: set) -> None:
    op.create_table(
        "workflow_baseline_bindings",
        *_BINDING_COLUMNS,
        *[
            _toolkit_fk_constraint(name, referent, local_cols, remote_cols, ondelete)
            for name, referent, local_cols, remote_cols, ondelete in _BINDING_FKS
        ],
    )
    tokens.add("table:workflow_baseline_bindings")


def _upgrade_existing_binding_table(conn, tokens: set) -> None:
    existing_cols = _columns(conn, "workflow_baseline_bindings")
    existing_fks = _fks(conn, "workflow_baseline_bindings")
    missing_fks = []
    if _binding_rows_satisfy_fks(conn):
        for fk_spec in _BINDING_FKS:
            name, referent, local_cols, remote_cols, _ondelete = fk_spec
            if name in existing_fks:
                continue
            already_present = any(
                fk.get("constrained_columns") == local_cols
                and fk.get("referred_table") == referent
                and fk.get("referred_columns") == remote_cols
                for fk in existing_fks.values()
            )
            if not already_present:
                missing_fks.append(fk_spec)
    need_owner = "owner_principal_id" not in existing_cols
    if not need_owner and not missing_fks:
        return
    with op.batch_alter_table("workflow_baseline_bindings", recreate="always") as batch_op:
        if need_owner:
            batch_op.add_column(
                sa.Column("owner_principal_id", sa.String(length=100), nullable=True)
            )
            tokens.add("column:workflow_baseline_bindings.owner_principal_id")
        for name, referent, local_cols, remote_cols, ondelete in missing_fks:
            batch_op.create_foreign_key(
                name,
                referent,
                local_cols,
                remote_cols,
                ondelete=ondelete,
            )
            tokens.add(f"fk:workflow_baseline_bindings.{name}")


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

    # Composite parent key required by the binding's (revision_id, workflow_id)
    # foreign key.  Created before the binding table so new schemas can enforce
    # the revision/workflow relationship at the database layer.
    _ensure_revision_composite_unique(conn, tables, tokens)

    if "workflow_baseline_bindings" not in tables:
        _create_binding_table(tokens)
    else:
        _upgrade_existing_binding_table(conn, tokens)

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
    added_fks = {
        tuple(token.split(":", 1)[1].split(".", 1))
        for token in tokens
        if token.startswith("fk:")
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
        if (
            ("workflow_revisions", _REVISION_COMPOSITE_UNIQUE) in added_indexes
            and _REVISION_COMPOSITE_UNIQUE in existing_indexes
        ):
            drop_indexes.append(_REVISION_COMPOSITE_UNIQUE)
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
        fks_to_drop = [
            fk_name
            for added_table, fk_name in sorted(added_fks)
            if added_table == table
        ]
        drop_owner = (
            (table, "owner_principal_id") in added_columns
            and "owner_principal_id" in existing
        )
        if fks_to_drop or drop_owner:
            with op.batch_alter_table(table, recreate="always") as batch_op:
                for fk_name in fks_to_drop:
                    batch_op.drop_constraint(fk_name, type_="foreignkey")
                if drop_owner:
                    batch_op.drop_column("owner_principal_id")

    if _MARKER_TABLE in tables:
        op.drop_table(_MARKER_TABLE)

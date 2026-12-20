"""Additive migration 008: recovery verification bindings and scope uniqueness

Revision ID: 008_recovery_verification_bindings
Revises: 007_revision_graph_digest_and_candidate_registration
Create Date: 2026-12-12 13:30:00.000000

Adds durable recovery-verification binding columns to the existing
``workflow_recoveries`` table (no duplicate recovery model, no destructive
changes). Existing historical rows are preserved; every added column is
nullable (or has a default), so the downgrade simply drops the additive
bindings again.

DUPLICATE-SCOPE POLICY
----------------------
Older 007 databases can contain duplicate historical recovery-attempt scopes.
The migration never deletes, rewrites, or arbitrarily renumbers those rows.
Instead:

* every historical row and its evidence fields stay intact;
* any scope ``(workflow_id, revision_id, execution_id)`` that contains a
  duplicate ``(workflow_id, revision_id, execution_id, attempt_number)`` tuple
  is marked ``recovery_budget_state = 'ambiguous_fail_closed'`` on all of its
  rows.  The original columns are never changed;
* ambiguous scopes are preserved as historical evidence, but further recovery
  of that scope is rejected by a database trigger;
* all other scopes are protected by a partial unique index on the scope tuple
  (null-safe through ``COALESCE``), so no conflicting new scope can be added;
* if the upgrade fails, the Alembic transaction rolls back and no partial
  schema, trigger, or temporary table remains.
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
    (
        "recovery_budget_state",
        sa.Column(
            "recovery_budget_state",
            sa.String(length=30),
            nullable=False,
            server_default="active",
        ),
    ),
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

_UNIQUE_CONSTRAINT = "uq_workflow_recoveries_scope_attempt"
_SCOPE_COLUMNS = ["workflow_id", "revision_id", "execution_id", "attempt_number"]
_AMBIGUOUS_SCOPE_STATE = "ambiguous_fail_closed"
_SCOPE_TRIGGER = "trg_workflow_recoveries_ambiguous_scope_fail_closed"

_SCOPE_UNIQUE_INDEX_SQL = f"""
CREATE UNIQUE INDEX IF NOT EXISTS {_UNIQUE_CONSTRAINT}
ON workflow_recoveries (
    workflow_id,
    COALESCE(revision_id, ''),
    COALESCE(execution_id, ''),
    attempt_number
)
WHERE recovery_budget_state != '{_AMBIGUOUS_SCOPE_STATE}'
"""

_SCOPE_TRIGGER_SQL = f"""
CREATE TRIGGER IF NOT EXISTS {_SCOPE_TRIGGER}
BEFORE INSERT ON workflow_recoveries
WHEN EXISTS (
    SELECT 1 FROM workflow_recoveries
    WHERE recovery_budget_state = '{_AMBIGUOUS_SCOPE_STATE}'
      AND workflow_id = NEW.workflow_id
      AND COALESCE(revision_id, '') = COALESCE(NEW.revision_id, '')
      AND COALESCE(execution_id, '') = COALESCE(NEW.execution_id, '')
)
BEGIN
    SELECT RAISE(ABORT, 'recovery scope budget is ambiguous and fail-closed');
END
"""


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


def _find_ambiguous_scopes(conn):
    """Return historical scopes that contain duplicate attempt tuples.

    Rows are never modified here.  The caller records these scopes in the
    additive ``recovery_budget_state`` column so historical evidence remains
    intact while further recovery is fail-closed.
    """
    wr = sa.table(
        "workflow_recoveries",
        sa.column("workflow_id", sa.String),
        sa.column("revision_id", sa.String),
        sa.column("execution_id", sa.String),
        sa.column("attempt_number", sa.Integer),
    )
    result = conn.execute(
        sa.select(
            wr.c.workflow_id,
            wr.c.revision_id,
            wr.c.execution_id,
            wr.c.attempt_number,
            sa.func.count().label("cnt"),
        )
        .group_by(
            wr.c.workflow_id,
            wr.c.revision_id,
            wr.c.execution_id,
            wr.c.attempt_number,
        )
        .having(sa.func.count() > 1)
    )
    ambiguous_scopes = set()
    for row in result.fetchall():
        ambiguous_scopes.add((row[0], row[1], row[2]))
    return sorted(
        ambiguous_scopes,
        key=lambda item: tuple("" if value is None else str(value) for value in item),
    )


def _mark_ambiguous_scopes(conn, scopes) -> None:
    """Mark every row of an ambiguous historical scope as fail-closed."""
    for workflow_id, revision_id, execution_id in scopes:
        clauses = ["workflow_id = :workflow_id"]
        params = {
            "workflow_id": workflow_id,
            "state": _AMBIGUOUS_SCOPE_STATE,
        }
        if revision_id is None:
            clauses.append("revision_id IS NULL")
        else:
            clauses.append("revision_id = :revision_id")
            params["revision_id"] = revision_id
        if execution_id is None:
            clauses.append("execution_id IS NULL")
        else:
            clauses.append("execution_id = :execution_id")
            params["execution_id"] = execution_id
        conn.execute(
            sa.text(
                "UPDATE workflow_recoveries SET recovery_budget_state = :state "
                "WHERE " + " AND ".join(clauses)
            ),
            params,
        )


def upgrade() -> None:
    conn = op.get_bind()
    state = _snapshot(conn)
    if state is None:
        return

    # Guard: reject pre-existing temporary tables from any earlier interrupted
    # batch operation before touching the schema.
    leftover_tmp = sorted(
        table
        for table in sa.inspect(conn).get_table_names()
        if table.startswith("_alembic_tmp_")
    )
    if leftover_tmp:
        raise RuntimeError(
            "Migration 008 aborted: leftover temporary Alembic tables detected: "
            f"{leftover_tmp}"
        )

    # Identify historical ambiguity before modifying any schema.  Ambiguous
    # scopes are preserved and marked fail-closed; nothing is deleted.
    ambiguous_scopes = _find_ambiguous_scopes(conn)

    with op.batch_alter_table("workflow_recoveries") as batch_op:
        for name, column in _ADDED_COLUMNS:
            if name not in state["columns"]:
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

    if ambiguous_scopes:
        _mark_ambiguous_scopes(conn, ambiguous_scopes)

    # Preserve a plain unique constraint if an earlier deployment already
    # created one; otherwise enforce uniqueness for all non-ambiguous scopes
    # with a null-safe partial unique index.  Historical duplicate rows in an
    # ambiguous scope are excluded from the index and protected by the trigger.
    if _UNIQUE_CONSTRAINT not in state["uniques"]:
        conn.execute(sa.text(_SCOPE_UNIQUE_INDEX_SQL))

    conn.execute(sa.text(_SCOPE_TRIGGER_SQL))


def downgrade() -> None:
    conn = op.get_bind()
    state = _snapshot(conn)
    if state is None:
        return

    conn.execute(sa.text(f"DROP TRIGGER IF EXISTS {_SCOPE_TRIGGER}"))
    if _UNIQUE_CONSTRAINT in state["indexes"]:
        conn.execute(sa.text(f"DROP INDEX IF EXISTS {_UNIQUE_CONSTRAINT}"))

    with op.batch_alter_table("workflow_recoveries") as batch_op:
        if _UNIQUE_CONSTRAINT in state["uniques"]:
            batch_op.drop_constraint(_UNIQUE_CONSTRAINT, type_="unique")
        for fk_name, _referent, _local_cols in reversed(_ADDED_FKS):
            if fk_name in state["fks"]:
                batch_op.drop_constraint(fk_name, type_="foreignkey")
        for ix_name, _cols in reversed(_ADDED_INDEXES):
            if ix_name in state["indexes"]:
                batch_op.drop_index(ix_name)
        for name, _column in reversed(_ADDED_COLUMNS):
            if name in state["columns"]:
                batch_op.drop_column(name)

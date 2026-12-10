"""Additive migration 003: legacy payload backfill, status normalization, orphan archival, FKs, and revision uniqueness

Revision ID: 003_legacy_backfill_fks_and_constraints
Revises: 002_revisions_recovery_and_telemetry
Create Date: 2026-12-09 12:35:00.000000

"""
from datetime import datetime, timezone
from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "003_legacy_backfill_fks_and_constraints"
down_revision = "002_revisions_recovery_and_telemetry"
branch_labels = None
depends_on = None

STATUS_NORMALIZATION_MAP = {
    "PENDING": "pending",
    "pending": "pending",
    "RUNNING": "running",
    "running": "running",
    "COMPLETED": "completed",
    "completed": "completed",
    "SUCCEEDED": "completed",
    "succeeded": "completed",
    "SUCCESS": "completed",
    "success": "completed",
    "FAILED": "failed",
    "failed": "failed",
    "ERROR": "failed",
    "error": "failed",
    "REPAIRED": "repaired",
    "repaired": "repaired",
    "CANCELLED": "cancelled",
    "cancelled": "cancelled",
    "CANCELED": "cancelled",
    "canceled": "cancelled",
}


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    # 1. Pre-flight checks: abort cleanly before any DDL if invariants are violated
    leftover_tmp = [t for t in existing_tables if t.startswith("_alembic_tmp_")]
    if leftover_tmp:
        raise RuntimeError(
            f"Aborted migration 003: leftover temporary Alembic tables detected: {sorted(leftover_tmp)}"
        )

    if "workflow_revisions" in existing_tables:
        dups = conn.execute(
            sa.text(
                "SELECT workflow_id, revision_number, COUNT(*) AS cnt "
                "FROM workflow_revisions "
                "GROUP BY workflow_id, revision_number "
                "HAVING COUNT(*) > 1"
            )
        ).fetchall()
        if dups:
            raise RuntimeError(
                f"Aborted migration 003: duplicate (workflow_id, revision_number) records detected: {dups}"
            )

    # 2. Create durable orphan archive tables (preserving original workflow_id & full rows)
    if "orphaned_workflow_executions" not in existing_tables:
        op.create_table(
            "orphaned_workflow_executions",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("original_workflow_id", sa.String(length=36), nullable=False),
            sa.Column("revision_id", sa.String(length=36), nullable=True),
            sa.Column("status", sa.String(length=30), server_default="pending", nullable=False),
            sa.Column("input_data", sa.JSON(), nullable=True),
            sa.Column("output_data", sa.JSON(), nullable=True),
            sa.Column("input_payload", sa.JSON(), nullable=True),
            sa.Column("output_result", sa.JSON(), nullable=True),
            sa.Column("error_message", sa.Text(), nullable=True),
            sa.Column("execution_duration", sa.Float(), nullable=True),
            sa.Column("repair_attempts", sa.Integer(), server_default="0", nullable=False),
            sa.Column("node_logs", sa.JSON(), nullable=True),
            sa.Column("token_usage", sa.JSON(), nullable=True),
            sa.Column("ai_provider", sa.String(length=50), nullable=True),
            sa.Column("ai_model", sa.String(length=100), nullable=True),
            sa.Column("estimated_cost", sa.Float(), nullable=True),
            sa.Column("reliability_report", sa.JSON(), nullable=True),
            sa.Column("repair_report", sa.JSON(), nullable=True),
            sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("archived_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("archive_reason", sa.String(length=200), server_default="missing_parent_workflow", nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(op.f("ix_orphaned_workflow_executions_id"), "orphaned_workflow_executions", ["id"], unique=False)
        op.create_index(
            op.f("ix_orphaned_workflow_executions_original_workflow_id"),
            "orphaned_workflow_executions",
            ["original_workflow_id"],
            unique=False,
        )

    if "orphaned_workflow_recoveries" not in existing_tables:
        op.create_table(
            "orphaned_workflow_recoveries",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("original_workflow_id", sa.String(length=36), nullable=False),
            sa.Column("revision_id", sa.String(length=36), nullable=True),
            sa.Column("execution_id", sa.String(length=36), nullable=True),
            sa.Column("archived_execution_id", sa.String(length=36), nullable=True),
            sa.Column("attempt_number", sa.Integer(), server_default="1", nullable=False),
            sa.Column("status", sa.String(length=30), server_default="reserved", nullable=False),
            sa.Column("idempotency_key", sa.String(length=100), nullable=True),
            sa.Column("error_context", sa.JSON(), nullable=True),
            sa.Column("proposed_patch", sa.JSON(), nullable=True),
            sa.Column("reserved_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("promoted_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("rolled_back_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("archived_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("archive_reason", sa.String(length=200), server_default="missing_parent_workflow", nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(op.f("ix_orphaned_workflow_recoveries_id"), "orphaned_workflow_recoveries", ["id"], unique=False)
        op.create_index(
            op.f("ix_orphaned_workflow_recoveries_original_workflow_id"),
            "orphaned_workflow_recoveries",
            ["original_workflow_id"],
            unique=False,
        )

    # 3. Add archived_execution_id to workflow_recoveries to preserve links across orphan archival
    if "workflow_recoveries" in existing_tables:
        rec_cols = {c["name"] for c in inspector.get_columns("workflow_recoveries")}
        if "archived_execution_id" not in rec_cols:
            with op.batch_alter_table("workflow_recoveries") as batch_op:
                batch_op.add_column(sa.Column("archived_execution_id", sa.String(length=36), nullable=True))
                batch_op.create_foreign_key(
                    "fk_workflow_recoveries_archived_execution_id",
                    "orphaned_workflow_executions",
                    ["archived_execution_id"],
                    ["id"],
                    ondelete="SET NULL",
                )
                batch_op.create_index(
                    "ix_workflow_recoveries_archived_execution_id",
                    ["archived_execution_id"],
                    unique=False,
                )

    # 4. Archive orphaned workflow_executions & preserve recovery relationships
    now_iso = datetime.now(timezone.utc).isoformat()
    if "workflow_executions" in existing_tables and "workflows" in existing_tables:
        exec_cols = {c["name"] for c in inspector.get_columns("workflow_executions")}
        orphan_rows = conn.execute(
            sa.text(
                "SELECT id FROM workflow_executions "
                "WHERE workflow_id NOT IN (SELECT id FROM workflows)"
            )
        ).fetchall()

        if orphan_rows:
            input_payload_expr = "input_payload" if "input_payload" in exec_cols else "NULL"
            output_result_expr = "output_result" if "output_result" in exec_cols else "NULL"

            conn.execute(
                sa.text(
                    "INSERT INTO orphaned_workflow_executions ("
                    "id, original_workflow_id, revision_id, status, input_data, output_data, "
                    "input_payload, output_result, error_message, execution_duration, repair_attempts, "
                    "node_logs, token_usage, ai_provider, ai_model, estimated_cost, reliability_report, "
                    "repair_report, started_at, completed_at, archived_at, archive_reason"
                    ") "
                    "SELECT "
                    "id, workflow_id, revision_id, status, input_data, output_data, "
                    f"{input_payload_expr}, {output_result_expr}, error_message, execution_duration, repair_attempts, "
                    "node_logs, token_usage, ai_provider, ai_model, estimated_cost, reliability_report, "
                    "repair_report, started_at, completed_at, :archived_at, :archive_reason "
                    "FROM workflow_executions "
                    "WHERE workflow_id NOT IN (SELECT id FROM workflows)"
                ),
                {"archived_at": now_iso, "archive_reason": "missing_parent_workflow"},
            )

            archived_cnt = conn.execute(
                sa.text(
                    "SELECT COUNT(*) FROM orphaned_workflow_executions "
                    "WHERE id IN (SELECT id FROM workflow_executions WHERE workflow_id NOT IN (SELECT id FROM workflows))"
                )
            ).scalar()
            if archived_cnt != len(orphan_rows):
                raise RuntimeError(
                    f"Orphan archival count mismatch: expected {len(orphan_rows)}, archived {archived_cnt}"
                )

            if "workflow_recoveries" in existing_tables:
                conn.execute(
                    sa.text(
                        "UPDATE workflow_recoveries "
                        "SET archived_execution_id = execution_id, execution_id = NULL "
                        "WHERE execution_id IN (SELECT id FROM orphaned_workflow_executions)"
                    )
                )

            conn.execute(
                sa.text(
                    "DELETE FROM workflow_executions "
                    "WHERE workflow_id NOT IN (SELECT id FROM workflows)"
                )
            )

        # Nullify dangling revision_id values rather than fabricating revisions
        if "workflow_revisions" in existing_tables:
            conn.execute(
                sa.text(
                    "UPDATE workflow_executions SET revision_id = NULL "
                    "WHERE revision_id IS NOT NULL AND revision_id NOT IN (SELECT id FROM workflow_revisions)"
                )
            )

    if "workflow_recoveries" in existing_tables and "workflows" in existing_tables:
        orphan_recs = conn.execute(
            sa.text(
                "SELECT id FROM workflow_recoveries "
                "WHERE workflow_id NOT IN (SELECT id FROM workflows)"
            )
        ).fetchall()
        if orphan_recs:
            conn.execute(
                sa.text(
                    "INSERT INTO orphaned_workflow_recoveries ("
                    "id, original_workflow_id, revision_id, execution_id, archived_execution_id, "
                    "attempt_number, status, idempotency_key, error_context, proposed_patch, "
                    "reserved_at, completed_at, promoted_at, rolled_back_at, archived_at, archive_reason"
                    ") "
                    "SELECT "
                    "id, workflow_id, revision_id, execution_id, archived_execution_id, "
                    "attempt_number, status, idempotency_key, error_context, proposed_patch, "
                    "reserved_at, completed_at, promoted_at, rolled_back_at, :archived_at, :archive_reason "
                    "FROM workflow_recoveries "
                    "WHERE workflow_id NOT IN (SELECT id FROM workflows)"
                ),
                {"archived_at": now_iso, "archive_reason": "missing_parent_workflow"},
            )
            conn.execute(
                sa.text(
                    "DELETE FROM workflow_recoveries "
                    "WHERE workflow_id NOT IN (SELECT id FROM workflows)"
                )
            )

    # 5. Backfill legacy payloads & normalize recognized statuses (BEFORE provenance checks)
    if "workflow_executions" in existing_tables:
        exec_cols = {c["name"] for c in inspector.get_columns("workflow_executions")}
        if "input_payload" in exec_cols:
            conn.execute(
                sa.text(
                    "UPDATE workflow_executions SET input_data = input_payload "
                    "WHERE input_data IS NULL AND input_payload IS NOT NULL"
                )
            )
        if "output_result" in exec_cols:
            conn.execute(
                sa.text(
                    "UPDATE workflow_executions SET output_data = output_result "
                    "WHERE output_data IS NULL AND output_result IS NOT NULL"
                )
            )

        distinct_statuses = conn.execute(
            sa.text("SELECT DISTINCT status FROM workflow_executions")
        ).fetchall()
        for (raw_status,) in distinct_statuses:
            if raw_status in STATUS_NORMALIZATION_MAP:
                target_status = STATUS_NORMALIZATION_MAP[raw_status]
                if target_status != raw_status:
                    conn.execute(
                        sa.text(
                            "UPDATE workflow_executions SET status = :target_status "
                            "WHERE status = :raw_status"
                        ),
                        {"target_status": target_status, "raw_status": raw_status},
                    )

    # 6. Verify provenance of synthetic 002 revisions (after status normalization)
    if "workflow_revisions" in existing_tables and "workflows" in existing_tables:
        synthetic_revs = conn.execute(
            sa.text(
                "SELECT id, workflow_id, last_execution_id FROM workflow_revisions "
                "WHERE created_by = 'migration' AND change_summary = 'Initial baseline revision backfill'"
            )
        ).fetchall()

        for rev_id, wf_id, last_exec_id in synthetic_revs:
            passing_exec = conn.execute(
                sa.text(
                    "SELECT id FROM workflow_executions "
                    "WHERE workflow_id = :wf_id "
                    "AND (id = :last_exec_id OR revision_id = :rev_id) "
                    "AND (revision_id IS NULL OR revision_id = :rev_id) "
                    "AND status = 'completed' "
                    "LIMIT 1"
                ),
                {"wf_id": wf_id, "last_exec_id": last_exec_id, "rev_id": rev_id},
            ).fetchone()

            if passing_exec:
                continue

            # Not backed by valid completed execution evidence -> never remain verified
            conn.execute(
                sa.text("UPDATE workflow_revisions SET is_verified = 0 WHERE id = :rev_id"),
                {"rev_id": rev_id},
            )

            has_exec_ref = conn.execute(
                sa.text(
                    "SELECT 1 FROM workflow_executions "
                    "WHERE workflow_id = :wf_id AND (id = :last_exec_id OR revision_id = :rev_id) "
                    "LIMIT 1"
                ),
                {"wf_id": wf_id, "last_exec_id": last_exec_id, "rev_id": rev_id},
            ).fetchone()

            has_rec_ref = None
            if "workflow_recoveries" in existing_tables:
                has_rec_ref = conn.execute(
                    sa.text(
                        "SELECT 1 FROM workflow_recoveries WHERE revision_id = :rev_id LIMIT 1"
                    ),
                    {"rev_id": rev_id},
                ).fetchone()

            # Only deactivate & clear active_revision_id when completely unreferenced
            if not has_exec_ref and not has_rec_ref:
                conn.execute(
                    sa.text("UPDATE workflow_revisions SET is_active = 0 WHERE id = :rev_id"),
                    {"rev_id": rev_id},
                )
                conn.execute(
                    sa.text(
                        "UPDATE workflows SET active_revision_id = NULL "
                        "WHERE id = :wf_id AND active_revision_id = :rev_id"
                    ),
                    {"wf_id": wf_id, "rev_id": rev_id},
                )

    # 7. Enforce revision uniqueness & rebuild workflow_executions with missing FKs
    if "workflow_revisions" in existing_tables:
        existing_rev_indexes = {idx["name"] for idx in inspector.get_indexes("workflow_revisions")}
        existing_rev_uqs = inspector.get_unique_constraints("workflow_revisions")
        has_rev_uq = any(
            set(uq.get("column_names", [])) == {"workflow_id", "revision_number"}
            for uq in existing_rev_uqs
        )
        if "ix_revisions_workflow_num" in existing_rev_indexes or not has_rev_uq:
            with op.batch_alter_table("workflow_revisions") as batch_op:
                if "ix_revisions_workflow_num" in existing_rev_indexes:
                    batch_op.drop_index("ix_revisions_workflow_num")
                if not has_rev_uq:
                    batch_op.create_unique_constraint(
                        "uq_workflow_revisions_workflow_num",
                        ["workflow_id", "revision_number"],
                    )

    if "workflow_executions" in existing_tables:
        existing_exec_fks = inspector.get_foreign_keys("workflow_executions")
        has_wf_fk = any(
            fk.get("referred_table") == "workflows"
            and fk.get("constrained_columns") == ["workflow_id"]
            for fk in existing_exec_fks
        )
        has_rev_fk = any(
            fk.get("referred_table") == "workflow_revisions"
            and fk.get("constrained_columns") == ["revision_id"]
            for fk in existing_exec_fks
        )
        existing_exec_indexes = {idx["name"] for idx in inspector.get_indexes("workflow_executions")}
        has_rev_started_idx = "ix_executions_revision_started" in existing_exec_indexes

        if not has_wf_fk or not has_rev_fk:
            with op.batch_alter_table("workflow_executions", recreate="always") as batch_op:
                if not has_wf_fk:
                    batch_op.create_foreign_key(
                        "fk_workflow_executions_workflow_id",
                        "workflows",
                        ["workflow_id"],
                        ["id"],
                        ondelete="CASCADE",
                    )
                if not has_rev_fk:
                    batch_op.create_foreign_key(
                        "fk_workflow_executions_revision_id",
                        "workflow_revisions",
                        ["revision_id"],
                        ["id"],
                        ondelete="SET NULL",
                    )
                if not has_rev_started_idx:
                    batch_op.create_index(
                        "ix_executions_revision_started",
                        ["revision_id", "started_at"],
                        unique=False,
                    )
        elif not has_rev_started_idx:
            op.create_index(
                "ix_executions_revision_started",
                "workflow_executions",
                ["revision_id", "started_at"],
                unique=False,
            )


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = set(inspector.get_table_names())

    if "workflow_revisions" in existing_tables:
        existing_rev_uqs = {uq["name"] for uq in inspector.get_unique_constraints("workflow_revisions")}
        if "uq_workflow_revisions_workflow_num" in existing_rev_uqs:
            with op.batch_alter_table("workflow_revisions") as batch_op:
                batch_op.drop_constraint("uq_workflow_revisions_workflow_num", type_="unique")
                batch_op.create_index(
                    "ix_revisions_workflow_num",
                    ["workflow_id", "revision_number"],
                    unique=False,
                )

    if "workflow_recoveries" in existing_tables:
        rec_cols = {c["name"] for c in inspector.get_columns("workflow_recoveries")}
        if "archived_execution_id" in rec_cols:
            with op.batch_alter_table("workflow_recoveries") as batch_op:
                batch_op.drop_column("archived_execution_id")

    if "orphaned_workflow_recoveries" in existing_tables:
        op.drop_table("orphaned_workflow_recoveries")
    if "orphaned_workflow_executions" in existing_tables:
        op.drop_table("orphaned_workflow_executions")


"""Focused M1 adapter tests for Member 6 durable lifecycle contracts."""

import json
import threading

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.security import VerifiedPrincipal
from app.database.base import Base
from app.models.workflow import WorkflowModel, WorkflowRevisionModel, WorkflowRecoveryModel
from app.schemas.workflow import WorkflowCandidateRevisionCreate, WorkflowCreate, WorkflowExecutionCreate
from app.services.workflow_service import WorkflowService, canonical_graph_digest
from app.services.repair.m1_durable_lifecycle import (
    M1DurableAttempts,
    M1RecoveryRecorder,
    M1DurableLifecycleProvider,
    M1RepairRepository,
    M1RevisionLifecycle,
    M1SnapshotSource,
)
from fastapi import HTTPException
from app.services.repair.recovery_contracts import (
    AttemptReservation,
    AttemptStatus,
    RecoveryAttempt,
    RecoveryResult,
    RecoveryStatus,
    ProposalReference,
    RevisionReference,
    RevisionUpdate,
    RepairOperation,
    WorkflowSnapshot as M6WorkflowSnapshot,
)
from app.services.repair.service import WorkflowSnapshot
from tests.conftest import make_test_principal


def _setup_file_db(tmp_path, name="m6.db"):
    db_file = tmp_path / name
    db_url = f"sqlite:///{db_file.as_posix()}"
    engine = create_engine(db_url, connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SessionFactory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    return engine, SessionFactory


def _create_workflow(SessionFactory, principal):
    with SessionFactory() as db:
        svc = WorkflowService(db)
        wf = svc.create_workflow(
            WorkflowCreate(name="M6 Lifecycle WF", nodes=[{"id": "n1"}], edges=[]),
            creator_id=principal.principal_id,
            principal=principal,
        )
        db.commit()
        return wf.id, wf.active_revision_id


def test_durable_attempt_reservation_persists_and_duplicates_are_handled(tmp_path):
    engine, SessionFactory = _setup_file_db(tmp_path, "attempts.db")
    principal = make_test_principal("owner")
    wf_id, rev_id = _create_workflow(SessionFactory, principal)
    scope = type("Scope", (), {})()
    scope.workflow_id = wf_id
    scope.workflow_revision_id = rev_id
    scope.execution_run_id = "run-1"

    with SessionFactory() as db:
        adapter = M1DurableAttempts(db, principal)
        assert adapter.begin(scope) is AttemptReservation.RESERVED
        assert adapter.begin(scope) is AttemptReservation.CONFLICT
        assert adapter.reserve(scope, 1, limit=2) is AttemptReservation.RESERVED
        assert adapter.reserve(scope, 1, limit=2) is AttemptReservation.CONFLICT
        assert adapter.reserve(scope, 3, limit=2) is AttemptReservation.LIMIT_REACHED
        adapter.finish(
            scope,
            RecoveryResult(
                original_revision=RevisionReference(wf_id, rev_id),
                execution_run_id="run-1",
                status=RecoveryStatus.PROMOTED,
                explanation="done",
            ),
        )
        db.commit()

    with SessionFactory() as db:
        rows = db.query(WorkflowRecoveryModel).filter_by(workflow_id=wf_id).all()
        assert len(rows) >= 2
        assert any(row.status == "promoted" for row in rows)
    engine.dispose()


def test_candidate_revision_persists_across_sessions(tmp_path):
    engine, SessionFactory = _setup_file_db(tmp_path, "candidate.db")
    principal = make_test_principal("owner")
    wf_id, rev_id = _create_workflow(SessionFactory, principal)
    original_digest = None
    with SessionFactory() as db:
        svc = WorkflowService(db)
        original = svc.get_revision(wf_id, rev_id)
        original_digest = original.graph_digest
        original_snapshot = dict(original.snapshot)
        candidate_in = WorkflowCandidateRevisionCreate(
            snapshot=dict(original.snapshot),
            source_revision_id=rev_id,
            expected_graph_digest=original.graph_digest,
        )
        candidate = svc.register_candidate_revision(wf_id, candidate_in, principal=principal)
        db.commit()
        candidate_id = candidate.id
        candidate_baseline = candidate.baseline_id

    with SessionFactory() as db:
        svc = WorkflowService(db)
        restored = svc.get_revision(wf_id, candidate_id)
        assert restored is not None
        assert restored.is_candidate is True
        assert restored.source_revision_id == rev_id
        assert restored.baseline_id == candidate_baseline
        original_after = svc.get_revision(wf_id, rev_id)
        assert original_after.graph_digest == original_digest
        assert original_after.snapshot == original_snapshot
    engine.dispose()


def test_promotion_rejects_unexpected_active_revision(tmp_path):
    engine, SessionFactory = _setup_file_db(tmp_path, "promotion.db")
    principal = make_test_principal("owner")
    wf_id, rev_id = _create_workflow(SessionFactory, principal)

    with SessionFactory() as db:
        svc = WorkflowService(db)
        candidate_in = WorkflowCandidateRevisionCreate(
            snapshot=svc.get_revision(wf_id, rev_id).snapshot,
            source_revision_id=rev_id,
            expected_graph_digest=svc.get_revision(wf_id, rev_id).graph_digest,
        )
        candidate = svc.register_candidate_revision(wf_id, candidate_in, principal=principal)
        execution = svc.create_execution(
            WorkflowExecutionCreate(
                workflow_id=wf_id,
                revision_id=candidate.id,
                status="completed",
                input_payload={"x": 1},
            ),
            workflow_id=wf_id,
            trusted_runner=True,
        )
        db.commit()
        candidate_id = candidate.id

    adapter = None
    with SessionFactory() as db:
        adapter = M1RevisionLifecycle(db, principal)
        snapshot = WorkflowSnapshot(wf_id, candidate_id, json.dumps({}))
        # The adapter reads the real snapshot from the service; use SnapshotSource.
        from app.services.repair.m1_durable_lifecycle import M1SnapshotSource

        source = M1SnapshotSource(db, principal)
        real_snapshot = source.save_snapshot(wf_id, candidate_id)
        assert real_snapshot is not None
        assert adapter.promote_candidate(real_snapshot, expected_revision_id="wrong-revision") is RevisionUpdate.CONFLICT
        assert adapter.promote_candidate(real_snapshot, expected_revision_id=rev_id) is RevisionUpdate.CONFIRMED

    with SessionFactory() as db:
        svc = WorkflowService(db)
        wf = svc.get_workflow(wf_id)
        assert wf.active_revision_id == candidate_id
    engine.dispose()


def test_rollback_respects_authorization(tmp_path):
    engine, SessionFactory = _setup_file_db(tmp_path, "rollback.db")
    owner = make_test_principal("owner")
    intruder = make_test_principal("intruder")
    wf_id, rev_id = _create_workflow(SessionFactory, owner)

    with SessionFactory() as db:
        svc = WorkflowService(db)
        snapshot = M1SnapshotSource(db, owner).save_snapshot(wf_id, rev_id)
        assert snapshot is not None

    owner_snapshot = None
    with SessionFactory() as db:
        owner_snapshot = M1SnapshotSource(db, owner).save_snapshot(wf_id, rev_id)
        assert owner_snapshot is not None

    with SessionFactory() as db:
        unauthorized = M1RevisionLifecycle(db, intruder)
        with pytest.raises(HTTPException):
            unauthorized.restore_snapshot(owner_snapshot, expected_revision_id=rev_id)

    with SessionFactory() as db:
        authorized = M1RevisionLifecycle(db, owner)
        snapshot = M1SnapshotSource(db, owner).save_snapshot(wf_id, rev_id)
        # restore_revision requires a verified target; the initial revision is not
        # verified, so this should not report success.
        assert authorized.restore_snapshot(snapshot, expected_revision_id=rev_id) is not RevisionUpdate.CONFIRMED
    engine.dispose()


def test_recovery_history_survives_reopening_database(tmp_path):
    engine, SessionFactory = _setup_file_db(tmp_path, "history.db")
    principal = make_test_principal("owner")
    wf_id, rev_id = _create_workflow(SessionFactory, principal)
    scope = type("Scope", (), {})()
    scope.workflow_id = wf_id
    scope.workflow_revision_id = rev_id
    scope.execution_run_id = "run-history"

    with SessionFactory() as db:
        adapter = M1DurableAttempts(db, principal)
        assert adapter.begin(scope) is AttemptReservation.RESERVED
        assert adapter.reserve(scope, 1, limit=2) is AttemptReservation.RESERVED
        adapter.finish(
            scope,
            RecoveryResult(
                original_revision=RevisionReference(wf_id, rev_id),
                execution_run_id="run-history",
                status=RecoveryStatus.ROLLED_BACK,
                explanation="rollback",
            ),
        )
        db.commit()

    engine.dispose()
    engine2, SessionFactory2 = _setup_file_db(tmp_path, "history.db")
    # Reopen the same file by recreating engine from same path.
    from sqlalchemy import create_engine as ce

    db_file = tmp_path / "history.db"
    engine3 = ce(f"sqlite:///{db_file.as_posix()}", connect_args={"check_same_thread": False})
    SF3 = sessionmaker(autocommit=False, autoflush=False, bind=engine3)
    with SF3() as db:
        rows = db.query(WorkflowRecoveryModel).filter_by(workflow_id=wf_id).all()
        assert len(rows) >= 2
        assert any(row.status == "rolled_back" for row in rows)
    engine3.dispose()


def test_provider_container_and_repository_snapshot(tmp_path):
    engine, SessionFactory = _setup_file_db(tmp_path, "provider.db")
    principal = make_test_principal("owner")
    wf_id, rev_id = _create_workflow(SessionFactory, principal)

    with SessionFactory() as db:
        provider = M1DurableLifecycleProvider(db, principal)
        snapshot = provider.snapshots.save_snapshot(wf_id, rev_id)
        assert snapshot is not None
        assert provider.repository.save_snapshot(wf_id, rev_id).revision_id == rev_id
        assert provider.lifecycle.find_last_working_snapshot(wf_id) is None
    engine.dispose()


def test_adapters_return_m6_snapshot_contract(tmp_path):
    engine, SessionFactory = _setup_file_db(tmp_path, "snapshot-type.db")
    principal = make_test_principal("owner")
    wf_id, rev_id = _create_workflow(SessionFactory, principal)
    with SessionFactory() as db:
        snapshot_source = M1SnapshotSource(db, principal)
        lifecycle = M1RevisionLifecycle(db, principal)
        snapshot = snapshot_source.save_snapshot(wf_id, rev_id)
        assert isinstance(snapshot, M6WorkflowSnapshot)
        assert lifecycle.find_last_working_snapshot(wf_id) is None
    engine.dispose()


def test_missing_principal_fails_closed(tmp_path):
    engine, SessionFactory = _setup_file_db(tmp_path, "missing-principal.db")
    with SessionFactory() as db:
        with pytest.raises(ValueError):
            M1DurableAttempts(db, None)
        with pytest.raises(ValueError):
            M1SnapshotSource(db, None)
        with pytest.raises(ValueError):
            M1RevisionLifecycle(db, None)
        with pytest.raises(ValueError):
            M1RecoveryRecorder(db, None)
        with pytest.raises(ValueError):
            M1RepairRepository(db, None)
        with pytest.raises(ValueError):
            M1DurableLifecycleProvider(db, None)
    engine.dispose()


def test_unauthorized_principal_is_rejected(tmp_path):
    engine, SessionFactory = _setup_file_db(tmp_path, "unauthorized.db")
    owner = make_test_principal("owner")
    intruder = make_test_principal("intruder")
    wf_id, rev_id = _create_workflow(SessionFactory, owner)
    with SessionFactory() as db:
        intruder_source = M1SnapshotSource(db, intruder)
        with pytest.raises(HTTPException) as exc:
            intruder_source.save_snapshot(wf_id, rev_id)
        assert exc.value.status_code == 403
    engine.dispose()


def test_authorized_principal_can_read_snapshot(tmp_path):
    engine, SessionFactory = _setup_file_db(tmp_path, "authorized.db")
    owner = make_test_principal("owner")
    wf_id, rev_id = _create_workflow(SessionFactory, owner)
    with SessionFactory() as db:
        owner_source = M1SnapshotSource(db, owner)
        snapshot = owner_source.save_snapshot(wf_id, rev_id)
        assert isinstance(snapshot, M6WorkflowSnapshot)
        assert snapshot.workflow_id == wf_id
        assert snapshot.revision_id == rev_id
    engine.dispose()


def test_transaction_ownership_is_not_committed_by_adapter(tmp_path):
    engine, SessionFactory = _setup_file_db(tmp_path, "transaction.db")
    principal = make_test_principal("owner")
    wf_id, rev_id = _create_workflow(SessionFactory, principal)
    scope = type("Scope", (), {})()
    scope.workflow_id = wf_id
    scope.workflow_revision_id = rev_id
    scope.execution_run_id = "run-transaction"

    from app.models.workflow import WorkflowRecoveryModel

    with SessionFactory() as db:
        pending = WorkflowRecoveryModel(
            workflow_id=wf_id,
            revision_id=rev_id,
            attempt_number=999,
            status="pending",
            idempotency_key=f"{wf_id}:{rev_id}:pending",
            error_context={"marker": "pending"},
        )
        db.add(pending)

        adapter = M1DurableAttempts(db, principal)
        assert adapter.begin(scope) is AttemptReservation.RESERVED

        assert pending in db.new
        with SessionFactory() as verification_db:
            assert (
                verification_db.query(WorkflowRecoveryModel)
                .filter_by(idempotency_key=f"{wf_id}:{rev_id}:pending")
                .first()
                is None
            )
            assert (
                verification_db.query(WorkflowRecoveryModel)
                .filter_by(idempotency_key=f"{wf_id}:{rev_id}:run-transaction")
                .first()
                is not None
            )

        db.commit()
    engine.dispose()


def test_adapter_failure_does_not_rollback_unrelated_pending_change(tmp_path):
    engine, SessionFactory = _setup_file_db(tmp_path, "failure-transaction.db")
    principal = make_test_principal("owner")
    wf_id, rev_id = _create_workflow(SessionFactory, principal)

    from app.models.workflow import WorkflowRecoveryModel

    bad_scope = type("Scope", (), {})()
    bad_scope.workflow_id = wf_id
    bad_scope.workflow_revision_id = "missing-revision"
    bad_scope.execution_run_id = "run-bad"

    with SessionFactory() as db:
        pending = WorkflowRecoveryModel(
            workflow_id=wf_id,
            revision_id=rev_id,
            attempt_number=777,
            status="pending",
            idempotency_key=f"{wf_id}:{rev_id}:pending-failure",
            error_context={"marker": "pending"},
        )
        db.add(pending)

        adapter = M1DurableAttempts(db, principal)
        assert adapter.begin(bad_scope) is AttemptReservation.UNAVAILABLE
        assert pending in db.new
        db.commit()
    engine.dispose()


def test_concurrent_begin_same_scope_creates_one_reservation(tmp_path):
    engine, SessionFactory = _setup_file_db(tmp_path, "concurrent-begin.db")
    principal = make_test_principal("owner")
    wf_id, rev_id = _create_workflow(SessionFactory, principal)
    scope = type("Scope", (), {})()
    scope.workflow_id = wf_id
    scope.workflow_revision_id = rev_id
    scope.execution_run_id = "run-concurrent-begin"

    results = []

    def worker():
        with SessionFactory() as db:
            adapter = M1DurableAttempts(db, principal)
            results.append(adapter.begin(scope))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert results.count(AttemptReservation.RESERVED) == 1
    assert results.count(AttemptReservation.CONFLICT) == 7

    with SessionFactory() as db:
        rows = (
            db.query(WorkflowRecoveryModel)
            .filter(WorkflowRecoveryModel.workflow_id == wf_id)
            .all()
        )
        matching = [row for row in rows if row.idempotency_key == f"{wf_id}:{rev_id}:run-concurrent-begin"]
        assert len(matching) == 1
    engine.dispose()


def test_concurrent_reservation_cannot_exceed_limit(tmp_path):
    engine, SessionFactory = _setup_file_db(tmp_path, "concurrent-limit.db")
    principal = make_test_principal("owner")
    wf_id, rev_id = _create_workflow(SessionFactory, principal)
    scope = type("Scope", (), {})()
    scope.workflow_id = wf_id
    scope.workflow_revision_id = rev_id
    scope.execution_run_id = "run-concurrent-limit"

    with SessionFactory() as db:
        adapter = M1DurableAttempts(db, principal)
        assert adapter.begin(scope) is AttemptReservation.RESERVED
        assert adapter.reserve(scope, 1, limit=1) is AttemptReservation.RESERVED
        db.commit()

    results = []

    def worker():
        with SessionFactory() as db:
            adapter = M1DurableAttempts(db, principal)
            results.append(adapter.reserve(scope, 2, limit=1))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert all(result is AttemptReservation.LIMIT_REACHED for result in results)

    with SessionFactory() as db:
        rows = (
            db.query(WorkflowRecoveryModel)
            .filter(WorkflowRecoveryModel.workflow_id == wf_id)
            .all()
        )
        attempt_rows = [row for row in rows if row.attempt_number == 2]
        assert len(attempt_rows) == 0
    engine.dispose()


def test_concurrent_duplicate_reservation_returns_conflict(tmp_path):
    engine, SessionFactory = _setup_file_db(tmp_path, "concurrent-duplicate.db")
    principal = make_test_principal("owner")
    wf_id, rev_id = _create_workflow(SessionFactory, principal)
    scope = type("Scope", (), {})()
    scope.workflow_id = wf_id
    scope.workflow_revision_id = rev_id
    scope.execution_run_id = "run-concurrent-duplicate"

    with SessionFactory() as db:
        adapter = M1DurableAttempts(db, principal)
        assert adapter.begin(scope) is AttemptReservation.RESERVED
        db.commit()

    results = []

    def worker():
        with SessionFactory() as db:
            adapter = M1DurableAttempts(db, principal)
            results.append(adapter.reserve(scope, 1, limit=5))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert results.count(AttemptReservation.RESERVED) == 1
    assert results.count(AttemptReservation.CONFLICT) == 7
    engine.dispose()


def test_finish_preserves_previous_attempt_statuses(tmp_path):
    engine, SessionFactory = _setup_file_db(tmp_path, "finish-preserve.db")
    principal = make_test_principal("owner")
    wf_id, rev_id = _create_workflow(SessionFactory, principal)
    scope = type("Scope", (), {})()
    scope.workflow_id = wf_id
    scope.workflow_revision_id = rev_id
    scope.execution_run_id = "run-finish-preserve"

    with SessionFactory() as db:
        adapter = M1DurableAttempts(db, principal)
        assert adapter.begin(scope) is AttemptReservation.RESERVED
        assert adapter.reserve(scope, 1, limit=2) is AttemptReservation.RESERVED
        db.commit()

    with SessionFactory() as db:
        before_rows = (
            db.query(WorkflowRecoveryModel)
            .filter(WorkflowRecoveryModel.workflow_id == wf_id)
            .all()
        )
        attempt_before = [row for row in before_rows if row.attempt_number == 1][0]
        assert attempt_before.status == "reserved"

    with SessionFactory() as db:
        adapter = M1DurableAttempts(db, principal)
        adapter.finish(
            scope,
            RecoveryResult(
                original_revision=RevisionReference(wf_id, rev_id),
                execution_run_id="run-finish-preserve",
                status=RecoveryStatus.PROMOTED,
                explanation="done",
            ),
        )
        db.commit()

    with SessionFactory() as db:
        after_rows = (
            db.query(WorkflowRecoveryModel)
            .filter(WorkflowRecoveryModel.workflow_id == wf_id)
            .all()
        )
        attempt_after = [row for row in after_rows if row.attempt_number == 1][0]
        claim_after = [row for row in after_rows if row.attempt_number == 0][0]
        assert attempt_after.status == "reserved"
        assert claim_after.status == "promoted"
    engine.dispose()


def test_recovery_recorder_duplicate_attempt_and_outcome_are_idempotent(tmp_path):
    engine, SessionFactory = _setup_file_db(tmp_path, "recorder.db")
    principal = make_test_principal("owner")
    wf_id, rev_id = _create_workflow(SessionFactory, principal)
    original = RevisionReference(wf_id, rev_id)
    attempt = RecoveryAttempt(
        number=1,
        proposal=ProposalReference(
            node_id="n1",
            field_name="value",
            operation=RepairOperation.SET_CONFIGURATION_FIELD,
            source_revision_id=rev_id,
        ),
        status=AttemptStatus.STARTED,
    )

    with SessionFactory() as db:
        recorder = M1RecoveryRecorder(db, principal)
        recorder.record_attempt(original, "run-recorder", attempt)
        recorder.record_attempt(original, "run-recorder", attempt)
        db.commit()

    with SessionFactory() as db:
        rows = (
            db.query(WorkflowRecoveryModel)
            .filter(WorkflowRecoveryModel.workflow_id == wf_id)
            .all()
        )
        attempt_rows = [row for row in rows if row.attempt_number == 1]
        assert len(attempt_rows) == 1

    result = RecoveryResult(
        original_revision=original,
        execution_run_id="run-recorder",
        status=RecoveryStatus.PROMOTED,
        explanation="done",
    )
    with SessionFactory() as db:
        recorder = M1RecoveryRecorder(db, principal)
        recorder.record_outcome(result)
        recorder.record_outcome(result)
        db.commit()

    with SessionFactory() as db:
        rows = (
            db.query(WorkflowRecoveryModel)
            .filter(WorkflowRecoveryModel.workflow_id == wf_id)
            .all()
        )
        outcome_rows = [row for row in rows if row.idempotency_key.endswith(":outcome")]
        assert len(outcome_rows) == 1
    engine.dispose()


def test_repair_repository_missing_revision_and_failed_restore(tmp_path):
    engine, SessionFactory = _setup_file_db(tmp_path, "repository.db")
    owner = make_test_principal("owner")
    intruder = make_test_principal("intruder")
    wf_id, rev_id = _create_workflow(SessionFactory, owner)

    with SessionFactory() as db:
        repository = M1RepairRepository(db, owner)
        with pytest.raises(ValueError):
            repository.save_snapshot(wf_id, "missing-revision")
        assert repository.find_last_working_snapshot(wf_id) is None

    with SessionFactory() as db:
        intruder_repository = M1RepairRepository(db, intruder)
        with pytest.raises(HTTPException):
            intruder_repository.save_snapshot(wf_id, rev_id)

    owner_snapshot = None
    with SessionFactory() as db:
        owner_repository = M1RepairRepository(db, owner)
        owner_snapshot = owner_repository.save_snapshot(wf_id, rev_id)
        assert owner_snapshot is not None
        assert owner_repository.restore_snapshot(owner_snapshot, expected_revision_id="wrong-active") is False
    engine.dispose()


def test_repair_repository_preserves_baseline_association(tmp_path):
    engine, SessionFactory = _setup_file_db(tmp_path, "repository-baseline.db")
    owner = make_test_principal("owner")
    wf_id, rev_id = _create_workflow(SessionFactory, owner)

    with SessionFactory() as db:
        svc = WorkflowService(db)
        original = svc.get_revision(wf_id, rev_id)
        candidate_in = WorkflowCandidateRevisionCreate(
            snapshot=dict(original.snapshot),
            source_revision_id=rev_id,
            expected_graph_digest=original.graph_digest,
        )
        candidate = svc.register_candidate_revision(wf_id, candidate_in, principal=owner)
        db.commit()
        candidate_id = candidate.id
        assert candidate.baseline_id == original.baseline_id

    with SessionFactory() as db:
        repository = M1RepairRepository(db, owner)
        snapshot = repository.save_snapshot(wf_id, candidate_id)
        assert snapshot is not None
        assert snapshot.revision_id == candidate_id
        revision = WorkflowService(db).get_revision(wf_id, candidate_id)
        assert revision.baseline_id == candidate.baseline_id
    engine.dispose()


def test_unrelated_integrity_failure_is_unavailable_not_conflict(tmp_path, monkeypatch):
    engine, SessionFactory = _setup_file_db(tmp_path, "unrelated-integrity.db")
    principal = make_test_principal("owner")
    wf_id, rev_id = _create_workflow(SessionFactory, principal)
    scope = type("Scope", (), {})()
    scope.workflow_id = wf_id
    scope.workflow_revision_id = rev_id
    scope.execution_run_id = "run-unrelated"

    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.orm import Session

    original_add = Session.add

    def failing_add(self, instance):
        raise IntegrityError("INSERT", {}, Exception("FOREIGN KEY constraint failed"))

    monkeypatch.setattr(Session, "add", failing_add)
    try:
        with SessionFactory() as db:
            adapter = M1DurableAttempts(db, principal)
            assert adapter.begin(scope) is AttemptReservation.UNAVAILABLE
    finally:
        monkeypatch.setattr(Session, "add", original_add)
    engine.dispose()


def test_recovery_recorder_conflicting_repeated_call_does_not_overwrite(tmp_path):
    engine, SessionFactory = _setup_file_db(tmp_path, "recorder-conflict.db")
    principal = make_test_principal("owner")
    wf_id, rev_id = _create_workflow(SessionFactory, principal)
    original = RevisionReference(wf_id, rev_id)
    first = RecoveryAttempt(
        number=1,
        proposal=ProposalReference(
            node_id="n1",
            field_name="value",
            operation=RepairOperation.SET_CONFIGURATION_FIELD,
            source_revision_id=rev_id,
        ),
        status=AttemptStatus.STARTED,
    )
    conflicting = RecoveryAttempt(
        number=1,
        proposal=first.proposal,
        status=AttemptStatus.VERIFIED,
    )

    with SessionFactory() as db:
        recorder = M1RecoveryRecorder(db, principal)
        recorder.record_attempt(original, "run-conflict", first)
        recorder.record_attempt(original, "run-conflict", conflicting)
        db.commit()

    with SessionFactory() as db:
        rows = (
            db.query(WorkflowRecoveryModel)
            .filter(WorkflowRecoveryModel.workflow_id == wf_id)
            .all()
        )
        attempt_rows = [row for row in rows if row.attempt_number == 1]
        assert len(attempt_rows) == 1
        assert attempt_rows[0].status == "started"
    engine.dispose()

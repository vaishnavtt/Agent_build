"""Tests for Member 1 durable recovery persistence adapters, verification binding, and atomic promotion."""

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from alembic import command
from alembic.config import Config
from fastapi import HTTPException
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from app.database.base import Base
from app.models.workflow import WorkflowModel, WorkflowRecoveryModel
from app.schemas import repair as repair_schemas
from app.schemas.repair import (
    CandidateExecution,
    VerificationResult,
    VerificationStatus,
)
from app.schemas.workflow import (
    ExecutionClaimRequest,
    WorkflowCandidateRevisionCreate,
    WorkflowCreate,
    WorkflowExecutionCreate,
    WorkflowExecutionUpdate,
)
from app.services.recovery_persistence import (
    M1DurableAttempts,
    M1HistorySource,
    M1RecoveryRecorder,
    M1RevisionLifecycle,
)
from app.services.repair.history import project
from app.services.repair.recovery_contracts import (
    AttemptReservation,
    AttemptStatus,
    ProposalReference,
    RecoveryAttempt,
    RecoveryScope,
    RevisionReference,
    RevisionUpdate,
)
from app.services.workflow_service import (
    RevisionEligibilityError,
    WorkflowService,
    canonical_graph_digest,
)
from tests.conftest import make_test_principal


def _setup_file_db(tmp_path, name: str = "recovery.db"):
    db_file = tmp_path / name
    db_url = f"sqlite:///{db_file.as_posix()}"
    engine = create_engine(db_url, connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SessionFactory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    return db_url, engine, SessionFactory


def _seed_failed_scope_and_candidate(SessionFactory, owner_id: str):
    with SessionFactory() as db:
        svc = WorkflowService(db)
        wf = svc.create_workflow(
            WorkflowCreate(name="Recovery WF", nodes=[{"id": "n1", "type": "Input"}], edges=[]),
            creator_id=owner_id,
        )
        orig_rev_id = wf.active_revision_id

        # Register an authoritative baseline so recovery verification has a
        # requirements baseline reference backed by the database, not the blob.
        from app.services.requirement_baseline_service import RequirementBaselineService as _RBS
        from tests.conftest import make_test_principal as _mtp
        principal = _mtp(owner_id.split("|")[-1] if "|" in owner_id else owner_id)
        # derive_principal_id may produce a different string; use the owner_id directly
        baseline_svc = _RBS(db)
        baseline_model = baseline_svc.save_immutable_baseline(
            original_text="Recovery WF must handle node errors",
            project_objective="Node error recovery",
            clarification_answers={},
            requirements={},
            acceptance_criteria=[{"id": "AC1", "criterion_id": "AC1", "criteria": "workflow recovers"}],
            edge_cases=[],
            test_scenarios=[],
            plan_snapshot={},
        )
        baseline_svc.bind_workflow_revision(
            baseline_model.baseline_id,
            wf.id,
            orig_rev_id,
            expected_digest=baseline_model.baseline_digest,
        )
        orig_rev = svc.get_revision(wf.id, orig_rev_id)
        orig_rev.requirements_baseline = {
            "baseline_id": baseline_model.baseline_id,
            "baseline_digest": baseline_model.baseline_digest,
        }
        orig_rev.baseline_id = baseline_model.baseline_id
        orig_rev.baseline_digest = baseline_model.baseline_digest
        db.commit()

        failed_exec = svc.create_execution(
            WorkflowExecutionCreate(
                workflow_id=wf.id,
                revision_id=orig_rev_id,
                status="FAILED",
                error_code="NODE_ERR",
                failed_node_id="n1",
            ),
            trusted_runner=True,
        )

        cand_snap = {
            "schemaVersion": "1.0.0",
            "metadata": {"id": wf.id, "name": "Recovery WF"},
            "nodes": [{"id": "n1", "type": "Input"}, {"id": "n2", "type": "Output"}],
            "edges": [{"id": "e1", "source": "n1", "target": "n2"}],
            "configuration": {},
        }
        cand_rev = svc.register_candidate_revision(
            wf.id,
            WorkflowCandidateRevisionCreate(
                snapshot=cand_snap,
                expected_graph_digest=canonical_graph_digest(cand_snap),
                source_revision_id=orig_rev_id,
            ),
            creator_id=owner_id,
        )

        claim = svc.claim_execution(
            wf.id,
            ExecutionClaimRequest(
                idempotency_key=f"cand-run-{cand_rev.id}",
                revision_id=cand_rev.id,
                input_payload={"x": 1},
            ),
        )
        cand_exec = svc.update_execution(
            claim.execution_id,
            WorkflowExecutionUpdate(status="COMPLETED", output_result={"ok": True}),
        )
        return wf.id, orig_rev_id, failed_exec.id, cand_rev.id, cand_rev.graph_digest, cand_exec.id


def _scope(wf_id: str, rev_id: str, exec_id: str) -> RecoveryScope:
    return RecoveryScope(
        workflow_id=wf_id,
        workflow_revision_id=rev_id,
        execution_run_id=exec_id,
    )


def test_durable_recovery_reservation_concurrency_and_idempotency(tmp_path):
    """Verify begin/reserve atomicity, concurrent attempt numbering, limit enforcement, and idempotency."""
    _url, engine, SessionFactory = _setup_file_db(tmp_path, "reserve.db")
    owner = make_test_principal("rec-owner")
    wf_id, orig_rev_id, failed_exec_id, *_ = _seed_failed_scope_and_candidate(
        SessionFactory, owner.principal_id
    )
    scope = _scope(wf_id, orig_rev_id, failed_exec_id)

    attempts = M1DurableAttempts(SessionFactory, principal=owner)
    assert attempts.begin(scope) is AttemptReservation.RESERVED
    # Duplicate begin for the same scope conflicts (idempotent replay is denied a second claim).
    assert attempts.begin(scope) is AttemptReservation.CONFLICT

    # Concurrent attempt-1 reservations: exactly one worker wins under the unique constraint.
    def _race_reserve(_idx: int):
        return M1DurableAttempts(SessionFactory, principal=owner).reserve(scope, 1, limit=2)

    with ThreadPoolExecutor(max_workers=4) as pool:
        outcomes = list(pool.map(_race_reserve, range(4)))
    assert outcomes.count(AttemptReservation.RESERVED) == 1
    assert outcomes.count(AttemptReservation.CONFLICT) == 3

    # Attempt 2 succeeds; a duplicate attempt-2 reservation conflicts; attempt 3 hits the hard cap.
    assert attempts.reserve(scope, 2, limit=2) is AttemptReservation.RESERVED
    assert attempts.reserve(scope, 2, limit=2) is AttemptReservation.CONFLICT
    assert attempts.reserve(scope, 3, limit=2) is AttemptReservation.LIMIT_REACHED

    # A reservation without a durable scope claim is denied.
    other_scope = _scope(wf_id, orig_rev_id, "00000000-0000-0000-0000-000000000000")
    assert attempts.reserve(other_scope, 1, limit=2) is AttemptReservation.UNAVAILABLE
    engine.dispose()


def test_verification_persistence_restart_readback_and_evidence_validation(tmp_path):
    """Verify 8-point validation, restart readback, cross-user denial, and rejection of invalid evidence."""
    db_url, engine, SessionFactory = _setup_file_db(tmp_path, "verify_bind.db")
    owner = make_test_principal("rec-owner")
    other = make_test_principal("other-user")
    wf_id, orig_rev_id, failed_exec_id, cand_rev_id, cand_digest, cand_exec_id = (
        _seed_failed_scope_and_candidate(SessionFactory, owner.principal_id)
    )
    scope = _scope(wf_id, orig_rev_id, failed_exec_id)

    attempts = M1DurableAttempts(SessionFactory, principal=owner)
    assert attempts.begin(scope) is AttemptReservation.RESERVED
    assert attempts.reserve(scope, 1, limit=2) is AttemptReservation.RESERVED

    with SessionFactory() as db:
        svc = WorkflowService(db)
        rec_row = (
            db.query(WorkflowRecoveryModel)
            .filter_by(workflow_id=wf_id, attempt_number=1)
            .one()
        )
        rec_id = rec_row.id

        # Untrusted execution receipt rejected
        untrusted_exec = svc.create_execution(
            WorkflowExecutionCreate(
                workflow_id=wf_id,
                revision_id=cand_rev_id,
                status="COMPLETED",
            ),
            trusted_runner=False,
        )
        with pytest.raises(RevisionEligibilityError):
            svc.record_recovery_verification(
                rec_id,
                workflow_id=wf_id,
                original_revision_id=orig_rev_id,
                candidate_revision_id=cand_rev_id,
                candidate_execution_id=untrusted_exec.id,
                verification_status="passed",
                trusted_service=True,
            )

        # Wrong graph digest rejected
        with pytest.raises(RevisionEligibilityError):
            svc.record_recovery_verification(
                rec_id,
                workflow_id=wf_id,
                original_revision_id=orig_rev_id,
                candidate_revision_id=cand_rev_id,
                candidate_execution_id=cand_exec_id,
                verification_status="passed",
                expected_graph_digest="0" * 64,
                trusted_service=True,
            )

        # Wrong candidate revision (original revision passed as the candidate) rejected
        with pytest.raises(RevisionEligibilityError):
            svc.record_recovery_verification(
                rec_id,
                workflow_id=wf_id,
                original_revision_id=orig_rev_id,
                candidate_revision_id=orig_rev_id,
                candidate_execution_id=cand_exec_id,
                verification_status="passed",
                trusted_service=True,
            )

        # Wrong execution ID (belongs to the original revision, not the candidate) rejected
        with pytest.raises(RevisionEligibilityError):
            svc.record_recovery_verification(
                rec_id,
                workflow_id=wf_id,
                original_revision_id=orig_rev_id,
                candidate_revision_id=cand_rev_id,
                candidate_execution_id=failed_exec_id,
                verification_status="passed",
                trusted_service=True,
            )

        # A failed verification never becomes passing and cannot authorize promotion.
        svc.record_recovery_verification(
            rec_id,
            workflow_id=wf_id,
            original_revision_id=orig_rev_id,
            candidate_revision_id=cand_rev_id,
            candidate_execution_id=cand_exec_id,
            verification_status="failed",
            verification_payload={"status": "failed"},
            trusted_service=True,
        )
        with pytest.raises(RevisionEligibilityError):
            svc.promote_revision(
                wf_id,
                cand_rev_id,
                expected_active_revision_id=orig_rev_id,
                execution_id=cand_exec_id,
            )

        # Valid verification succeeds and binds the exact candidate evidence.
        verified = svc.record_recovery_verification(
            rec_id,
            workflow_id=wf_id,
            original_revision_id=orig_rev_id,
            candidate_revision_id=cand_rev_id,
            candidate_execution_id=cand_exec_id,
            verification_status="passed",
            expected_graph_digest=cand_digest,
            verification_payload={"status": "passed", "tests": ["c1"]},
            trusted_service=True,
        )
        assert verified.verification_status == "passed"
        assert verified.status == "verified_pending_promotion"
        assert verified.candidate_graph_digest == cand_digest
        assert verified.requirements_baseline_ref is not None
    engine.dispose()

    # Restart simulation: a fresh engine and session must read the durable binding back.
    eng2 = create_engine(db_url, connect_args={"check_same_thread": False})
    Session2 = sessionmaker(autocommit=False, autoflush=False, bind=eng2)
    history = M1HistorySource(Session2, principal_resolver=lambda _request: owner)

    page = history.read(object(), scope, 0, 10)
    assert page is not None and page.scope == scope
    assert len(page.records) == 1
    entry = project(page.records[0], scope)
    assert entry.status == "verified_pending_promotion"
    assert entry.attempts[-1].status == AttemptStatus.VERIFIED
    assert entry.attempts[-1].candidate is not None
    assert entry.attempts[-1].candidate.revision_id == cand_rev_id
    assert entry.attempts[-1].verification_status == VerificationStatus.PASSED
    assert entry.attempts[-1].verification is not None
    assert entry.attempts[-1].verification.execution.run_id == cand_exec_id

    with Session2() as db:
        row = (
            db.query(WorkflowRecoveryModel)
            .filter_by(workflow_id=wf_id, attempt_number=1)
            .one()
        )
        assert row.candidate_revision_id == cand_rev_id
        assert row.candidate_graph_digest == cand_digest
        assert row.candidate_execution_id == cand_exec_id
        assert row.verification_status == "passed"
        assert row.requirements_baseline_ref is not None
        assert "baseline_id" in row.requirements_baseline_ref
        assert row.verified_at is not None

    # Cross-user recovery history read is denied.
    denied = M1HistorySource(Session2, principal_resolver=lambda _request: other)
    with pytest.raises(PermissionError):
        denied.read(object(), scope, 0, 10)
    eng2.dispose()


def test_atomic_candidate_promotion_wrong_candidate_and_concurrent_conflict(tmp_path):
    """Verify candidate promotion requires its own verification, updates recovery atomically, and rejects races."""
    _url, engine, SessionFactory = _setup_file_db(tmp_path, "promote_gate.db")
    owner = make_test_principal("rec-owner")
    wf_id, orig_rev_id, failed_exec_id, cand1_id, cand1_digest, cand1_exec_id = (
        _seed_failed_scope_and_candidate(SessionFactory, owner.principal_id)
    )
    scope = _scope(wf_id, orig_rev_id, failed_exec_id)

    with SessionFactory() as db:
        svc = WorkflowService(db)
        # Register a second candidate (cand2) with passing execution but NO verification.
        cand2_snap = {
            "schemaVersion": "1.0.0",
            "metadata": {"id": wf_id, "name": "Recovery WF"},
            "nodes": [{"id": "n1", "type": "Input"}],
            "edges": [],
            "configuration": {},
        }
        cand2_rev = svc.register_candidate_revision(
            wf_id,
            WorkflowCandidateRevisionCreate(
                snapshot=cand2_snap,
                expected_graph_digest=canonical_graph_digest(cand2_snap),
                source_revision_id=orig_rev_id,
            ),
            creator_id=owner.principal_id,
        )
        cand2_exec = svc.create_execution(
            WorkflowExecutionCreate(
                workflow_id=wf_id,
                revision_id=cand2_rev.id,
                status="COMPLETED",
            ),
            trusted_runner=True,
        )
        cand2_id = cand2_rev.id
        cand2_exec_id = cand2_exec.id

        # Missing verification for cand1 -> rejected before any active-revision change.
        with pytest.raises(RevisionEligibilityError):
            svc.promote_revision(
                wf_id,
                cand1_id,
                expected_active_revision_id=orig_rev_id,
                execution_id=cand1_exec_id,
            )

    attempts = M1DurableAttempts(SessionFactory, principal=owner)
    attempts.begin(scope)
    attempts.reserve(scope, 1, limit=2)

    # Durable completion through the exact Member 6 contract objects.
    proposal = ProposalReference(
        node_id="n1",
        field_name="systemPrompt",
        operation="set_configuration_field",
        source_revision_id=orig_rev_id,
    )
    proof = VerificationResult(
        candidate_revision_id=cand1_id,
        structural_validation=VerificationStatus.PASSED,
        required_failed_test_ids=("t1",),
        required_regression_test_ids=("t2",),
        execution=CandidateExecution(run_id=cand1_exec_id, status=VerificationStatus.PASSED),
        failed_test_reruns=(repair_schemas.TestVerification(test_id="t1", status=VerificationStatus.PASSED),),
        regression_test_reruns=(repair_schemas.TestVerification(test_id="t2", status=VerificationStatus.PASSED),),
    )
    recorder = M1RecoveryRecorder(SessionFactory)
    recorder.record_attempt(
        RevisionReference(workflow_id=wf_id, revision_id=orig_rev_id),
        failed_exec_id,
        RecoveryAttempt(
            number=1,
            proposal=proposal,
            status=AttemptStatus.VERIFIED,
            candidate=RevisionReference(workflow_id=wf_id, revision_id=cand1_id),
            verification=proof,
            explanation="verified",
        ),
    )
    recorder.record_outcome(
        SimpleNamespace(
            original_revision=SimpleNamespace(workflow_id=wf_id, revision_id=orig_rev_id),
            execution_run_id=failed_exec_id,
            status="verified_pending_promotion",
            restored_revision=None,
        )
    )

    attempts.finish(
        scope,
        SimpleNamespace(
            original_revision=SimpleNamespace(workflow_id=wf_id, revision_id=orig_rev_id),
            execution_run_id=failed_exec_id,
            status="verified_pending_promotion",
            attempts=(
                SimpleNamespace(
                    number=1,
                    status="verified",
                    proposal=proposal,
                    candidate=SimpleNamespace(workflow_id=wf_id, revision_id=cand1_id),
                    verification=proof,
                ),
            ),
            restored_revision=None,
        ),
    )

    # The persisted verification for cand1 cannot authorize cand2.
    with SessionFactory() as db:
        with pytest.raises(RevisionEligibilityError):
            WorkflowService(db).promote_revision(
                wf_id,
                cand2_id,
                expected_active_revision_id=orig_rev_id,
                execution_id=cand2_exec_id,
            )

    # Concurrent promotion race via the Member 6 lifecycle adapter: one CONFIRMED, one CONFLICT.
    lifecycle = M1RevisionLifecycle(SessionFactory)
    cand_ref = SimpleNamespace(workflow_id=wf_id, revision_id=cand1_id)

    def _race_promote(_idx: int):
        return lifecycle.promote_candidate(cand_ref, expected_revision_id=orig_rev_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(_race_promote, range(2)))
    assert results.count(RevisionUpdate.CONFIRMED) == 1
    assert results.count(RevisionUpdate.CONFLICT) == 1

    # The workflow active revision and the recovery lifecycle updated atomically.
    with SessionFactory() as db:
        wf_row = db.query(WorkflowModel).filter_by(id=wf_id).one()
        rec_row = (
            db.query(WorkflowRecoveryModel)
            .filter_by(workflow_id=wf_id, attempt_number=1)
            .one()
        )
        assert wf_row.active_revision_id == cand1_id
        assert rec_row.status == "promoted"
        assert rec_row.promoted_at is not None
        assert rec_row.candidate_revision_id == cand1_id
        assert rec_row.candidate_graph_digest == cand1_digest
        assert rec_row.candidate_execution_id == cand1_exec_id

    # Authorized restart-safe readback projects the promoted outcome through Member 6 validation.
    history = M1HistorySource(SessionFactory, principal_resolver=lambda _request: owner)
    page = history.read(object(), scope, 0, 10)
    assert page is not None and len(page.records) == 1
    entry = project(page.records[0], scope)
    assert entry.status == "promoted"
    assert entry.promotion == RevisionUpdate.CONFIRMED
    assert entry.attempts[-1].candidate.revision_id == cand1_id
    assert entry.attempts[-1].verification_status == VerificationStatus.PASSED

    # Cross-workflow lifecycle misuse stays denied (unknown workflow fails closed).
    assert (
        lifecycle.promote_candidate(
            SimpleNamespace(workflow_id="00000000-0000-0000-0000-000000000000", revision_id=cand1_id),
            expected_revision_id=orig_rev_id,
        )
        is RevisionUpdate.FAILED
    )
    engine.dispose()


def test_recovery_lifecycle_snapshot_helpers(tmp_path):
    """Verify last-working snapshot readback and restore stay bound to the exact workflow revision."""
    _url, engine, SessionFactory = _setup_file_db(tmp_path, "lifecycle.db")
    owner = make_test_principal("rec-owner")
    wf_id, orig_rev_id, failed_exec_id, cand1_id, *_ = _seed_failed_scope_and_candidate(
        SessionFactory, owner.principal_id
    )
    lifecycle = M1RevisionLifecycle(SessionFactory)

    snapshot = lifecycle.find_last_working_snapshot(wf_id)
    assert snapshot is None  # No verified revision exists yet.

    # A distinct restored target revision is required for projected rollback history.
    with SessionFactory() as db:
        svc = WorkflowService(db)
        restore_snap = {
            "schemaVersion": "1.0.0",
            "metadata": {"id": wf_id, "name": "Recovery WF"},
            "nodes": [{"id": "n9", "type": "Input"}],
            "edges": [],
            "configuration": {},
        }
        restore_rev = svc.register_candidate_revision(
            wf_id,
            WorkflowCandidateRevisionCreate(
                snapshot=restore_snap,
                expected_graph_digest=canonical_graph_digest(restore_snap),
                source_revision_id=orig_rev_id,
            ),
            creator_id=owner.principal_id,
        )
        restored_rev_id = restore_rev.id

    scope = _scope(wf_id, orig_rev_id, failed_exec_id)
    attempts = M1DurableAttempts(SessionFactory, principal=owner)
    attempts.begin(scope)
    attempts.reserve(scope, 1, limit=2)
    recorder = M1RecoveryRecorder(SessionFactory)
    recorder.record_attempt(
        RevisionReference(workflow_id=wf_id, revision_id=orig_rev_id),
        failed_exec_id,
        RecoveryAttempt(
            number=1,
            proposal=ProposalReference(
                node_id="n1",
                field_name="systemPrompt",
                operation="set_configuration_field",
                source_revision_id=orig_rev_id,
            ),
            status=AttemptStatus.VERIFICATION_FAILED,
            candidate=RevisionReference(workflow_id=wf_id, revision_id=cand1_id),
            verification=VerificationResult(
                candidate_revision_id=cand1_id,
                structural_validation=VerificationStatus.FAILED,
                required_failed_test_ids=("t1",),
                required_regression_test_ids=(),
            ),
            explanation="failed",
        ),
    )
    attempts.finish(
        scope,
        SimpleNamespace(
            original_revision=SimpleNamespace(workflow_id=wf_id, revision_id=orig_rev_id),
            execution_run_id=failed_exec_id,
            status="rolled_back",
            attempts=(
                SimpleNamespace(
                    number=1,
                    status="verification_failed",
                    proposal=SimpleNamespace(),
                    candidate=SimpleNamespace(workflow_id=wf_id, revision_id=cand1_id),
                    verification=SimpleNamespace(status="failed"),
                ),
            ),
            restored_revision=SimpleNamespace(workflow_id=wf_id, revision_id=restored_rev_id),
        ),
    )
    recorder.record_outcome(
        SimpleNamespace(
            original_revision=SimpleNamespace(workflow_id=wf_id, revision_id=orig_rev_id),
            execution_run_id=failed_exec_id,
            status="rolled_back",
            restored_revision=SimpleNamespace(workflow_id=wf_id, revision_id=restored_rev_id),
        )
    )

    with SessionFactory() as db:
        row = (
            db.query(WorkflowRecoveryModel)
            .filter_by(workflow_id=wf_id, attempt_number=1)
            .one()
        )
        assert row.status == "rolled_back"
        assert row.rolled_back_at is not None
        assert row.restored_revision_id == restored_rev_id
        assert row.verification_status == "failed"

    history = M1HistorySource(SessionFactory, principal_resolver=lambda _request: owner)
    page = history.read(object(), scope, 0, 10)
    assert page is not None and len(page.records) == 1
    entry = project(page.records[0], scope)
    assert entry.status == "rolled_back"
    assert entry.rollback.value == "restored"
    assert entry.restored_revision_id == restored_rev_id
    assert entry.attempts[-1].verification_status == VerificationStatus.FAILED
    engine.dispose()


def test_verification_requires_baseline_and_trusted_service_authorization(tmp_path):
    """Passing verification requires a preserved baseline and an authorized trusted actor."""
    _url, engine, SessionFactory = _setup_file_db(tmp_path, "baseline_trust.db")
    owner = make_test_principal("rec-owner")

    # Seed a scope whose original revision carries NO requirements baseline, so the
    # registered candidate revision also has none.
    with SessionFactory() as db:
        svc = WorkflowService(db)
        wf = svc.create_workflow(
            WorkflowCreate(name="No Baseline WF", nodes=[{"id": "n1", "type": "Input"}], edges=[]),
            creator_id=owner.principal_id,
        )
        wf_id = wf.id
        orig_rev_id = wf.active_revision_id
        failed_exec = svc.create_execution(
            WorkflowExecutionCreate(
                workflow_id=wf_id,
                revision_id=orig_rev_id,
                status="FAILED",
                error_code="NODE_ERR",
                failed_node_id="n1",
            ),
            trusted_runner=True,
        )
        failed_exec_id = failed_exec.id
        cand_snap = {
            "schemaVersion": "1.0.0",
            "metadata": {"id": wf_id, "name": "No Baseline WF"},
            "nodes": [{"id": "n1", "type": "Input"}, {"id": "n2", "type": "Output"}],
            "edges": [{"id": "e1", "source": "n1", "target": "n2"}],
            "configuration": {},
        }
        cand_rev = svc.register_candidate_revision(
            wf_id,
            WorkflowCandidateRevisionCreate(
                snapshot=cand_snap,
                expected_graph_digest=canonical_graph_digest(cand_snap),
                source_revision_id=orig_rev_id,
            ),
            creator_id=owner.principal_id,
        )
        cand_rev_id = cand_rev.id
        claim = svc.claim_execution(
            wf_id,
            ExecutionClaimRequest(
                idempotency_key=f"cand-run-{cand_rev_id}",
                revision_id=cand_rev_id,
                input_payload={"x": 1},
            ),
        )
        cand_exec = svc.update_execution(
            claim.execution_id,
            WorkflowExecutionUpdate(status="COMPLETED", output_result={"ok": True}),
        )
        cand_exec_id = cand_exec.id

    scope = _scope(wf_id, orig_rev_id, failed_exec_id)
    attempts = M1DurableAttempts(SessionFactory, principal=owner)
    attempts.begin(scope)
    attempts.reserve(scope, 1, limit=2)
    with SessionFactory() as db:
        rec_id = (
            db.query(WorkflowRecoveryModel)
            .filter_by(workflow_id=wf_id, attempt_number=1)
            .one()
            .id
        )

    common = dict(
        workflow_id=wf_id,
        original_revision_id=orig_rev_id,
        candidate_revision_id=cand_rev_id,
        candidate_execution_id=cand_exec_id,
    )

    with SessionFactory() as db:
        svc = WorkflowService(db)

        # Missing baseline reference: a passing verification must be rejected.
        with pytest.raises(RevisionEligibilityError):
            svc.record_recovery_verification(
                rec_id, verification_status="passed", trusted_service=True, **common
            )

        # Failed verification stays persistable without a baseline and without
        # authorizing promotion.
        row = svc.record_recovery_verification(
            rec_id, verification_status="failed", trusted_service=True, **common
        )
        assert row.verification_status == "failed"
        assert row.status == "verification_failed"

        # Trust authorization: an ordinary authenticated principal cannot upgrade
        # itself with client-controlled trust flags.
        with pytest.raises(HTTPException) as exc_info:
            svc.record_recovery_verification(
                rec_id,
                verification_status="passed",
                principal=owner,
                trusted_service=True,
                **common,
            )
        assert exc_info.value.status_code == 403

        # No principal and no explicit internal service context is denied.
        with pytest.raises(HTTPException) as exc_info:
            svc.record_recovery_verification(rec_id, verification_status="passed", **common)
        assert exc_info.value.status_code == 403
        with pytest.raises(HTTPException) as exc_info:
            svc.record_recovery_verification(
                rec_id, verification_status="passed", trusted_service=False, **common
            )
        assert exc_info.value.status_code == 403

        # The candidate has no authoritative baseline (none was supplied at
        # registration time).  Verify that a passing verification without a
        # matching baseline is rejected.
        cand_row = svc.get_revision(wf_id, cand_rev_id)
        assert cand_row.requirements_baseline is None, (
            "Candidate without an authoritative baseline binding must have no blob"
        )

        # Register an authoritative baseline and bind it to the candidate revision
        # so we can test the passing verification path.
        from app.services.requirement_baseline_service import RequirementBaselineService as _RBS2
        bsvc = _RBS2(db)
        bl_model = bsvc.save_immutable_baseline(
            original_text="No baseline WF acceptance",
            project_objective="Node recovery",
            clarification_answers={},
            requirements={},
            acceptance_criteria=[{"id": "AC1", "criterion_id": "AC1", "criteria": "recovery passes"}],
            edge_cases=[],
            test_scenarios=[],
            plan_snapshot={},
        )
        bsvc.bind_workflow_revision(
            bl_model.baseline_id, wf_id, cand_rev_id, expected_digest=bl_model.baseline_digest
        )
        actual_baseline = {"baseline_id": bl_model.baseline_id, "baseline_digest": bl_model.baseline_digest}
        cand_row.requirements_baseline = actual_baseline
        cand_row.baseline_id = bl_model.baseline_id
        cand_row.baseline_digest = bl_model.baseline_digest
        db.commit()

        with pytest.raises(RevisionEligibilityError):
            svc.record_recovery_verification(
                rec_id,
                verification_status="passed",
                requirements_baseline_ref={"baseline_id": "bl-" + "0" * 16, "baseline_digest": "0" * 64},
                trusted_service=True,
                **common,
            )
        verified = svc.record_recovery_verification(
            rec_id,
            verification_status="passed",
            requirements_baseline_ref=actual_baseline,
            trusted_service=True,
            **common,
        )
        assert verified.verification_status == "passed"
        assert verified.requirements_baseline_ref == actual_baseline
    engine.dispose()


def test_migration_008_preserves_existing_recovery_records_and_downgrades(tmp_path):
    """Verify 007 -> 008 -> 007 preserves historical workflow_recoveries rows."""
    db_file = tmp_path / "mig008.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", db_url)

    command.upgrade(cfg, "007_revision_graph_digest_and_candidate_registration")
    eng1 = create_engine(db_url)
    with eng1.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO workflows (id, name, status, version, is_active, owner_id, current_revision_number, nodes, edges, configuration, tags, created_at, updated_at) "
                "VALUES ('wf-hist', 'Hist', 'active', '1.0.0', 1, 'owner-1', 1, '[]', '[]', '{}', '[]', '2026-12-11T00:00:00Z', '2026-12-11T00:00:00Z')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO workflow_recoveries (id, workflow_id, attempt_number, status, reserved_at) "
                "VALUES ('rec-hist', 'wf-hist', 1, 'reserved', '2026-12-11T00:00:00Z')"
            )
        )
    eng1.dispose()

    command.upgrade(cfg, "head")
    eng2 = create_engine(db_url)
    cols = {c["name"] for c in inspect(eng2).get_columns("workflow_recoveries")}
    assert {
        "candidate_revision_id",
        "candidate_graph_digest",
        "candidate_execution_id",
        "attempt_status",
        "verification_status",
        "verification_payload",
        "requirements_baseline_ref",
        "verified_at",
        "restored_revision_id",
    }.issubset(cols)
    with eng2.connect() as conn:
        row = conn.execute(text("SELECT id, status FROM workflow_recoveries WHERE id='rec-hist'")).fetchone()
        assert row == ("rec-hist", "reserved")
    eng2.dispose()

    command.downgrade(cfg, "007_revision_graph_digest_and_candidate_registration")
    eng3 = create_engine(db_url)
    cols_after = {c["name"] for c in inspect(eng3).get_columns("workflow_recoveries")}
    assert "verification_status" not in cols_after
    assert "restored_revision_id" not in cols_after
    with eng3.connect() as conn:
        row = conn.execute(text("SELECT id, status FROM workflow_recoveries WHERE id='rec-hist'")).fetchone()
        assert row == ("rec-hist", "reserved")
    eng3.dispose()

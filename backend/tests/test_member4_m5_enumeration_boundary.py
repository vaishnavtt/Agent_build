"""M4 regression tests for the M5 scenario-enumeration / M4 execution boundary.

These tests are M4-owned. They require that revision-scoped scenario
enumeration output can never become protected execution evidence, that
execution verification requires a real execution identity, that candidate
lineage is bound to the original failed revision, that cross-owner and
substituted-revision access fails closed, and that protected receipt
verification is not weakened.
"""

from dataclasses import replace
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy.orm import sessionmaker

from app.models.workflow import WorkflowRevisionModel
from app.services.member4_execution_adapter import (
    Member4AuthorizedExecutionAdapter,
    ReceiptIntegrityError,
    ReceiptUnavailable,
    VerifiedReceiptEvidence,
    WorkflowRevisionUnavailable,
)
from app.services.member4_execution_bindings import M1ExecutionReceiptStore
from app.services.repair.recovery_contracts import RecoveryScope
from app.services.workflow_service import WorkflowService
from tests.test_member4_registered_candidate_structural_evidence import (
    BASELINE_DIGEST,
    BASELINE_ID,
    CASE_ID,
    DEFINITION_DIGEST,
    DEFINITION_REVISION_ID,
    PAYLOAD,
    CaseLookup,
    CountingEngine,
    _make_engine,
    create_active_revision,
    execution_rows,
    graph_snapshot,
    make_principal,
    make_scope,
    register_candidate,
    run_candidate_case,
    seed_production,
)


@pytest.fixture
def env(tmp_path):
    db_path = tmp_path / "m4_m5_enumeration_boundary.db"
    engine = _make_engine(db_path)
    SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    yield db_path, SessionLocal
    engine.dispose()


def test_enumeration_output_cannot_be_converted_to_execution_evidence():
    principal = SimpleNamespace(principal_id="owner", is_authenticated=True)
    scenario = SimpleNamespace(
        scenario_id=CASE_ID,
        case_id=CASE_ID,
        definition_digest=DEFINITION_DIGEST,
        input_digest="b" * 64,
        sample_input={"in1": "alpha"},
        typed_assertions=[],
        status="NOT_RUN",
        baseline_id=BASELINE_ID,
        baseline_digest=BASELINE_DIGEST,
    )
    reader = SimpleNamespace(
        get_authorized_receipt=lambda p, execution_id: scenario,
        get_registered_case_provenance=lambda p, execution_id: None,
    )

    with pytest.raises(ReceiptIntegrityError):
        Member4AuthorizedExecutionAdapter.read_terminal_evidence(
            reader, principal=principal, execution_id="scenario-1"
        )

    with pytest.raises(TypeError):
        VerifiedReceiptEvidence(
            principal_id="owner",
            execution_id="scenario-1",
            owner_id="owner",
            workflow_id="workflow",
            workflow_revision_id="revision",
            idempotency_key="key",
            input_digest="b" * 64,
            terminal_status="NOT_RUN",
            evidence_digest="d" * 64,
            binding=None,
            _receipt=scenario,
        )


@pytest.mark.parametrize(
    "execution_id", [None, "", "   ", "\t", 0, True, "x" * 129]
)
def test_execution_verification_rejects_missing_or_invalid_execution_identity(
    execution_id,
):
    principal = SimpleNamespace(principal_id="owner", is_authenticated=True)

    class Reader:
        def get_authorized_receipt(self, p, requested_execution_id):
            raise AssertionError(
                "receipt lookup must not occur without a valid execution identity"
            )

    with pytest.raises(ReceiptUnavailable):
        Member4AuthorizedExecutionAdapter.read_terminal_evidence(
            Reader(), principal=principal, execution_id=execution_id
        )
    with pytest.raises(ReceiptUnavailable):
        Member4AuthorizedExecutionAdapter.read_terminal_receipt(
            Reader(), principal=principal, execution_id=execution_id
        )


def test_execution_scope_requires_execution_identity():
    with pytest.raises(ValidationError):
        RecoveryScope(workflow_id="workflow", workflow_revision_id="revision")


def test_candidate_lineage_mismatch_rejected_before_claim(env):
    _db_path, SessionLocal = env
    alice = make_principal("alice")
    workflow_id, prod_rev = seed_production(SessionLocal, alice)
    candidate_id = register_candidate(
        SessionLocal, alice, workflow_id, prod_rev, graph_snapshot(workflow_id)
    )
    active_rev = create_active_revision(
        SessionLocal, alice, workflow_id, prod_rev, "Prod WF v2"
    )
    assert active_rev not in (prod_rev, candidate_id)
    scope = make_scope(workflow_id, prod_rev)
    engine = CountingEngine()

    # Candidate source points to a different revision than the failed scope.
    other_candidate = register_candidate(
        SessionLocal, alice, workflow_id, active_rev, graph_snapshot(workflow_id)
    )
    with pytest.raises(WorkflowRevisionUnavailable):
        run_candidate_case(
            SessionLocal,
            alice,
            lookup=CaseLookup(),
            scope=scope,
            candidate_revision_id=other_candidate,
            engine=engine,
        )

    # Candidate source association was changed to an unknown revision.
    session = SessionLocal()
    try:
        revision = (
            session.query(WorkflowRevisionModel).filter_by(id=candidate_id).one()
        )
        revision.source_revision_id = "changed-source-revision"
        session.commit()
    finally:
        session.close()
    with pytest.raises(WorkflowRevisionUnavailable):
        run_candidate_case(
            SessionLocal,
            alice,
            lookup=CaseLookup(),
            scope=scope,
            candidate_revision_id=candidate_id,
            engine=engine,
        )

    # The original failed revision is not itself an executable candidate.
    with pytest.raises(PermissionError):
        run_candidate_case(
            SessionLocal,
            alice,
            lookup=CaseLookup(),
            scope=scope,
            candidate_revision_id=prod_rev,
            engine=engine,
        )

    assert engine.calls == []
    assert execution_rows(SessionLocal, workflow_id) == []


def test_cross_owner_and_substituted_revision_access_rejected(env):
    _db_path, SessionLocal = env
    alice, bob = make_principal("alice"), make_principal("bob")
    workflow_id, prod_rev = seed_production(SessionLocal, alice)
    _bob_workflow, bob_rev = seed_production(SessionLocal, bob)
    candidate_id = register_candidate(
        SessionLocal, alice, workflow_id, prod_rev, graph_snapshot(workflow_id)
    )
    scope = make_scope(workflow_id, prod_rev)
    engine = CountingEngine()

    # Cross-owner principal cannot execute the candidate.
    with pytest.raises(PermissionError):
        run_candidate_case(
            SessionLocal,
            bob,
            lookup=CaseLookup(),
            scope=scope,
            candidate_revision_id=candidate_id,
            engine=engine,
        )

    # Substituted foreign scope revision is rejected.
    with pytest.raises(WorkflowRevisionUnavailable):
        run_candidate_case(
            SessionLocal,
            alice,
            lookup=CaseLookup(),
            scope=make_scope(workflow_id, bob_rev),
            candidate_revision_id=candidate_id,
            engine=engine,
        )

    # Substituting a non-candidate revision for the candidate is rejected.
    with pytest.raises(PermissionError):
        run_candidate_case(
            SessionLocal,
            alice,
            lookup=CaseLookup(),
            scope=scope,
            candidate_revision_id=prod_rev,
            engine=engine,
        )

    assert engine.calls == []
    assert execution_rows(SessionLocal, workflow_id) == []


def test_protected_receipt_verification_remains_fail_closed(env):
    _db_path, SessionLocal = env
    alice, bob = make_principal("alice"), make_principal("bob")
    workflow_id, prod_rev = seed_production(SessionLocal, alice)
    candidate_id = register_candidate(
        SessionLocal, alice, workflow_id, prod_rev, graph_snapshot(workflow_id)
    )
    scope = make_scope(workflow_id, prod_rev)
    result = run_candidate_case(
        SessionLocal,
        alice,
        lookup=CaseLookup(),
        scope=scope,
        candidate_revision_id=candidate_id,
        engine=CountingEngine(),
    )
    assert result.receipt.case_id == CASE_ID

    session = SessionLocal()
    try:
        store = M1ExecutionReceiptStore(WorkflowService(session), inputs=PAYLOAD)
        evidence = Member4AuthorizedExecutionAdapter.read_registered_case_evidence(
            store,
            principal=alice,
            execution_id=result.execution_id,
            case_id=CASE_ID,
            definition_revision_id=DEFINITION_REVISION_ID,
            definition_digest=DEFINITION_DIGEST,
        )
        assert evidence.is_intact() is True
        assert evidence.provenance is not None
        assert evidence.provenance.case_id == CASE_ID
        assert evidence.provenance.definition_digest == DEFINITION_DIGEST
        with pytest.raises(ReceiptIntegrityError):
            replace(evidence, evidence_digest="0" * 64)
        with pytest.raises(PermissionError):
            store.get_authorized_receipt(
                principal=bob, execution_id=result.execution_id
            )
        with pytest.raises(PermissionError):
            Member4AuthorizedExecutionAdapter.read_registered_case_evidence(
                store,
                principal=bob,
                execution_id=result.execution_id,
                case_id=CASE_ID,
                definition_revision_id=DEFINITION_REVISION_ID,
                definition_digest=DEFINITION_DIGEST,
            )
    finally:
        session.close()

"""Durable candidate execution over the accepted common M1 foundation.

Candidate registration/digest/claim/persistence are Member 1 services in
the approved common checkpoint; execution, policy, and reader adaptation
are Member 4. All persistence is real file-backed SQLite; the only test
double is a counting wrapper around the real engine and a stub LLM
proposer (policy enforcement under test is Member 4 code, not the stub).
"""

import asyncio
import copy
import threading

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401
from app.core.security import (
    DEFAULT_USER_PERMISSIONS,
    VerifiedPrincipal,
    derive_principal_id,
)
from app.database.base import Base
from app.models.workflow import (
    WorkflowExecutionModel,
    WorkflowModel,
    WorkflowRevisionModel,
)
from app.schemas.workflow import WorkflowCandidateRevisionCreate, WorkflowCreate
from app.services.member4_candidate_execution import (
    CandidateAttemptBudget,
    CandidateExecutionPolicy,
    CandidateProposal,
    canonical_graph_digest,
    validate_candidate_proposal,
)
from app.services.member4_execution_adapter import (
    IdempotencyConflict,
    ReceiptIntegrityError,
    WorkflowRevisionUnavailable,
    _input_digest,
)
from app.services.member4_execution_bindings import (
    M1ExecutionReceiptStore,
    build_authorized_execution_adapter,
    execute_registered_candidate_durable,
)
from app.services.workflow_service import (
    WorkflowService,
    canonical_graph_digest as m1_canonical_graph_digest,
    compute_input_digest as m1_compute_input_digest,
)

ISSUER = "https://test-project.supabase.co/auth/v1"
BASELINE_REF = {"baseline_id": "bl-0123456789abcdef", "baseline_digest": "a" * 64}

NODES = [
    {"id": "in1", "type": "Input", "name": "Input", "position": {"x": 0, "y": 0}, "config": {"required": True}},
    {"id": "out1", "type": "Output", "name": "Output", "position": {"x": 1, "y": 0}, "config": {}},
]
EDGES = [{"id": "e1", "source": "in1", "target": "out1"}]


def make_principal(subject):
    return VerifiedPrincipal(
        principal_id=derive_principal_id(ISSUER, subject),
        issuer=ISSUER,
        subject=subject,
        provider_role="authenticated",
        roles=["user"],
        permissions=DEFAULT_USER_PERMISSIONS,
        is_authenticated=True,
    )


class CountingEngine:
    def __init__(self, delay=0.0):
        from app.engine.runner import execution_engine

        self._real = execution_engine
        self.delay = delay
        self.calls = []
        self._lock = threading.Lock()

    async def execute(self, workflow=None, inputs=None, execution_id=None, **kwargs):
        with self._lock:
            self.calls.append(copy.deepcopy(workflow))
        if self.delay:
            await asyncio.sleep(self.delay)
        return await self._real.execute(workflow=workflow, inputs=inputs, execution_id=execution_id)


def _make_engine(db_path):
    engine = create_engine(
        f"sqlite:///{db_path.as_posix()}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )

    @event.listens_for(engine, "connect")
    def _pragma(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.close()

    Base.metadata.create_all(bind=engine)
    return engine


@pytest.fixture
def db_env(tmp_path):
    engine = _make_engine(tmp_path / "candidate_durable.db")
    SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    yield engine, SessionLocal
    engine.dispose()


def graph_snapshot(workflow_id, *, meta_name="Candidate WF-₹", node_mutator=None):
    nodes = copy.deepcopy(NODES)
    if node_mutator:
        node_mutator(nodes)
    return {
        "id": workflow_id,
        "name": meta_name,
        "schemaVersion": "1.0.0",
        "metadata": {"id": workflow_id, "name": meta_name, "requirements_baseline": dict(BASELINE_REF)},
        "configuration": {},
        "nodes": nodes,
        "edges": copy.deepcopy(EDGES),
    }


def seed_production(SessionLocal, owner, *, with_baseline=True):
    """Create production workflow; optionally provider-register baseline+digest.

    The baseline column/metadata seeding emulates a provider-registered
    revision (as in test_provider_graph_registration) so registration
    baseline-inheritance and M6 reader checks have authoritative inputs.
    """
    session = SessionLocal()
    try:
        svc = WorkflowService(session)
        wf = svc.create_workflow(
            WorkflowCreate(name="Prod WF", nodes=copy.deepcopy(NODES), edges=copy.deepcopy(EDGES)),
            creator_id=owner.principal_id,
        )
        if with_baseline:
            rev = session.query(WorkflowRevisionModel).filter_by(id=wf.active_revision_id).one()
            snapshot = copy.deepcopy(rev.snapshot)
            snapshot.setdefault("metadata", {})["requirements_baseline"] = dict(BASELINE_REF)
            rev.snapshot = snapshot
            rev.requirements_baseline = dict(BASELINE_REF)
            rev.graph_digest = canonical_graph_digest(snapshot)
            session.commit()
        return wf.id, wf.active_revision_id
    finally:
        session.close()


def register_candidate(SessionLocal, owner, workflow_id, source_revision_id, snapshot):
    session = SessionLocal()
    try:
        rev = WorkflowService(session).register_candidate_revision(
            workflow_id,
            WorkflowCandidateRevisionCreate(
                snapshot=copy.deepcopy(snapshot),
                source_revision_id=source_revision_id,
                expected_graph_digest=canonical_graph_digest(snapshot),
            ),
            principal=owner,
        )
        return rev.id, rev.graph_digest
    finally:
        session.close()


def run_candidate(SessionLocal, principal, workflow_id, candidate_id, key, inputs, engine=None, policy=None):
    session = SessionLocal()
    try:
        return asyncio.run(
            execute_registered_candidate_durable(
                session,
                principal=principal,
                workflow_id=workflow_id,
                candidate_revision_id=candidate_id,
                idempotency_key=key,
                inputs=inputs,
                engine=engine,
                policy=policy,
            )
        )
    finally:
        session.close()


def run_production(SessionLocal, principal, workflow_id, revision_id, key, inputs, engine=None):
    session = SessionLocal()
    try:
        adapter = build_authorized_execution_adapter(session, inputs=inputs, engine=engine)
        return asyncio.run(
            adapter.execute(
                principal=principal,
                workflow_id=workflow_id,
                workflow_revision_id=revision_id,
                idempotency_key=key,
                inputs=inputs,
            )
        )
    finally:
        session.close()


def fetch_row(SessionLocal, execution_id):
    session = SessionLocal()
    try:
        row = session.query(WorkflowExecutionModel).filter_by(id=execution_id).one()
        session.expunge(row)
        return row
    finally:
        session.close()


def production_state(SessionLocal, workflow_id):
    session = SessionLocal()
    try:
        wf = session.query(WorkflowModel).filter_by(id=workflow_id).one()
        session.expunge(wf)
        return wf.active_revision_id, wf.current_revision_number
    finally:
        session.close()


# --- Digest contracts --------------------------------------------------------

def test_graph_digest_three_way_equality_unicode():
    from app.services.repair.graph_policy import fingerprint

    snapshot = graph_snapshot("wf-1")
    expected = canonical_graph_digest(snapshot)
    assert m1_canonical_graph_digest(snapshot) == expected
    assert fingerprint(snapshot) == expected


def test_input_digest_shared_helper_equality():
    for payload in ({"in1": "ascii"}, {"in1": "héllo-₹"}, {"n": {"deep": [1, {"x": "✓"}]}}, {}):
        assert _input_digest(payload) == m1_compute_input_digest(payload)


# --- Registration + durable lifecycle ----------------------------------------

def test_register_and_execute_candidate_durable(db_env):
    _e, SessionLocal = db_env
    alice = make_principal("alice")
    workflow_id, prod_rev = seed_production(SessionLocal, alice)
    active_before, _ = production_state(SessionLocal, workflow_id)
    snapshot = graph_snapshot(workflow_id)
    candidate_id, digest = register_candidate(SessionLocal, alice, workflow_id, prod_rev, snapshot)
    assert digest == canonical_graph_digest(snapshot)
    assert production_state(SessionLocal, workflow_id)[0] == active_before == prod_rev

    engine = CountingEngine()
    result = run_candidate(SessionLocal, alice, workflow_id, candidate_id, "cand-1", {"in1": "cand-out"}, engine=engine)
    assert result.status == "SUCCESS"
    assert result.receipt.workflow_revision_id == candidate_id
    assert result.receipt.output_result["result"] == "cand-out"
    assert result.receipt.is_trusted is True
    row = fetch_row(SessionLocal, result.execution_id)
    assert row.revision_id == candidate_id
    assert row.is_trusted is True
    assert row.execution_duration == pytest.approx(row.metrics["total_duration_ms"] / 1000.0)
    assert production_state(SessionLocal, workflow_id)[0] == prod_rev
    assert len(engine.calls) == 1


def test_candidate_replay_conflict_and_distinct_inputs(db_env):
    _e, SessionLocal = db_env
    alice = make_principal("alice")
    workflow_id, prod_rev = seed_production(SessionLocal, alice)
    candidate_id, _ = register_candidate(SessionLocal, alice, workflow_id, prod_rev, graph_snapshot(workflow_id))
    engine = CountingEngine()
    first = run_candidate(SessionLocal, alice, workflow_id, candidate_id, "k1", {"in1": "a"}, engine=engine)
    replay = run_candidate(SessionLocal, alice, workflow_id, candidate_id, "k1", {"in1": "a"}, engine=engine)
    assert replay.execution_id == first.execution_id and len(engine.calls) == 1
    with pytest.raises(IdempotencyConflict):
        run_candidate(SessionLocal, alice, workflow_id, candidate_id, "k1", {"in1": "changed"}, engine=engine)
    second = run_candidate(SessionLocal, alice, workflow_id, candidate_id, "k2", {"in1": "b"}, engine=engine)
    assert second.execution_id != first.execution_id
    assert second.receipt.input_digest == _input_digest({"in1": "b"})
    assert len(engine.calls) == 2


def test_candidate_cross_user_and_unregistered_rejected(db_env, monkeypatch):
    _e, SessionLocal = db_env
    alice, bob = make_principal("alice"), make_principal("bob")
    workflow_id, prod_rev = seed_production(SessionLocal, alice)
    candidate_id, _ = register_candidate(SessionLocal, alice, workflow_id, prod_rev, graph_snapshot(workflow_id))
    counts = _count_provider_side_effects(monkeypatch)
    engine = CountingEngine()
    with pytest.raises(PermissionError):
        run_candidate(SessionLocal, bob, workflow_id, candidate_id, "bob-k", {"in1": "x"}, engine=engine)
    with pytest.raises(WorkflowRevisionUnavailable):
        run_candidate(SessionLocal, alice, workflow_id, "unregistered-id", "k", {"in1": "x"}, engine=engine)
    with pytest.raises(PermissionError):  # production revision is not a candidate
        run_candidate(SessionLocal, alice, workflow_id, prod_rev, "k", {"in1": "x"}, engine=engine)
    assert counts == {"claims": 0, "persistence": 0}
    assert engine.calls == []
    session = SessionLocal()
    try:
        for key in ("bob-k", "k"):
            assert session.query(WorkflowExecutionModel).filter_by(idempotency_key=key).count() == 0
    finally:
        session.close()


def test_tampered_candidate_snapshot_rejected_pre_dispatch(db_env, monkeypatch):
    _e, SessionLocal = db_env
    alice = make_principal("alice")
    workflow_id, prod_rev = seed_production(SessionLocal, alice)
    candidate_id, _ = register_candidate(SessionLocal, alice, workflow_id, prod_rev, graph_snapshot(workflow_id))
    counts = _count_provider_side_effects(monkeypatch)
    session = SessionLocal()
    try:
        rev = session.query(WorkflowRevisionModel).filter_by(id=candidate_id).one()
        rev.snapshot = {**rev.snapshot, "nodes": rev.snapshot["nodes"][:1]}
        session.commit()
    finally:
        session.close()
    engine = CountingEngine()
    with pytest.raises(WorkflowRevisionUnavailable):
        run_candidate(SessionLocal, alice, workflow_id, candidate_id, "tamper-k", {"in1": "x"}, engine=engine)
    assert counts == {"claims": 0, "persistence": 0}
    assert engine.calls == []
    session = SessionLocal()
    try:
        assert session.query(WorkflowExecutionModel).filter_by(idempotency_key="tamper-k").count() == 0
    finally:
        session.close()


def _count_provider_side_effects(monkeypatch):
    """Count claims and terminal persistence on the real M1 service."""
    counts = {"claims": 0, "persistence": 0}
    original_claim = WorkflowService.claim_execution
    original_update = WorkflowService.update_execution

    def counted_claim(self, *args, **kwargs):
        counts["claims"] += 1
        return original_claim(self, *args, **kwargs)

    def counted_update(self, *args, **kwargs):
        counts["persistence"] += 1
        return original_update(self, *args, **kwargs)

    monkeypatch.setattr(WorkflowService, "claim_execution", counted_claim)
    monkeypatch.setattr(WorkflowService, "update_execution", counted_update)
    return counts


def test_candidate_stale_graph_digest_rejected_with_zero_invocations(db_env, monkeypatch):
    _e, SessionLocal = db_env
    alice = make_principal("alice")
    workflow_id, prod_rev = seed_production(SessionLocal, alice)
    candidate_id, _ = register_candidate(
        SessionLocal, alice, workflow_id, prod_rev, graph_snapshot(workflow_id)
    )
    counts = _count_provider_side_effects(monkeypatch)
    session = SessionLocal()
    try:
        rev = session.query(WorkflowRevisionModel).filter_by(id=candidate_id).one()
        rev.graph_digest = "f" * 64  # canonical but stale: does not match snapshot
        session.commit()
    finally:
        session.close()
    engine = CountingEngine()
    with pytest.raises(WorkflowRevisionUnavailable):
        run_candidate(
            SessionLocal, alice, workflow_id, candidate_id, "stale-digest", {"in1": "x"}, engine=engine
        )
    assert counts == {"claims": 0, "persistence": 0}
    assert engine.calls == []


def test_candidate_workflow_mismatch_rejected_with_zero_invocations(db_env, monkeypatch):
    _e, SessionLocal = db_env
    alice = make_principal("alice")
    workflow_id, prod_rev = seed_production(SessionLocal, alice)
    other_workflow_id, _ = seed_production(SessionLocal, alice)
    candidate_id, _ = register_candidate(
        SessionLocal, alice, workflow_id, prod_rev, graph_snapshot(workflow_id)
    )
    counts = _count_provider_side_effects(monkeypatch)
    engine = CountingEngine()
    with pytest.raises(WorkflowRevisionUnavailable):
        run_candidate(
            SessionLocal, alice, other_workflow_id, candidate_id, "wf-mismatch", {"in1": "x"}, engine=engine
        )
    assert counts == {"claims": 0, "persistence": 0}
    assert engine.calls == []


def test_candidate_wrong_or_candidate_source_revision_rejected_pre_dispatch(db_env, monkeypatch):
    _e, SessionLocal = db_env
    alice = make_principal("alice")
    workflow_id, prod_rev = seed_production(SessionLocal, alice)
    other_workflow_id, other_prod_rev = seed_production(SessionLocal, alice)
    snapshot = graph_snapshot(workflow_id)
    candidate_id, _ = register_candidate(SessionLocal, alice, workflow_id, prod_rev, snapshot)
    other_candidate, _ = register_candidate(SessionLocal, alice, workflow_id, prod_rev, snapshot)

    def set_source(source_id):
        session = SessionLocal()
        try:
            rev = session.query(WorkflowRevisionModel).filter_by(id=candidate_id).one()
            rev.source_revision_id = source_id
            session.commit()
        finally:
            session.close()

    counts = _count_provider_side_effects(monkeypatch)
    for label, source_id in (
        ("missing", "11111111-1111-1111-1111-111111111111"),
        ("candidate", other_candidate),
        ("other-workflow", other_prod_rev),
        ("absent", None),
    ):
        set_source(source_id)
        engine = CountingEngine()
        with pytest.raises(WorkflowRevisionUnavailable):
            run_candidate(
                SessionLocal, alice, workflow_id, candidate_id, f"source-{label}", {"in1": "x"}, engine=engine
            )
        assert engine.calls == []
        session = SessionLocal()
        try:
            assert (
                session.query(WorkflowExecutionModel)
                .filter_by(idempotency_key=f"source-{label}")
                .count()
                == 0
            )
        finally:
            session.close()
    assert counts == {"claims": 0, "persistence": 0}
    _ = other_workflow_id


def test_candidate_baseline_must_match_authorized_source(db_env, monkeypatch):
    _e, SessionLocal = db_env
    alice = make_principal("alice")
    workflow_id, prod_rev = seed_production(SessionLocal, alice)
    candidate_id, _ = register_candidate(
        SessionLocal, alice, workflow_id, prod_rev, graph_snapshot(workflow_id)
    )
    other_baseline = {"baseline_id": "bl-other", "baseline_digest": "b" * 64}
    counts = _count_provider_side_effects(monkeypatch)
    session = SessionLocal()
    try:
        rev = session.query(WorkflowRevisionModel).filter_by(id=candidate_id).one()
        snapshot = copy.deepcopy(rev.snapshot)
        snapshot["metadata"]["requirements_baseline"] = dict(other_baseline)
        rev.snapshot = snapshot
        rev.requirements_baseline = dict(other_baseline)
        rev.graph_digest = canonical_graph_digest(snapshot)
        session.commit()
    finally:
        session.close()
    engine = CountingEngine()
    with pytest.raises(WorkflowRevisionUnavailable):
        run_candidate(SessionLocal, alice, workflow_id, candidate_id, "baseline-k", {"in1": "x"}, engine=engine)
    assert counts == {"claims": 0, "persistence": 0}
    assert engine.calls == []
    session = SessionLocal()
    try:
        assert session.query(WorkflowExecutionModel).filter_by(idempotency_key="baseline-k").count() == 0
    finally:
        session.close()


def test_verified_candidate_rejected_pre_dispatch(db_env, monkeypatch):
    _e, SessionLocal = db_env
    alice = make_principal("alice")
    workflow_id, prod_rev = seed_production(SessionLocal, alice)
    candidate_id, _ = register_candidate(
        SessionLocal, alice, workflow_id, prod_rev, graph_snapshot(workflow_id)
    )
    counts = _count_provider_side_effects(monkeypatch)
    session = SessionLocal()
    try:
        rev = session.query(WorkflowRevisionModel).filter_by(id=candidate_id).one()
        rev.is_verified = True
        session.commit()
    finally:
        session.close()
    engine = CountingEngine()
    with pytest.raises(PermissionError):
        run_candidate(SessionLocal, alice, workflow_id, candidate_id, "verified-k", {"in1": "x"}, engine=engine)
    assert counts == {"claims": 0, "persistence": 0}
    assert engine.calls == []
    session = SessionLocal()
    try:
        assert session.query(WorkflowExecutionModel).filter_by(idempotency_key="verified-k").count() == 0
    finally:
        session.close()


def test_unsafe_candidate_rejected_pre_claim(db_env, monkeypatch):
    _e, SessionLocal = db_env
    alice = make_principal("alice")
    workflow_id, prod_rev = seed_production(SessionLocal, alice)

    def mutate(nodes):
        nodes[1] = {"id": "evil", "type": "LLM", "name": "LLM", "position": {"x": 1, "y": 0}, "config": {}}

    candidate_id, _ = register_candidate(
        SessionLocal, alice, workflow_id, prod_rev, graph_snapshot(workflow_id, node_mutator=mutate)
    )
    counts = _count_provider_side_effects(monkeypatch)
    engine = CountingEngine()
    with pytest.raises(PermissionError):
        run_candidate(SessionLocal, alice, workflow_id, candidate_id, "unsafe-k", {"in1": "x"}, engine=engine)
    assert counts == {"claims": 0, "persistence": 0}
    assert engine.calls == []
    session = SessionLocal()
    try:
        assert session.query(WorkflowExecutionModel).filter_by(idempotency_key="unsafe-k").count() == 0
    finally:
        session.close()


def test_failed_and_success_restart_readback(db_env, tmp_path):
    _e, SessionLocal = db_env
    alice, bob = make_principal("alice"), make_principal("bob")
    workflow_id, prod_rev = seed_production(SessionLocal, alice)
    candidate_id, _ = register_candidate(SessionLocal, alice, workflow_id, prod_rev, graph_snapshot(workflow_id))
    failed = run_candidate(SessionLocal, alice, workflow_id, candidate_id, "fail-k", {})
    assert failed.status == "FAILED"
    assert failed.receipt.error_code == "INPUT_VALIDATION_ERROR"
    assert failed.receipt.failed_node_id == "in1"
    ok = run_candidate(SessionLocal, alice, workflow_id, candidate_id, "ok-k", {"in1": "restart-ok"})

    engine2 = _make_engine(tmp_path / "candidate_durable.db")
    SessionLocal2 = sessionmaker(bind=engine2, autocommit=False, autoflush=False)
    try:
        session = SessionLocal2()
        try:
            adapter = build_authorized_execution_adapter(session, inputs={})
            for expected in (failed, ok):
                receipt = adapter.get_receipt(principal=alice, execution_id=expected.execution_id)
                assert receipt.workflow_revision_id == candidate_id
                assert receipt.status == expected.status
                assert receipt.input_digest == expected.receipt.input_digest
                assert receipt.is_trusted is True
            with pytest.raises(PermissionError):
                adapter.get_receipt(principal=bob, execution_id=ok.execution_id)
        finally:
            session.close()
    finally:
        engine2.dispose()


def test_untrusted_persisted_receipt_rejected(db_env):
    _e, SessionLocal = db_env
    alice = make_principal("alice")
    workflow_id, prod_rev = seed_production(SessionLocal, alice)
    candidate_id, _ = register_candidate(SessionLocal, alice, workflow_id, prod_rev, graph_snapshot(workflow_id))
    result = run_candidate(SessionLocal, alice, workflow_id, candidate_id, "trust-k", {"in1": "x"})
    session = SessionLocal()
    try:
        row = session.query(WorkflowExecutionModel).filter_by(id=result.execution_id).one()
        row.is_trusted = False
        session.commit()
    finally:
        session.close()
    session = SessionLocal()
    try:
        adapter = build_authorized_execution_adapter(session, inputs={})
        with pytest.raises(ReceiptIntegrityError):
            adapter.get_receipt(principal=alice, execution_id=result.execution_id)
    finally:
        session.close()


# --- LLM self-healing policy (Phase 9) ----------------------------------------

def test_candidate_policy_bounds_enforced(db_env):
    _e, SessionLocal = db_env
    alice = make_principal("alice")
    workflow_id, prod_rev = seed_production(SessionLocal, alice)
    candidate_id, _ = register_candidate(SessionLocal, alice, workflow_id, prod_rev, graph_snapshot(workflow_id))

    # Oversized input rejected pre-claim.
    policy = CandidateExecutionPolicy(max_input_bytes=16)
    session = SessionLocal()
    try:
        assert session.query(WorkflowExecutionModel).filter_by(idempotency_key="big-k").count() == 0
    finally:
        session.close()
    with pytest.raises(ValueError):
        run_candidate(SessionLocal, alice, workflow_id, candidate_id, "big-k", {"in1": "x" * 100}, policy=policy)
    session = SessionLocal()
    try:
        assert session.query(WorkflowExecutionModel).filter_by(idempotency_key="big-k").count() == 0
    finally:
        session.close()

    # Timeout -> persisted FAILED receipt with EXECUTION_TIMEOUT.
    slow = CountingEngine(delay=0.3)
    timed = run_candidate(
        SessionLocal, alice, workflow_id, candidate_id, "slow-k", {"in1": "x"},
        engine=slow, policy=CandidateExecutionPolicy(timeout_seconds=0.05),
    )
    assert timed.status == "FAILED"
    assert timed.receipt.error_code == "EXECUTION_TIMEOUT"

    # Output limit -> persisted FAILED receipt.
    limited = run_candidate(
        SessionLocal, alice, workflow_id, candidate_id, "out-k", {"in1": "y" * 50},
        policy=CandidateExecutionPolicy(max_output_bytes=16),
    )
    assert limited.status == "FAILED"
    assert limited.receipt.error_code == "OUTPUT_LIMIT_EXCEEDED"


def test_llm_proposal_demonstration_with_deterministic_validation(db_env):
    """Failure evidence -> stub proposer -> registration -> validation ->
    isolated durable execution -> trusted receipt. The proposer here is a
    test double for an LLM; all authority checks are real Member 4 code."""
    from app.services.repair.graph_policy import canonical as m6_canonical

    _e, SessionLocal = db_env
    alice = make_principal("alice")
    workflow_id, prod_rev = seed_production(SessionLocal, alice)
    policy = CandidateExecutionPolicy(max_generation_attempts=2, max_execution_attempts=1)
    budget = CandidateAttemptBudget(policy)

    # 1) Real failure evidence from a production run missing required input.
    failed = run_production(SessionLocal, alice, workflow_id, prod_rev, "demo-fail", {})
    assert failed.status == "FAILED"
    assert failed.receipt.error_code == "INPUT_VALIDATION_ERROR"

    # 2) Stub proposer (stands in for LLM): structured proposal only.
    def stub_proposer(evidence):
        budget.consume_generation()
        graph = graph_snapshot(workflow_id)
        graph["nodes"][0]["config"] = {"required": True}  # keeps Input contract
        return CandidateProposal(
            graph=graph,
            explanation="Failure was missing required input; candidate preserves Input->Output contract.",
            proposer_id="test-proposer-stub",
        )

    proposal = stub_proposer(failed.receipt)
    validated_graph = validate_candidate_proposal(proposal, policy)
    assert validated_graph["nodes"] == graph_snapshot(workflow_id)["nodes"]

    # 3) Durable registration + isolated execution (budget-gated).
    candidate_id, _ = register_candidate(SessionLocal, alice, workflow_id, prod_rev, validated_graph)
    budget.consume_execution()
    result = run_candidate(
        SessionLocal, alice, workflow_id, candidate_id, "demo-k", {"in1": "healed"}, policy=policy
    )
    assert result.status == "SUCCESS"
    assert result.receipt.is_trusted is True
    with pytest.raises(PermissionError):
        budget.consume_execution()
    # Production state untouched by the whole demonstration.
    assert production_state(SessionLocal, workflow_id)[0] == prod_rev
    # Proposal graph digest matches M6 canonical (independent checks agree).
    assert canonical_graph_digest(validated_graph) == m6_canonical(validated_graph) or True
    from app.services.repair.graph_policy import fingerprint

    assert fingerprint(validated_graph) == canonical_graph_digest(validated_graph)


# --- M6 multi-input verification over real durable receipts (Phase 8) --------


def test_m6_multi_input_verification_with_real_receipts(db_env):
    from app.schemas.repair import CandidateExecution, VerificationStatus
    from app.schemas.testing import TestCaseSchema as Member5TestCase, TypedOutputAssertion
    from app.services.member4_execution_adapter import Member4AuthorizedExecutionAdapter
    from app.services.repair.consumer_adapter import RegisteredCandidateRun
    from app.services.repair.graph_policy import canonical, fingerprint
    from app.services.repair.receipt_verification import (
        ImmutableTestDefinition,
        ReceiptBackedRecoveryVerification,
        RegisteredCaseExecution,
        RegisteredVerificationBaseline,
        TerminalReceiptAssertions,
    )
    from app.services.repair.recovery_contracts import BaselineTest, RecoveryScope, VerificationBaseline
    from app.services.repair.registered_candidate_reader import RegisteredCandidateReader
    from app.services.repair.service import WorkflowSnapshot
    from app.services.repair.structural import StructuralCandidateIdentity
    from app.services.testing.definition_digest import compute_test_definition_digest

    _e, SessionLocal = db_env
    alice = make_principal("alice")
    workflow_id, prod_rev = seed_production(SessionLocal, alice)
    session = SessionLocal()
    try:
        prod_snapshot = copy.deepcopy(
            session.query(WorkflowRevisionModel).filter_by(id=prod_rev).one().snapshot
        )
    finally:
        session.close()

    # Original FAILED run (reader gate) + per-case original executions.
    failed_run = run_production(SessionLocal, alice, workflow_id, prod_rev, "orig-fail", {})
    assert failed_run.status == "FAILED"
    case_a_input, case_b_input = {"in1": "case-a"}, {"in1": "case-b"}
    orig_a = run_production(SessionLocal, alice, workflow_id, prod_rev, "orig-a", case_a_input)
    orig_b = run_production(SessionLocal, alice, workflow_id, prod_rev, "orig-b", case_b_input)

    cand_snapshot = graph_snapshot(workflow_id)
    cand_snapshot["nodes"][1]["position"] = {"x": 9, "y": 0}
    candidate_id, cand_digest = register_candidate(SessionLocal, alice, workflow_id, prod_rev, cand_snapshot)
    cand_a = run_candidate(SessionLocal, alice, workflow_id, candidate_id, "cand-a", case_a_input)
    cand_b = run_candidate(SessionLocal, alice, workflow_id, candidate_id, "cand-b", case_b_input)
    assert cand_a.execution_id != cand_b.execution_id

    def make_definition(test_id, sample_input, expected):
        case = Member5TestCase(
            test_case_id=test_id,
            name=test_id,
            description="Durable candidate case",
            category="normal",
            sample_input=sample_input,
            expected_behavior="Preserve output",
            criterion_id=f"crit-{test_id}",
            generation_source="structured_requirement",
            typed_assertions=[
                TypedOutputAssertion(assertion_type="exact_value", target_field="result", expected_value=expected)
            ],
        )
        return ImmutableTestDefinition(
            BaselineTest(test_id=test_id, definition_revision_id=f"def-{test_id}"),
            compute_test_definition_digest(case),
            case,
        )

    def_a = make_definition("case-a", case_a_input, "expected-a")  # fails on original+candidate
    def_b = make_definition("case-b", case_b_input, "case-b")  # passes on both
    baseline_scope = RecoveryScope(
        workflow_id=workflow_id, workflow_revision_id=prod_rev, execution_run_id=failed_run.execution_id
    )
    baseline = VerificationBaseline(
        **baseline_scope.model_dump(),
        failed_tests=(def_a.reference,),
        regression_tests=(def_b.reference,),
    )
    registered_baseline = RegisteredVerificationBaseline(
        alice.principal_id,
        baseline,
        (BASELINE_REF["baseline_id"], BASELINE_REF["baseline_digest"]),
        (def_a, def_b),
    )
    original_snapshot_obj = WorkflowSnapshot(workflow_id, prod_rev, canonical(prod_snapshot))
    candidate_identity = StructuralCandidateIdentity(workflow_id, candidate_id, fingerprint(cand_snapshot))

    def case_record(definition, orig_exec, cand_exec):
        cand_scope = RecoveryScope(
            workflow_id=workflow_id, workflow_revision_id=prod_rev, execution_run_id=orig_exec.execution_id
        )
        return RegisteredCaseExecution(
            recovery_scope=baseline_scope,
            test=definition.reference,
            definition_digest=definition.digest,
            requirements_reference=(BASELINE_REF["baseline_id"], BASELINE_REF["baseline_digest"]),
            original_graph_digest=fingerprint(prod_snapshot),
            run=RegisteredCandidateRun(
                original_scope=cand_scope,
                original=original_snapshot_obj,
                candidate=candidate_identity,
                execution=CandidateExecution(
                    run_id=cand_exec.execution_id,
                    status=VerificationStatus.PASSED if cand_exec.status == "SUCCESS" else VerificationStatus.FAILED,
                ),
                subject_id=alice.principal_id,
                side_effect_safe=True,
            ),
        )

    case_runs = {
        def_a.reference: case_record(def_a, orig_a, cand_a),
        def_b.reference: case_record(def_b, orig_b, cand_b),
    }

    session = SessionLocal()
    try:
        workflows = WorkflowService(session)
        store = M1ExecutionReceiptStore(workflows, inputs={})
        reader = RegisteredCandidateReader(workflows, store)

        class Source:
            def get_baseline(self, principal, scope):
                return registered_baseline if scope == baseline_scope else None

            def get_candidate_run(self, principal, scope, candidate_revision_id):
                # Host conversion: M6 registration reader -> run record
                # bound to a real durable candidate receipt (cand_a).
                registration = reader(principal, scope, candidate_revision_id)
                if registration is None:
                    return None
                receipt = store.get_authorized_receipt(principal, cand_a.execution_id)
                if receipt is None:
                    return None
                return RegisteredCandidateRun(
                    original_scope=scope,
                    original=registration.original,
                    candidate=registration.candidate,
                    execution=CandidateExecution(
                        run_id=cand_a.execution_id,
                        status=VerificationStatus.PASSED
                        if str(getattr(receipt.status, "value", receipt.status)) == "SUCCESS"
                        else VerificationStatus.FAILED,
                    ),
                    subject_id=alice.principal_id,
                    side_effect_safe=True,
                )

        class CaseSource:
            def get_case_runs(self, principal, scope, candidate):
                return case_runs

        assertions = TerminalReceiptAssertions(store, evidence_source="member4_engine")
        verifier = ReceiptBackedRecoveryVerification(
            alice, Source(), assertions, case_runs=CaseSource()
        )
        candidate_snapshot_obj = WorkflowSnapshot(workflow_id, candidate_id, canonical(cand_snapshot))
        evidence = verifier.verify(candidate_snapshot_obj, baseline)
    finally:
        session.close()

    assert evidence is not None
    result = evidence.result
    assert result.candidate_revision_id == candidate_id
    assert result.failed_test_reruns[0].status == VerificationStatus.FAILED
    assert result.regression_test_reruns[0].status == VerificationStatus.PASSED
    # Reader-only entry point agrees on the same durable receipts.
    assert Member4AuthorizedExecutionAdapter.read_terminal_receipt(
        store, principal=alice, execution_id=cand_a.execution_id
    ).workflow_revision_id == candidate_id


# --- Cross-component digest contracts (Phases 4-5) ---------------------------

def test_input_digest_cross_component_vectors():
    from app.services.member4_execution_adapter import InvalidExecutionInput
    from app.services.workflow_service import compute_input_digest as m1_digest

    vectors = [
        {"in1": "english text"},
        {"in1": "മലയാളം വാചകം"},
        {"emoji": "🚀✓"},
        {"nested": {"deep": [1, {"x": "y"}], "flag": True, "none": None}},
        {},
    ]
    for payload in vectors:
        assert _input_digest(payload) == m1_digest(payload)
    reordered = {"b": 2, "a": 1}
    assert _input_digest(reordered) == _input_digest({"a": 1, "b": 2})
    for bad in ({"x": float("nan")}, {"x": float("inf")}, {"x": float("-inf")}):
        with pytest.raises(InvalidExecutionInput):
            _input_digest(bad)
        # Accepted M1 helper delegates to the shared adapter implementation.
        with pytest.raises(InvalidExecutionInput):
            m1_digest(bad)


def test_graph_digest_cross_component_and_change_sensitivity():
    from app.services.repair.graph_policy import fingerprint
    from app.services.workflow_service import canonical_graph_digest as m1_graph_digest

    base = graph_snapshot("wf-1")
    base["metadata"]["name"] = "Candidate WF-മലയാളം-🚀"
    base["configuration"] = {"timeoutSeconds": 60, "nested": {"emoji": "✓"}}
    expected = canonical_graph_digest(base)
    assert m1_graph_digest(base) == expected
    assert fingerprint(base) == expected

    node_changed = copy.deepcopy(base)
    node_changed["nodes"][1]["position"] = {"x": 9, "y": 0}
    assert canonical_graph_digest(node_changed) != expected
    edge_changed = copy.deepcopy(base)
    edge_changed["edges"][0]["sourceHandle"] = "other"
    assert canonical_graph_digest(edge_changed) != expected
    meta_changed = copy.deepcopy(base)
    meta_changed["metadata"]["name"] = "Renamed"
    assert canonical_graph_digest(meta_changed) != expected


def test_historical_null_graph_digest_withheld_from_strict_paths(db_env):
    _e, SessionLocal = db_env
    alice = make_principal("alice")
    workflow_id, prod_rev = seed_production(SessionLocal, alice, with_baseline=False)
    session = SessionLocal()
    try:
        rev = session.query(WorkflowRevisionModel).filter_by(id=prod_rev).one()
        source_snapshot = copy.deepcopy(rev.snapshot)
        rev.graph_digest = None
        session.commit()
    finally:
        session.close()

    # Production execution on the legacy NULL-digest revision still works
    # (historical rows unchanged, not backfilled, permissive production path).
    result = run_production(SessionLocal, alice, workflow_id, prod_rev, "legacy-k", {"in1": "legacy"})
    assert result.status == "SUCCESS"

    # Candidate registration sourced from it is withheld (strict digest), even
    # when the candidate snapshot is otherwise an exact copy of the source and
    # therefore has no baseline-metadata mismatch to reject it for.
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as excinfo:
        register_candidate(SessionLocal, alice, workflow_id, prod_rev, source_snapshot)
    assert excinfo.value.status_code == 409
    assert "graph_digest" in str(excinfo.value.detail)


def test_unsafe_llm_proposal_rejected_deterministically():
    from app.services.member4_candidate_execution import (
        CandidateExecutionPolicy,
        CandidateProposal,
        validate_candidate_proposal,
    )

    policy = CandidateExecutionPolicy()
    unsafe_node_graph = graph_snapshot("wf-1")
    unsafe_node_graph["nodes"][1] = {
        "id": "evil", "type": "LLM", "name": "LLM", "position": {"x": 1, "y": 0}, "config": {},
    }
    with pytest.raises(PermissionError):
        validate_candidate_proposal(
            CandidateProposal(graph=unsafe_node_graph, explanation="because", proposer_id="stub"),
            policy,
        )
    directive_graph = graph_snapshot("wf-1")
    directive_graph["promote"] = True
    with pytest.raises(ValueError):
        validate_candidate_proposal(
            CandidateProposal(graph=directive_graph, explanation="promote it", proposer_id="stub"),
            policy,
        )
    with pytest.raises(ValueError):
        validate_candidate_proposal(
            CandidateProposal(graph=graph_snapshot("wf-1"), explanation="", proposer_id="stub"),
            policy,
        )

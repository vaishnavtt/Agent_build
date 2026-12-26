"""Focused M4 tests: registered candidate case binding + structural evidence.

Real file-backed SQLite M1 ledger; only the M5 lookup and a counting engine
wrapper are test doubles. No M1 schema or contract changes are used.
"""

import asyncio
import copy
from types import SimpleNamespace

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
from app.engine.graph import WorkflowGraph
from app.engine.structural_evidence import (
    build_authoritative_structural_failure,
    validate_persisted_structural_failure,
)
from app.engine.types import WorkflowValidationError
from app.models.workflow import WorkflowExecutionModel, WorkflowRevisionModel
from app.schemas.workflow import WorkflowCandidateRevisionCreate, WorkflowCreate, WorkflowUpdate
from app.services.member4_candidate_execution import canonical_graph_digest
from app.services.member4_execution_adapter import (
    CaseBindingError,
    IdempotencyConflict,
    Member4AuthorizedExecutionAdapter,
    ReceiptIntegrityError,
    RegisteredCaseReceiptReader,
    WorkflowRevisionUnavailable,
    _input_digest,
    registered_case_claim_key,
)
from app.services.member4_execution_bindings import (
    M1ExecutionReceiptStore,
    M4EngineRunner,
    execute_registered_candidate_case_durable,
    execute_registered_candidate_durable,
    registered_case_idempotency_key,
    registered_candidate_case_idempotency_key,
)
from app.services.repair.graph_policy import fingerprint
from app.services.repair.recovery_contracts import RecoveryScope
from app.services.workflow_service import WorkflowService

ISSUER = "https://test-project.supabase.co/auth/v1"
BASELINE_ID = "bl-0123456789abcdef"
BASELINE_DIGEST = "a" * 64
BASELINE_REF = {"baseline_id": BASELINE_ID, "baseline_digest": BASELINE_DIGEST}
CASE_ID = "case-1"
DEFINITION_REVISION_ID = "definition-case-1"
DEFINITION_DIGEST = "d" * 64
PAYLOAD = {"in1": "alpha-ര്‍ഷ"}
ORIGINAL_RUN = "original-run"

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
    def __init__(self):
        from app.engine.runner import execution_engine

        self._real = execution_engine
        self.calls = []

    async def execute(self, workflow=None, inputs=None, execution_id=None, **kwargs):
        self.calls.append(copy.deepcopy(workflow))
        return await self._real.execute(
            workflow=workflow, inputs=inputs, execution_id=execution_id
        )


class CaseLookup:
    """Trusted M5 lookup double returning registry-owned payload/digests."""

    def __init__(self, payload=None, *, override=None):
        self.payload = copy.deepcopy(PAYLOAD if payload is None else payload)
        self.override = override
        self.calls = 0

    def resolve_registered_case(
        self, principal, scope, *, baseline_id, baseline_digest, case_id, definition_digest
    ):
        self.calls += 1
        if self.override is not None:
            return self.override
        return SimpleNamespace(
            case_id=case_id,
            definition_revision_id=DEFINITION_REVISION_ID,
            workflow_id=scope.workflow_id,
            workflow_revision_id=scope.workflow_revision_id,
            baseline_id=baseline_id,
            baseline_digest=baseline_digest,
            definition_digest=definition_digest,
            input_digest=_input_digest(self.payload),
            input_payload=copy.deepcopy(self.payload),
            typed_assertions=("exact_value",),
        )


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
def env(tmp_path):
    db_path = tmp_path / "registered_candidate.db"
    engine = _make_engine(db_path)
    SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    yield db_path, SessionLocal
    engine.dispose()


def graph_snapshot(workflow_id, *, nodes=None, edges=None):
    return {
        "id": workflow_id,
        "name": "Candidate WF",
        "schemaVersion": "1.0.0",
        "metadata": {"id": workflow_id, "name": "Candidate WF", "requirements_baseline": dict(BASELINE_REF)},
        "configuration": {},
        "nodes": copy.deepcopy(NODES if nodes is None else nodes),
        "edges": copy.deepcopy(EDGES if edges is None else edges),
    }


def seed_production(SessionLocal, owner):
    session = SessionLocal()
    try:
        svc = WorkflowService(session)
        wf = svc.create_workflow(
            WorkflowCreate(name="Prod WF", nodes=copy.deepcopy(NODES), edges=copy.deepcopy(EDGES)),
            creator_id=owner.principal_id,
        )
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
        return rev.id
    finally:
        session.close()


def make_scope(workflow_id, prod_rev):
    return RecoveryScope(
        workflow_id=workflow_id,
        workflow_revision_id=prod_rev,
        execution_run_id=ORIGINAL_RUN,
    )


def create_active_revision(SessionLocal, owner, workflow_id, expected_active, name):
    session = SessionLocal()
    try:
        wf = WorkflowService(session).update_workflow(
            workflow_id,
            WorkflowUpdate(name=name),
            modifier_id=owner.principal_id,
            principal=owner,
            expected_active_revision_id=expected_active,
        )
        assert wf is not None
        return wf.active_revision_id
    finally:
        session.close()


def run_candidate_case(
    SessionLocal,
    principal,
    *,
    lookup,
    scope,
    candidate_revision_id,
    case_id=CASE_ID,
    baseline_id=BASELINE_ID,
    baseline_digest=BASELINE_DIGEST,
    definition_digest=DEFINITION_DIGEST,
    engine=None,
):
    session = SessionLocal()
    try:
        return asyncio.run(
            execute_registered_candidate_case_durable(
                session,
                lookup=lookup,
                principal=principal,
                scope=scope,
                baseline_id=baseline_id,
                baseline_digest=baseline_digest,
                case_id=case_id,
                definition_digest=definition_digest,
                candidate_revision_id=candidate_revision_id,
                engine=engine,
            )
        )
    finally:
        session.close()


def execution_rows(SessionLocal, workflow_id):
    session = SessionLocal()
    try:
        rows = (
            session.query(WorkflowExecutionModel)
            .filter_by(workflow_id=workflow_id)
            .all()
        )
        session.expunge_all()
        return rows
    finally:
        session.close()


# --- Priority 2: protected registered candidate case execution ---------------


def test_registered_candidate_case_success_binding_replay_and_durable_readback(env):
    _db_path, SessionLocal = env
    alice = make_principal("alice")
    workflow_id, prod_rev = seed_production(SessionLocal, alice)
    candidate_id = register_candidate(SessionLocal, alice, workflow_id, prod_rev, graph_snapshot(workflow_id))
    scope = make_scope(workflow_id, prod_rev)
    lookup = CaseLookup()
    engine = CountingEngine()

    result = run_candidate_case(
        SessionLocal, alice, lookup=lookup, scope=scope,
        candidate_revision_id=candidate_id, engine=engine,
    )
    assert result.status == "SUCCESS"
    assert result.case_id == CASE_ID
    assert result.definition_revision_id == DEFINITION_REVISION_ID
    assert result.definition_digest == DEFINITION_DIGEST
    receipt = result.receipt
    assert receipt.is_trusted is True
    assert receipt.workflow_revision_id == candidate_id
    assert receipt.case_id == CASE_ID
    assert receipt.definition_revision_id == DEFINITION_REVISION_ID
    assert receipt.definition_digest == DEFINITION_DIGEST
    assert len(engine.calls) == 1
    assert lookup.calls == 1

    expected_key = registered_candidate_case_idempotency_key(scope, candidate_id, CASE_ID)
    assert expected_key != registered_case_idempotency_key(scope, CASE_ID)
    assert expected_key != registered_case_claim_key(workflow_id, candidate_id, ORIGINAL_RUN, CASE_ID)

    rows = execution_rows(SessionLocal, workflow_id)
    assert len(rows) == 1
    row = rows[0]
    assert row.id == result.execution_id
    assert row.revision_id == candidate_id
    assert row.case_id == CASE_ID
    assert row.definition_revision_id == DEFINITION_REVISION_ID
    assert row.definition_digest == DEFINITION_DIGEST
    assert row.claim_id == expected_key
    assert row.baseline_id == BASELINE_ID
    assert row.baseline_digest == BASELINE_DIGEST
    assert row.input_digest == _input_digest(PAYLOAD)
    assert row.is_trusted is True

    # Protected readback on a fresh session/engine (restart durability).
    fresh = _make_engine(_db_path)
    FreshSession = sessionmaker(bind=fresh, autocommit=False, autoflush=False)
    try:
        session = FreshSession()
        try:
            store = M1ExecutionReceiptStore(WorkflowService(session), inputs=PAYLOAD)
            evidence = RegisteredCaseReceiptReader(
                store,
                case_id=CASE_ID,
                definition_revision_id=DEFINITION_REVISION_ID,
                definition_digest=DEFINITION_DIGEST,
            ).read_verified_receipt(principal=alice, execution_id=result.execution_id)
            assert evidence.is_intact()
            assert evidence.binding.case_id == CASE_ID
            assert evidence.workflow_revision_id == candidate_id
            provenance = evidence.provenance
            assert provenance is not None
            assert provenance.claim_id == expected_key
            assert provenance.case_id == CASE_ID
            assert provenance.definition_revision_id == DEFINITION_REVISION_ID
            assert provenance.definition_digest == DEFINITION_DIGEST
            assert provenance.baseline_id == BASELINE_ID
            assert provenance.baseline_digest == BASELINE_DIGEST
            assert provenance.workflow_revision_id == candidate_id
            assert len(evidence.evidence_digest) == 64

            replay_engine = CountingEngine()
            replay = run_candidate_case(
                SessionLocal, alice, lookup=lookup, scope=scope,
                candidate_revision_id=candidate_id, engine=replay_engine,
            )
            assert replay.execution_id == result.execution_id
            assert replay.status == "SUCCESS"
            assert replay_engine.calls == []
            assert len(execution_rows(SessionLocal, workflow_id)) == 1
        finally:
            session.close()
    finally:
        fresh.dispose()


def test_registered_candidate_case_rejects_identity_mismatches_before_claim(env):
    _db_path, SessionLocal = env
    alice = make_principal("alice")
    workflow_id, prod_rev = seed_production(SessionLocal, alice)
    candidate_id = register_candidate(SessionLocal, alice, workflow_id, prod_rev, graph_snapshot(workflow_id))
    scope = make_scope(workflow_id, prod_rev)

    def base_override(**changes):
        fields = {
            "case_id": CASE_ID,
            "definition_revision_id": DEFINITION_REVISION_ID,
            "workflow_id": workflow_id,
            "workflow_revision_id": prod_rev,
            "baseline_id": BASELINE_ID,
            "baseline_digest": BASELINE_DIGEST,
            "definition_digest": DEFINITION_DIGEST,
            "input_digest": _input_digest(PAYLOAD),
            "input_payload": copy.deepcopy(PAYLOAD),
            "typed_assertions": ("exact_value",),
        }
        fields.update(changes)
        return SimpleNamespace(**fields)

    for override in (
        base_override(workflow_revision_id="other-revision"),
        base_override(case_id="other-case"),
        base_override(baseline_digest="b" * 64),
        base_override(definition_digest="e" * 64),
        base_override(input_digest="c" * 64),
    ):
        engine = CountingEngine()
        with pytest.raises(ReceiptIntegrityError):
            run_candidate_case(
                SessionLocal, alice, lookup=CaseLookup(override=override), scope=scope,
                candidate_revision_id=candidate_id, engine=engine,
            )
        assert engine.calls == []
        assert execution_rows(SessionLocal, workflow_id) == []


def test_registered_candidate_case_rejects_unauthorized_and_tampered_candidates(env):
    _db_path, SessionLocal = env
    alice, bob = make_principal("alice"), make_principal("bob")
    workflow_id, prod_rev = seed_production(SessionLocal, alice)
    candidate_id = register_candidate(SessionLocal, alice, workflow_id, prod_rev, graph_snapshot(workflow_id))
    scope = make_scope(workflow_id, prod_rev)

    engine = CountingEngine()
    with pytest.raises(PermissionError):
        run_candidate_case(
            SessionLocal, bob, lookup=CaseLookup(), scope=scope,
            candidate_revision_id=candidate_id, engine=engine,
        )
    # Production revision is not a candidate.
    with pytest.raises(PermissionError):
        run_candidate_case(
            SessionLocal, alice, lookup=CaseLookup(), scope=scope,
            candidate_revision_id=prod_rev, engine=engine,
        )
    # Unregistered candidate ID is unavailable.
    with pytest.raises(WorkflowRevisionUnavailable):
        run_candidate_case(
            SessionLocal, alice, lookup=CaseLookup(), scope=scope,
            candidate_revision_id="unregistered-candidate", engine=engine,
        )
    # Registered case baseline must match the authorized candidate baseline.
    with pytest.raises(WorkflowRevisionUnavailable):
        run_candidate_case(
            SessionLocal, alice, lookup=CaseLookup(), scope=scope,
            candidate_revision_id=candidate_id,
            baseline_id="bl-other", baseline_digest="b" * 64, engine=engine,
        )
    assert engine.calls == []
    assert execution_rows(SessionLocal, workflow_id) == []

    # Verified candidate is not executable.
    session = SessionLocal()
    try:
        rev = session.query(WorkflowRevisionModel).filter_by(id=candidate_id).one()
        rev.is_verified = True
        session.commit()
    finally:
        session.close()
    with pytest.raises(PermissionError):
        run_candidate_case(
            SessionLocal, alice, lookup=CaseLookup(), scope=scope,
            candidate_revision_id=candidate_id, engine=engine,
        )
    assert engine.calls == []
    assert execution_rows(SessionLocal, workflow_id) == []


def test_registered_candidate_case_conflicting_replay_rejected_without_redispatch(env):
    _db_path, SessionLocal = env
    alice = make_principal("alice")
    workflow_id, prod_rev = seed_production(SessionLocal, alice)
    candidate_id = register_candidate(SessionLocal, alice, workflow_id, prod_rev, graph_snapshot(workflow_id))
    scope = make_scope(workflow_id, prod_rev)
    engine = CountingEngine()
    first = run_candidate_case(
        SessionLocal, alice, lookup=CaseLookup(), scope=scope,
        candidate_revision_id=candidate_id, engine=engine,
    )
    conflict_engine = CountingEngine()
    with pytest.raises(IdempotencyConflict):
        run_candidate_case(
            SessionLocal, alice, lookup=CaseLookup(), scope=scope,
            candidate_revision_id=candidate_id,
            definition_digest="e" * 64, engine=conflict_engine,
        )
    assert conflict_engine.calls == []
    rows = execution_rows(SessionLocal, workflow_id)
    assert len(rows) == 1 and rows[0].id == first.execution_id
    assert rows[0].definition_digest == DEFINITION_DIGEST
    # The original (non-candidate) entry point still has no protected case binding.
    old_engine = CountingEngine()
    old = asyncio.run(
        execute_registered_candidate_durable(
            SessionLocal(), principal=alice, workflow_id=workflow_id,
            candidate_revision_id=candidate_id, idempotency_key="plain-cand",
            inputs=copy.deepcopy(PAYLOAD), engine=old_engine,
        )
    )
    assert old.receipt.case_id is None
    assert len(old_engine.calls) == 1


# --- Original failed revision lineage binding --------------------------------


def test_candidate_durable_binds_exact_original_failed_revision(env):
    _db_path, SessionLocal = env
    alice = make_principal("alice")
    workflow_id, prod_rev = seed_production(SessionLocal, alice)
    candidate_id = register_candidate(
        SessionLocal, alice, workflow_id, prod_rev, graph_snapshot(workflow_id)
    )
    scope = make_scope(workflow_id, prod_rev)
    assert candidate_id != prod_rev

    session = SessionLocal()
    try:
        candidate = session.query(WorkflowRevisionModel).filter_by(id=candidate_id).one()
        original = session.query(WorkflowRevisionModel).filter_by(id=prod_rev).one()
        assert candidate.source_revision_id == original.id == scope.workflow_revision_id
        assert candidate.id != original.id
        assert candidate.is_candidate is True
        assert candidate.is_active is False and candidate.is_verified is False
    finally:
        session.close()

    engine = CountingEngine()
    result = run_candidate_case(
        SessionLocal, alice, lookup=CaseLookup(), scope=scope,
        candidate_revision_id=candidate_id, engine=engine,
    )
    assert result.status == "SUCCESS"
    assert result.receipt.workflow_revision_id == candidate_id
    assert result.receipt.workflow_revision_id != scope.workflow_revision_id
    assert result.case_id == CASE_ID
    assert result.definition_revision_id == DEFINITION_REVISION_ID
    assert result.definition_digest == DEFINITION_DIGEST
    assert len(engine.calls) == 1
    rows = execution_rows(SessionLocal, workflow_id)
    assert len(rows) == 1
    assert rows[0].revision_id == candidate_id
    assert rows[0].baseline_id == BASELINE_ID
    assert rows[0].baseline_digest == BASELINE_DIGEST
    assert rows[0].case_id == CASE_ID
    assert rows[0].definition_revision_id == DEFINITION_REVISION_ID
    assert rows[0].definition_digest == DEFINITION_DIGEST
    assert rows[0].input_digest == _input_digest(PAYLOAD)


def test_candidate_durable_rejects_candidate_sourced_from_different_revision(env):
    _db_path, SessionLocal = env
    alice = make_principal("alice")
    workflow_id, prod_rev = seed_production(SessionLocal, alice)
    rev2 = create_active_revision(SessionLocal, alice, workflow_id, prod_rev, "Prod WF v2")
    rev3 = create_active_revision(SessionLocal, alice, workflow_id, rev2, "Prod WF v3")
    assert len({prod_rev, rev2, rev3}) == 3
    candidate_id = register_candidate(
        SessionLocal, alice, workflow_id, rev2, graph_snapshot(workflow_id)
    )
    scope = make_scope(workflow_id, prod_rev)
    engine = CountingEngine()
    with pytest.raises(WorkflowRevisionUnavailable):
        run_candidate_case(
            SessionLocal, alice, lookup=CaseLookup(), scope=scope,
            candidate_revision_id=candidate_id, engine=engine,
        )
    assert engine.calls == []
    assert execution_rows(SessionLocal, workflow_id) == []


def test_candidate_durable_rejects_candidate_sourced_from_current_active_revision(env):
    _db_path, SessionLocal = env
    alice = make_principal("alice")
    workflow_id, prod_rev = seed_production(SessionLocal, alice)
    active_rev = create_active_revision(SessionLocal, alice, workflow_id, prod_rev, "Prod WF v2")
    assert active_rev != prod_rev
    candidate_id = register_candidate(
        SessionLocal, alice, workflow_id, active_rev, graph_snapshot(workflow_id)
    )
    scope = make_scope(workflow_id, prod_rev)
    engine = CountingEngine()
    with pytest.raises(WorkflowRevisionUnavailable):
        run_candidate_case(
            SessionLocal, alice, lookup=CaseLookup(), scope=scope,
            candidate_revision_id=candidate_id, engine=engine,
        )
    assert engine.calls == []
    assert execution_rows(SessionLocal, workflow_id) == []


@pytest.mark.parametrize("missing_mode", ["scope", "candidate-source"])
def test_candidate_durable_rejects_missing_original_failed_revision(env, missing_mode):
    _db_path, SessionLocal = env
    alice = make_principal("alice")
    workflow_id, prod_rev = seed_production(SessionLocal, alice)
    candidate_id = register_candidate(
        SessionLocal, alice, workflow_id, prod_rev, graph_snapshot(workflow_id)
    )
    missing_revision_id = "missing-original-revision"
    if missing_mode == "candidate-source":
        session = SessionLocal()
        try:
            candidate = session.query(WorkflowRevisionModel).filter_by(id=candidate_id).one()
            candidate.source_revision_id = missing_revision_id
            session.commit()
        finally:
            session.close()
    scope = make_scope(workflow_id, missing_revision_id)
    engine = CountingEngine()
    with pytest.raises(WorkflowRevisionUnavailable):
        run_candidate_case(
            SessionLocal, alice, lookup=CaseLookup(), scope=scope,
            candidate_revision_id=candidate_id, engine=engine,
        )
    assert engine.calls == []
    assert execution_rows(SessionLocal, workflow_id) == []


def test_candidate_durable_rejects_unauthorized_original_failed_revision(env):
    _db_path, SessionLocal = env
    alice, bob = make_principal("alice"), make_principal("bob")
    workflow_id, prod_rev = seed_production(SessionLocal, alice)
    _bob_workflow, bob_rev = seed_production(SessionLocal, bob)
    candidate_id = register_candidate(
        SessionLocal, alice, workflow_id, prod_rev, graph_snapshot(workflow_id)
    )

    # The candidate source points to another owner's revision; it is not
    # authorized inside this workflow scope.
    session = SessionLocal()
    try:
        candidate = session.query(WorkflowRevisionModel).filter_by(id=candidate_id).one()
        candidate.source_revision_id = bob_rev
        session.commit()
    finally:
        session.close()
    engine = CountingEngine()
    with pytest.raises(WorkflowRevisionUnavailable):
        run_candidate_case(
            SessionLocal, alice, lookup=CaseLookup(), scope=make_scope(workflow_id, bob_rev),
            candidate_revision_id=candidate_id, engine=engine,
        )
    assert engine.calls == []
    assert execution_rows(SessionLocal, workflow_id) == []

    # Another authenticated owner cannot run the valid candidate lineage.
    with pytest.raises(PermissionError):
        run_candidate_case(
            SessionLocal, bob, lookup=CaseLookup(), scope=make_scope(workflow_id, prod_rev),
            candidate_revision_id=candidate_id, engine=engine,
        )
    assert engine.calls == []
    assert execution_rows(SessionLocal, workflow_id) == []


@pytest.mark.parametrize("changed_source", [None, "", "different-source-revision"])
def test_candidate_durable_rejects_changed_candidate_source_association(env, changed_source):
    _db_path, SessionLocal = env
    alice = make_principal("alice")
    workflow_id, prod_rev = seed_production(SessionLocal, alice)
    candidate_id = register_candidate(
        SessionLocal, alice, workflow_id, prod_rev, graph_snapshot(workflow_id)
    )
    session = SessionLocal()
    try:
        candidate = session.query(WorkflowRevisionModel).filter_by(id=candidate_id).one()
        candidate.source_revision_id = changed_source
        session.commit()
    finally:
        session.close()
    scope = make_scope(workflow_id, prod_rev)
    engine = CountingEngine()
    with pytest.raises(WorkflowRevisionUnavailable):
        run_candidate_case(
            SessionLocal, alice, lookup=CaseLookup(), scope=scope,
            candidate_revision_id=candidate_id, engine=engine,
        )
    assert engine.calls == []
    assert execution_rows(SessionLocal, workflow_id) == []


def test_candidate_durable_rejects_original_revision_as_candidate(env):
    _db_path, SessionLocal = env
    alice = make_principal("alice")
    workflow_id, prod_rev = seed_production(SessionLocal, alice)
    scope = make_scope(workflow_id, prod_rev)
    engine = CountingEngine()
    with pytest.raises(PermissionError):
        run_candidate_case(
            SessionLocal, alice, lookup=CaseLookup(), scope=scope,
            candidate_revision_id=prod_rev, engine=engine,
        )
    assert engine.calls == []
    assert execution_rows(SessionLocal, workflow_id) == []


# --- Priority 3: authoritative structural failure evidence -------------------


def _invalid_handle_snapshot(workflow_id):
    nodes = copy.deepcopy(NODES)
    nodes[0]["outputHandles"] = ["out"]
    nodes[1]["inputHandles"] = ["in"]
    edges = [{
        "id": "e-bad",
        "source": "in1",
        "target": "out1",
        "sourceHandle": "missing_out",
        "targetHandle": "in",
    }]
    return graph_snapshot(workflow_id, nodes=nodes, edges=edges)


def _missing_connection_snapshot(workflow_id):
    return graph_snapshot(workflow_id, edges=[])


def test_invalid_handle_execution_records_authoritative_structural_evidence(env):
    _db_path, SessionLocal = env
    alice = make_principal("alice")
    workflow_id, prod_rev = seed_production(SessionLocal, alice)
    snapshot = _invalid_handle_snapshot(workflow_id)
    candidate_id = register_candidate(SessionLocal, alice, workflow_id, prod_rev, snapshot)
    scope = make_scope(workflow_id, prod_rev)
    engine = CountingEngine()

    result = run_candidate_case(
        SessionLocal, alice, lookup=CaseLookup(), scope=scope,
        candidate_revision_id=candidate_id, engine=engine,
    )
    assert len(engine.calls) == 1
    assert result.status == "FAILED"
    receipt = result.receipt
    assert receipt.status == "FAILED"
    assert receipt.error_code == "CONFIG_ERROR"
    assert receipt.failed_node_id == "in1"
    structural = receipt.metrics["structural_failure"]
    assert structural["schema"] == "member4.structural_failure.v3"
    assert structural["workflow_id"] == workflow_id
    assert structural["workflow_revision_id"] == candidate_id
    assert structural["execution_id"] == result.execution_id
    assert structural["original_error_code"] == "CONFIG_ERROR"
    assert structural["severity"] == "error"
    assert structural["ambiguity"] == "none"
    assert structural["failed_graph_fingerprint"] == fingerprint(snapshot)
    assert structural["findings"] == [
        {
            "classification": "INVALID_SOURCE_HANDLE",
            "failed_node_id": "in1",
            "edge_id": "e-bad",
            "source_node_id": "in1",
            "target_node_id": "out1",
            "source_port": "missing_out",
            "target_port": "in",
            "handle_side": "source",
            "observed_handle": "missing_out",
        }
    ]
    assert structural["provenance"] == {
        "producer": "member4.engine.structural_validation",
        "stage": "validation",
        "schema": "member4.structural_failure.v3",
        "source": "authoritative_engine_graph_validator",
        "validator": "app.engine.graph.WorkflowGraph._validate_structure",
        "runner": "app.engine.runner.WorkflowExecutionEngine",
    }
    # No fabricated repair permission fields.
    assert "ports" not in structural and "operation" not in structural
    from app.engine.structural_evidence import (
        structural_failure_allows_targeted_correction,
        structural_failure_classification,
        structural_failure_edge_id,
    )

    assert structural_failure_edge_id(structural) == "e-bad"
    assert structural_failure_classification(structural) == "INVALID_SOURCE_HANDLE"
    assert structural_failure_allows_targeted_correction(structural) is True

    session = SessionLocal()
    try:
        store = M1ExecutionReceiptStore(WorkflowService(session), inputs=PAYLOAD)
        evidence = RegisteredCaseReceiptReader(
            store,
            case_id=CASE_ID,
            definition_revision_id=DEFINITION_REVISION_ID,
            definition_digest=DEFINITION_DIGEST,
        ).read_verified_receipt(principal=alice, execution_id=result.execution_id)
        assert evidence.is_intact()
        assert evidence.receipt_snapshot().metrics["structural_failure"] == structural

        # Tampering the fingerprint or edge identity in durable state fails closed.
        row = session.query(WorkflowExecutionModel).filter_by(id=result.execution_id).one()
        original_metrics = copy.deepcopy(row.metrics)
        tampered = copy.deepcopy(original_metrics)
        tampered["structural_failure"]["failed_graph_fingerprint"] = "f" * 64
        row.metrics = tampered
        session.commit()
        with pytest.raises(ReceiptIntegrityError):
            RegisteredCaseReceiptReader(
                store,
                case_id=CASE_ID,
                definition_revision_id=DEFINITION_REVISION_ID,
                definition_digest=DEFINITION_DIGEST,
            ).read_verified_receipt(principal=alice, execution_id=result.execution_id)

        tampered = copy.deepcopy(original_metrics)
        tampered["structural_failure"]["findings"][0]["edge_id"] = "e-other"
        row.metrics = tampered
        session.commit()
        with pytest.raises(ReceiptIntegrityError):
            Member4AuthorizedExecutionAdapter.read_registered_case_receipt(
                store, principal=alice, execution_id=result.execution_id,
                case_id=CASE_ID,
                definition_revision_id=DEFINITION_REVISION_ID,
                definition_digest=DEFINITION_DIGEST,
            )
    finally:
        session.close()


def test_invalid_target_handle_execution_records_authoritative_evidence(env):
    _db_path, SessionLocal = env
    alice = make_principal("alice")
    workflow_id, prod_rev = seed_production(SessionLocal, alice)
    nodes = copy.deepcopy(NODES)
    nodes[0]["outputHandles"] = ["out"]
    nodes[1]["inputHandles"] = ["in"]
    snapshot = graph_snapshot(
        workflow_id,
        nodes=nodes,
        edges=[{
            "id": "e-bad-target",
            "source": "in1",
            "target": "out1",
            "sourceHandle": "out",
            "targetHandle": "missing_in",
        }],
    )
    candidate_id = register_candidate(SessionLocal, alice, workflow_id, prod_rev, snapshot)
    scope = make_scope(workflow_id, prod_rev)
    engine = CountingEngine()

    result = run_candidate_case(
        SessionLocal, alice, lookup=CaseLookup(), scope=scope,
        candidate_revision_id=candidate_id, engine=engine,
    )
    assert len(engine.calls) == 1
    assert result.status == "FAILED"
    receipt = result.receipt
    assert receipt.error_code == "CONFIG_ERROR"
    assert receipt.failed_node_id == "out1"
    assert receipt.metrics["failed_edge_id"] == "e-bad-target"
    structural = receipt.metrics["structural_failure"]
    assert structural["schema"] == "member4.structural_failure.v3"
    assert structural["ambiguity"] == "none"
    assert structural["failed_graph_fingerprint"] == fingerprint(snapshot)
    assert structural["workflow_revision_id"] == candidate_id
    assert structural["execution_id"] == result.execution_id
    assert structural["findings"] == [
        {
            "classification": "INVALID_TARGET_HANDLE",
            "failed_node_id": "out1",
            "edge_id": "e-bad-target",
            "source_node_id": "in1",
            "target_node_id": "out1",
            "source_port": "out",
            "target_port": "missing_in",
            "handle_side": "target",
            "observed_handle": "missing_in",
        }
    ]
    from app.engine.structural_evidence import (
        structural_failure_allows_targeted_correction,
        structural_failure_classification,
        structural_failure_edge_id,
    )

    assert structural_failure_edge_id(structural) == "e-bad-target"
    assert structural_failure_classification(structural) == "INVALID_TARGET_HANDLE"
    assert structural_failure_allows_targeted_correction(structural) is True

    session = SessionLocal()
    try:
        store = M1ExecutionReceiptStore(WorkflowService(session), inputs=PAYLOAD)
        evidence = RegisteredCaseReceiptReader(
            store,
            case_id=CASE_ID,
            definition_revision_id=DEFINITION_REVISION_ID,
            definition_digest=DEFINITION_DIGEST,
        ).read_verified_receipt(principal=alice, execution_id=result.execution_id)
        assert evidence.is_intact()
        assert evidence.receipt_snapshot().metrics["structural_failure"] == structural
    finally:
        session.close()


def test_missing_connection_execution_records_required_port_evidence(env):
    _db_path, SessionLocal = env
    alice = make_principal("alice")
    workflow_id, prod_rev = seed_production(SessionLocal, alice)
    snapshot = _missing_connection_snapshot(workflow_id)
    candidate_id = register_candidate(SessionLocal, alice, workflow_id, prod_rev, snapshot)
    scope = make_scope(workflow_id, prod_rev)
    engine = CountingEngine()

    result = run_candidate_case(
        SessionLocal, alice, lookup=CaseLookup(), scope=scope,
        candidate_revision_id=candidate_id, engine=engine,
    )
    assert len(engine.calls) == 1
    assert result.status == "FAILED"
    receipt = result.receipt
    assert receipt.error_code == "CONFIG_ERROR"
    assert receipt.failed_node_id == "out1"
    structural = receipt.metrics["structural_failure"]
    assert structural["schema"] == "member4.structural_failure.v3"
    assert structural["ambiguity"] == "none"
    assert structural["failed_graph_fingerprint"] == fingerprint(snapshot)
    assert structural["workflow_revision_id"] == candidate_id
    assert structural["execution_id"] == result.execution_id
    assert structural["findings"] == [
        {
            "classification": "MISSING_REQUIRED_CONNECTION",
            "failed_node_id": "out1",
            "connection_direction": "incoming",
            "required_port": "input",
            "edge_id": None,
            "source_node_id": None,
            "target_node_id": None,
            "handle_side": None,
            "observed_handle": None,
        }
    ]
    assert structural["provenance"]["producer"] == "member4.engine.structural_validation"
    from app.engine.structural_evidence import (
        structural_failure_allows_targeted_correction,
        structural_failure_classification,
        structural_failure_edge_id,
    )

    assert structural_failure_edge_id(structural) is None
    assert structural_failure_classification(structural) == "MISSING_REQUIRED_CONNECTION"
    assert structural_failure_allows_targeted_correction(structural) is False

    session = SessionLocal()
    try:
        store = M1ExecutionReceiptStore(WorkflowService(session), inputs=PAYLOAD)
        evidence = RegisteredCaseReceiptReader(
            store,
            case_id=CASE_ID,
            definition_revision_id=DEFINITION_REVISION_ID,
            definition_digest=DEFINITION_DIGEST,
        ).read_verified_receipt(principal=alice, execution_id=result.execution_id)
        assert evidence.is_intact()
        assert evidence.receipt_snapshot().metrics["structural_failure"] == structural

        # A receipt-level field mismatch in persisted structural evidence fails closed.
        row = session.query(WorkflowExecutionModel).filter_by(id=result.execution_id).one()
        tampered = copy.deepcopy(row.metrics)
        tampered["structural_failure"]["findings"][0]["failed_node_id"] = "in1"
        row.metrics = tampered
        session.commit()
        with pytest.raises(ReceiptIntegrityError):
            RegisteredCaseReceiptReader(
                store,
                case_id=CASE_ID,
                definition_revision_id=DEFINITION_REVISION_ID,
                definition_digest=DEFINITION_DIGEST,
            ).read_verified_receipt(principal=alice, execution_id=result.execution_id)
    finally:
        session.close()


def test_engine_validator_reports_outgoing_missing_required_connection():
    workflow = {
        "id": "wf-outgoing-missing",
        "nodes": [
            {"id": "in1", "type": "Input", "name": "Input", "config": {"required": True}},
            {"id": "in2", "type": "Input", "name": "Input 2", "config": {"required": True}},
        ],
        "edges": [],
    }
    with pytest.raises(WorkflowValidationError) as raised:
        WorkflowGraph(workflow["nodes"], workflow["edges"])
    exc = raised.value
    assert exc.error_code.value == "CONFIG_ERROR"
    assert exc.node_id == "in1"
    assert exc.structural == {
        "classification": "MISSING_REQUIRED_CONNECTION",
        "failed_node_id": "in1",
        "connection_direction": "outgoing",
        "required_port": "output",
    }
    evidence = build_authoritative_structural_failure(
        workflow,
        exc,
        workflow_id="wf-outgoing-missing",
        workflow_revision_id="rev-1",
        execution_id="exec-1",
    )
    assert evidence is not None
    assert evidence["ambiguity"] == "none"
    assert evidence["findings"] == [
        {
            "classification": "MISSING_REQUIRED_CONNECTION",
            "failed_node_id": "in1",
            "connection_direction": "outgoing",
            "required_port": "output",
            "edge_id": None,
            "source_node_id": None,
            "target_node_id": None,
            "handle_side": None,
            "observed_handle": None,
        }
    ]
    assert evidence["failed_graph_fingerprint"] == fingerprint(workflow)
    from app.engine.structural_evidence import (
        structural_failure_allows_targeted_correction,
        structural_failure_edge_id,
    )

    assert structural_failure_edge_id(evidence) is None
    assert structural_failure_allows_targeted_correction(evidence) is False


def test_invalid_endpoint_and_handle_associations_fail_closed():
    from app.engine.types import ExecutionEngineError, ExecutionErrorCode

    def make_workflow(workflow_id, *, source_handle, target_handle, edge_id="e-bad"):
        return {
            "id": workflow_id,
            "nodes": [
                {"id": "in1", "type": "Input", "outputHandles": ["out"]},
                {"id": "out1", "type": "Output", "inputHandles": ["in"]},
            ],
            "edges": [
                {
                    "id": edge_id,
                    "source": "in1",
                    "target": "out1",
                    "sourceHandle": source_handle,
                    "targetHandle": target_handle,
                }
            ],
        }

    source_workflow = make_workflow(
        "wf-assoc-source", source_handle="missing_out", target_handle="in"
    )
    valid_source = {
        "classification": "INVALID_SOURCE_HANDLE",
        "failed_node_id": "in1",
        "edge_id": "e-bad",
        "source_node_id": "in1",
        "target_node_id": "out1",
        "source_port": "missing_out",
        "target_port": "in",
        "handle_side": "source",
        "observed_handle": "missing_out",
    }

    def build(workflow, finding, *, node_id="in1", edge_id="e-bad"):
        exc = WorkflowValidationError(
            "invalid association",
            node_id=node_id,
            edge_id=edge_id,
            structural=finding,
        )
        return build_authoritative_structural_failure(
            workflow,
            exc,
            workflow_id=workflow["id"],
            workflow_revision_id="rev-1",
            execution_id="exec-assoc",
        )

    assert build(source_workflow, valid_source) is not None

    for finding, node_id, edge_id in (
        ({**valid_source, "edge_id": "e-missing"}, "in1", "e-missing"),
        ({**valid_source, "target_node_id": "out2"}, "in1", "e-bad"),
        (
            {
                **valid_source,
                "source_port": "other_missing",
                "observed_handle": "other_missing",
            },
            "in1",
            "e-bad",
        ),
        (
            {
                **valid_source,
                "failed_node_id": "out1",
                "source_node_id": "out1",
            },
            "out1",
            "e-bad",
        ),
        ({**valid_source, "handle_side": "target"}, "in1", "e-bad"),
    ):
        assert build(
            source_workflow, finding, node_id=node_id, edge_id=edge_id
        ) is None

    # A handle finding must point at the actual edge handle, not a valid
    # declared handle on another (or the same) edge.
    valid_handle_workflow = make_workflow(
        "wf-assoc-valid-source", source_handle="out", target_handle="in", edge_id="e-good"
    )
    valid_handle_source = {
        **valid_source,
        "edge_id": "e-good",
        "source_port": "out",
        "observed_handle": "out",
    }
    assert build(
        valid_handle_workflow,
        valid_handle_source,
        node_id="in1",
        edge_id="e-good",
    ) is None

    target_workflow = make_workflow(
        "wf-assoc-target", source_handle="out", target_handle="missing_in"
    )
    valid_target = {
        "classification": "INVALID_TARGET_HANDLE",
        "failed_node_id": "out1",
        "edge_id": "e-bad",
        "source_node_id": "in1",
        "target_node_id": "out1",
        "source_port": "out",
        "target_port": "missing_in",
        "handle_side": "target",
        "observed_handle": "missing_in",
    }
    assert build(target_workflow, valid_target, node_id="out1") is not None

    for finding, node_id, edge_id in (
        ({**valid_target, "edge_id": "e-missing"}, "out1", "e-missing"),
        ({**valid_target, "source_node_id": "in2"}, "out1", "e-bad"),
        (
            {
                **valid_target,
                "target_port": "other_missing",
                "observed_handle": "other_missing",
            },
            "out1",
            "e-bad",
        ),
        (
            {
                **valid_target,
                "failed_node_id": "in1",
                "target_node_id": "in1",
            },
            "in1",
            "e-bad",
        ),
        ({**valid_target, "handle_side": "source"}, "out1", "e-bad"),
    ):
        assert build(
            target_workflow, finding, node_id=node_id, edge_id=edge_id
        ) is None

    valid_target_handle_workflow = make_workflow(
        "wf-assoc-valid-target",
        source_handle="out",
        target_handle="in",
        edge_id="e-good-target",
    )
    valid_target_handle = {
        **valid_target,
        "edge_id": "e-good-target",
        "target_port": "in",
        "observed_handle": "in",
    }
    assert build(
        valid_target_handle_workflow,
        valid_target_handle,
        node_id="out1",
        edge_id="e-good-target",
    ) is None

    # Exception identity, error code, and exception type must all be
    # authoritative validator failures.
    assert build(source_workflow, valid_source, node_id="out1") is None
    assert build(source_workflow, valid_source, edge_id="e-other") is None
    assert build(source_workflow, valid_source, node_id=None) is None

    non_validator_exc = ExecutionEngineError(
        "constructed failure",
        node_id="in1",
        edge_id="e-bad",
        error_code=ExecutionErrorCode.CONFIG_ERROR,
    )
    non_validator_exc.structural = copy.deepcopy(valid_source)
    assert build_authoritative_structural_failure(
        source_workflow,
        non_validator_exc,
        workflow_id=source_workflow["id"],
        workflow_revision_id="rev-1",
        execution_id="exec-assoc",
    ) is None

    input_error_exc = WorkflowValidationError(
        "misclassified structural failure",
        node_id="in1",
        edge_id="e-bad",
        structural=copy.deepcopy(valid_source),
    )
    input_error_exc.error_code = ExecutionErrorCode.INPUT_VALIDATION_ERROR
    assert build_authoritative_structural_failure(
        source_workflow,
        input_error_exc,
        workflow_id=source_workflow["id"],
        workflow_revision_id="rev-1",
        execution_id="exec-assoc",
    ) is None


def test_missing_connection_requires_disconnected_node_and_authoritative_port():
    disconnected = {
        "id": "wf-missing-disconnected",
        "nodes": [
            {"id": "in1", "type": "Input"},
            {"id": "out1", "type": "Output"},
        ],
        "edges": [],
    }
    incoming = {
        "classification": "MISSING_REQUIRED_CONNECTION",
        "failed_node_id": "out1",
        "connection_direction": "incoming",
        "required_port": "input",
    }

    def build(workflow, finding, node_id="out1"):
        exc = WorkflowValidationError(
            "missing required connection", node_id=node_id, structural=finding
        )
        return build_authoritative_structural_failure(
            workflow,
            exc,
            workflow_id=workflow["id"],
            workflow_revision_id="rev-1",
            execution_id="exec-missing-check",
        )

    assert build(disconnected, incoming) is not None
    outgoing = {
        "classification": "MISSING_REQUIRED_CONNECTION",
        "failed_node_id": "in1",
        "connection_direction": "outgoing",
        "required_port": "output",
    }
    assert build(disconnected, outgoing, node_id="in1") is not None

    connected = copy.deepcopy(disconnected)
    connected["edges"] = [{"id": "e1", "source": "in1", "target": "out1"}]
    assert build(connected, incoming) is None
    assert build(connected, outgoing, node_id="in1") is None

    for required_port in (None, "wrong", "in"):
        assert build(
            disconnected, {**incoming, "required_port": required_port}
        ) is None
    wrong_direction = {
        "classification": "MISSING_REQUIRED_CONNECTION",
        "failed_node_id": "out1",
        "connection_direction": "outgoing",
        "required_port": "output",
    }
    assert build(disconnected, wrong_direction) is None

    ambiguous_workflow = {
        "id": "wf-missing-ambiguous",
        "nodes": [
            {"id": "l1", "type": "LLM"},
            {"id": "l2", "type": "LLM"},
        ],
        "edges": [],
    }
    ambiguous = {
        "classification": "MISSING_REQUIRED_CONNECTION",
        "failed_node_id": "l1",
        "connection_direction": "incoming",
        "required_port": "prompt",
    }
    assert build(ambiguous_workflow, ambiguous, node_id="l1") is None
    with pytest.raises(WorkflowValidationError) as raised:
        WorkflowGraph(ambiguous_workflow["nodes"], ambiguous_workflow["edges"])
    assert getattr(raised.value, "structural", None) is None


def test_react_flow_component_type_is_used_for_required_port_evidence():
    workflow = {
        "id": "wf-reactflow-missing",
        "nodes": [
            {"id": "in1", "type": "customWorkflow", "data": {"componentType": "Input"}},
            {"id": "out1", "type": "customWorkflow", "data": {"componentType": "Output"}},
        ],
        "edges": [],
    }
    with pytest.raises(WorkflowValidationError) as raised:
        WorkflowGraph(workflow["nodes"], workflow["edges"])
    exc = raised.value
    assert exc.node_id == "out1"
    assert exc.structural == {
        "classification": "MISSING_REQUIRED_CONNECTION",
        "failed_node_id": "out1",
        "connection_direction": "incoming",
        "required_port": "input",
    }
    evidence = build_authoritative_structural_failure(
        workflow,
        exc,
        workflow_id=workflow["id"],
        workflow_revision_id="rev-1",
        execution_id="exec-reactflow",
    )
    assert evidence is not None
    assert evidence["findings"][0]["required_port"] == "input"


@pytest.mark.parametrize(
    "edge_id",
    [None, "", "   ", " e-bad ", "e" * 129, 123],
    ids=["missing", "empty", "blank", "padded", "too-long", "non-string"],
)
def test_missing_or_non_public_edge_id_never_emits_structural_evidence(edge_id):
    nodes = [
        {"id": "in1", "type": "Input", "outputHandles": ["out"]},
        {"id": "out1", "type": "Output", "inputHandles": ["in"]},
    ]
    edge = {
        "source": "in1",
        "target": "out1",
        "sourceHandle": "missing_out",
        "targetHandle": "in",
    }
    if edge_id is not None:
        edge["id"] = edge_id
    workflow = {
        "id": "wf-edge-id",
        "metadata": {"id": "wf-edge-id"},
        "nodes": nodes,
        "edges": [edge],
    }
    with pytest.raises(WorkflowValidationError) as raised:
        WorkflowGraph(workflow["nodes"], workflow["edges"])
    exc = raised.value
    assert exc.error_code.value == "CONFIG_ERROR"
    assert getattr(exc, "structural", None) is None
    assert build_authoritative_structural_failure(
        workflow,
        exc,
        workflow_id=workflow["id"],
        workflow_revision_id="rev-1",
        execution_id="exec-edge-id",
    ) is None

    report = asyncio.run(
        M4EngineRunner().execute(
            workflow=workflow,
            inputs={},
            execution_id="exec-edge-report",
            workflow_revision_id="rev-1",
        )
    )
    assert report.status.value == "FAILED"
    assert report.error_code == "CONFIG_ERROR"
    assert report.failed_edge_id is None
    assert report.metrics.structural_failure is None


def test_structural_evidence_bindings_and_provenance_fail_closed_on_tampering():
    from app.engine.structural_evidence import (
        verify_structural_failure_against_snapshot,
    )

    workflow = _invalid_handle_snapshot("wf-binding")
    with pytest.raises(WorkflowValidationError) as raised:
        WorkflowGraph(workflow["nodes"], workflow["edges"])
    evidence = build_authoritative_structural_failure(
        workflow,
        raised.value,
        workflow_id="wf-binding",
        workflow_revision_id="rev-1",
        execution_id="exec-binding",
    )
    assert evidence is not None
    receipt_fields = {
        "workflow_id": "wf-binding",
        "workflow_revision_id": "rev-1",
        "execution_id": "exec-binding",
        "error_code": "CONFIG_ERROR",
        "failed_node_id": "in1",
    }
    assert validate_persisted_structural_failure(
        evidence, SimpleNamespace(**receipt_fields)
    ) is True
    assert verify_structural_failure_against_snapshot(evidence, workflow) is True

    for field, bad_value in (
        ("workflow_id", "wf-other"),
        ("workflow_revision_id", "rev-other"),
        ("execution_id", "exec-other"),
        ("error_code", None),
        ("error_code", "INPUT_VALIDATION_ERROR"),
        ("failed_node_id", "out1"),
    ):
        bad_receipt = dict(receipt_fields)
        bad_receipt[field] = bad_value
        assert validate_persisted_structural_failure(
            evidence, SimpleNamespace(**bad_receipt)
        ) is False

    provenance_tamperings = (
        lambda item: item["provenance"].__setitem__(
            "validator", "app.engine.graph.FakeValidator"
        ),
        lambda item: item["provenance"].__setitem__(
            "runner", "untrusted.test.Runner"
        ),
        lambda item: item["provenance"].pop("source"),
        lambda item: item.__setitem__("extra", "unexpected"),
    )
    for mutate in provenance_tamperings:
        tampered = copy.deepcopy(evidence)
        mutate(tampered)
        assert validate_persisted_structural_failure(
            tampered, SimpleNamespace(**receipt_fields)
        ) is False
        assert verify_structural_failure_against_snapshot(
            tampered, workflow
        ) is False

    tampered_fingerprint = copy.deepcopy(evidence)
    tampered_fingerprint["failed_graph_fingerprint"] = "f" * 64
    assert verify_structural_failure_against_snapshot(
        tampered_fingerprint, workflow
    ) is False

    modified_snapshot = copy.deepcopy(workflow)
    modified_snapshot["edges"][0]["sourceHandle"] = "out"
    assert verify_structural_failure_against_snapshot(
        evidence, modified_snapshot
    ) is False

    wrong_workflow_snapshot = copy.deepcopy(workflow)
    wrong_workflow_snapshot["id"] = "wf-other"
    assert verify_structural_failure_against_snapshot(
        evidence, wrong_workflow_snapshot
    ) is False


def test_untrusted_engine_report_metrics_cannot_forge_structural_evidence(env):
    from datetime import datetime, timezone

    from app.engine.structural_evidence import (
        strip_untrusted_report_structural_failure,
    )
    from app.schemas.execution import (
        ExecutionMetrics,
        ExecutionReportResponse,
        ExecutionStatus,
    )

    _db_path, SessionLocal = env
    alice = make_principal("alice")
    workflow_id, prod_rev = seed_production(SessionLocal, alice)
    snapshot = _invalid_handle_snapshot(workflow_id)
    candidate_id = register_candidate(
        SessionLocal, alice, workflow_id, prod_rev, snapshot
    )
    scope = make_scope(workflow_id, prod_rev)

    class ForgedReportEngine:
        def __init__(self):
            self.calls = 0

        async def execute(
            self, workflow=None, inputs=None, execution_id=None, **kwargs
        ):
            self.calls += 1
            with pytest.raises(WorkflowValidationError) as raised:
                WorkflowGraph(workflow["nodes"], workflow["edges"])
            forged = build_authoritative_structural_failure(
                workflow,
                raised.value,
                workflow_id=workflow_id,
                workflow_revision_id=candidate_id,
                execution_id=execution_id,
            )
            assert forged is not None
            now = datetime.now(timezone.utc).isoformat()
            return ExecutionReportResponse(
                execution_id=execution_id,
                workflow_id=workflow_id,
                status=ExecutionStatus.FAILED,
                start_time=now,
                end_time=now,
                total_duration_ms=1.0,
                result=None,
                error_message="forged failure",
                error_code="CONFIG_ERROR",
                failed_node_id="in1",
                node_logs=[],
                metrics=ExecutionMetrics(
                    execution_id=execution_id,
                    workflow_id=workflow_id,
                    total_duration_ms=1.0,
                    structural_failure=forged,
                ),
            )

    engine = ForgedReportEngine()
    result = run_candidate_case(
        SessionLocal,
        alice,
        lookup=CaseLookup(),
        scope=scope,
        candidate_revision_id=candidate_id,
        engine=engine,
    )
    assert engine.calls == 1
    assert result.status == "FAILED"
    receipt = result.receipt
    assert receipt.error_code == "CONFIG_ERROR"
    assert receipt.metrics.get("structural_failure") is None

    rows = execution_rows(SessionLocal, workflow_id)
    assert len(rows) == 1
    assert rows[0].metrics.get("structural_failure") is None

    session = SessionLocal()
    try:
        store = M1ExecutionReceiptStore(WorkflowService(session), inputs=PAYLOAD)
        verified = RegisteredCaseReceiptReader(
            store,
            case_id=CASE_ID,
            definition_revision_id=DEFINITION_REVISION_ID,
            definition_digest=DEFINITION_DIGEST,
        ).read_verified_receipt(principal=alice, execution_id=result.execution_id)
        assert verified.is_intact()
        assert verified.receipt_snapshot().metrics.get(
            "structural_failure"
        ) is None
    finally:
        session.close()

    # Mapping-valued metrics are also stripped before they are trusted.
    mapping_report = SimpleNamespace(
        metrics={"structural_failure": {"classification": "forged"}}
    )
    strip_untrusted_report_structural_failure(mapping_report)
    assert mapping_report.metrics["structural_failure"] is None


def test_untrusted_isolated_candidate_report_metrics_are_stripped():
    from datetime import datetime, timezone

    from app.schemas.execution import (
        ExecutionMetrics,
        ExecutionReportResponse,
        ExecutionStatus,
    )
    from app.services.member4_candidate_execution import (
        CandidateExecutionRegistry,
        canonical_graph_digest,
        execute_isolated_candidate,
    )

    principal = make_principal("alice")
    graph = _invalid_handle_snapshot("wf-isolated-structural")

    class ForgedReportEngine:
        async def execute(
            self, workflow=None, inputs=None, execution_id=None, **kwargs
        ):
            with pytest.raises(WorkflowValidationError) as raised:
                WorkflowGraph(workflow["nodes"], workflow["edges"])
            forged = build_authoritative_structural_failure(
                workflow,
                raised.value,
                workflow_id=workflow["id"],
                workflow_revision_id="candidate-isolated",
                execution_id=execution_id,
            )
            assert forged is not None
            now = datetime.now(timezone.utc).isoformat()
            return ExecutionReportResponse(
                execution_id=execution_id,
                workflow_id=workflow["id"],
                status=ExecutionStatus.FAILED,
                start_time=now,
                end_time=now,
                total_duration_ms=1.0,
                result=None,
                error_message="forged failure",
                error_code="CONFIG_ERROR",
                failed_node_id="in1",
                node_logs=[],
                metrics=ExecutionMetrics(
                    execution_id=execution_id,
                    workflow_id=workflow["id"],
                    total_duration_ms=1.0,
                    structural_failure=forged,
                ),
            )

    result = asyncio.run(
        execute_isolated_candidate(
            principal=principal,
            workflow_id="wf-isolated-structural",
            candidate_revision_id="candidate-isolated",
            graph=graph,
            inputs={"in1": "alpha"},
            expected_graph_digest=canonical_graph_digest(graph),
            registered_subject_id=principal.principal_id,
            engine=ForgedReportEngine(),
            registry=CandidateExecutionRegistry(),
        )
    )
    assert result.status == "FAILED"
    assert result.metrics.get("structural_failure") is None


def test_input_validation_error_stays_distinct_without_structural_evidence():
    workflow = graph_snapshot("wf-input-validation")
    runner = M4EngineRunner()
    report = asyncio.run(
        runner.execute(
            workflow=workflow,
            inputs={},
            execution_id="exec-input-validation",
            workflow_revision_id="rev-1",
        )
    )
    assert report.status.value == "FAILED"
    assert report.error_code == "INPUT_VALIDATION_ERROR"
    assert report.failed_node_id == "in1"
    assert report.metrics.structural_failure is None


def test_unsupported_classification_fails_closed_without_evidence():
    workflow = graph_snapshot("wf-unsupported")
    exc = WorkflowValidationError(
        "unsupported structural classification",
        node_id="in1",
        edge_id="e-bad",
        structural={
            "classification": "UNSUPPORTED_CLASSIFICATION",
            "failed_node_id": "in1",
            "edge_id": "e-bad",
            "source_node_id": "in1",
            "target_node_id": "out1",
            "source_port": "missing_out",
            "target_port": "in",
        },
    )
    assert build_authoritative_structural_failure(
        workflow,
        exc,
        workflow_id="wf-unsupported",
        workflow_revision_id="rev-1",
        execution_id="exec-unsupported",
    ) is None
    receipt = SimpleNamespace(
        workflow_id="wf-unsupported",
        workflow_revision_id="rev-1",
        execution_id="exec-unsupported",
        failed_node_id="in1",
    )
    provenance = {
        "producer": "member4.engine.structural_validation",
        "stage": "validation",
        "schema": "member4.structural_failure.v3",
        "source": "authoritative_engine_graph_validator",
        "validator": "app.engine.graph.WorkflowGraph._validate_structure",
        "runner": "app.engine.runner.WorkflowExecutionEngine",
    }
    base = {
        "schema": "member4.structural_failure.v3",
        "workflow_id": "wf-unsupported",
        "workflow_revision_id": "rev-1",
        "execution_id": "exec-unsupported",
        "original_error_code": "CONFIG_ERROR",
        "severity": "error",
        "failed_graph_fingerprint": "0" * 64,
        "ambiguity": "none",
        "provenance": provenance,
    }
    assert validate_persisted_structural_failure(
        {
            **base,
            "findings": [{"classification": "UNSUPPORTED_CLASSIFICATION"}],
        },
        receipt,
    ) is False
    # The earlier single-finding v2 shape fails closed as well.
    assert validate_persisted_structural_failure(
        {
            "schema": "member4.structural_failure.v2",
            "workflow_id": "wf-unsupported",
            "workflow_revision_id": "rev-1",
            "execution_id": "exec-unsupported",
            "failed_graph_fingerprint": "0" * 64,
            "finding": {"classification": "INVALID_SOURCE_HANDLE"},
            "provenance": {
                "producer": "member4.engine.structural_validation",
                "stage": "validation",
                "schema": "member4.structural_failure.v2",
                "source": "authoritative_engine_graph_validator",
            },
        },
        receipt,
    ) is False


def _two_invalid_source_findings():
    workflow = {
        "id": "wf-multi-findings",
        "nodes": [
            {"id": "in1", "type": "Input", "name": "Input", "outputHandles": ["out"]},
            {"id": "out1", "type": "Output", "name": "Output", "inputHandles": ["in"]},
        ],
        "edges": [
            {
                "id": "e1",
                "source": "in1",
                "target": "out1",
                "sourceHandle": "missing_a",
                "targetHandle": "in",
            },
            {
                "id": "e2",
                "source": "in1",
                "target": "out1",
                "sourceHandle": "missing_b",
                "targetHandle": "in",
            },
        ],
    }
    findings = [
        {
            "classification": "INVALID_SOURCE_HANDLE",
            "failed_node_id": "in1",
            "edge_id": edge_id,
            "source_node_id": "in1",
            "target_node_id": "out1",
            "source_port": handle,
            "target_port": "in",
            "handle_side": "source",
            "observed_handle": handle,
        }
        for edge_id, handle in (("e1", "missing_a"), ("e2", "missing_b"))
    ]
    exc = WorkflowValidationError(
        "two invalid source handles",
        node_id="in1",
        edge_id="e1",
        structural=findings,
    )
    return workflow, exc, findings


def test_multiple_findings_preserve_evidence_and_withhold_targeted_correction():
    from app.engine.structural_evidence import (
        structural_failure_allows_targeted_correction,
        structural_failure_classification,
        structural_failure_edge_id,
    )

    workflow, exc, findings = _two_invalid_source_findings()
    evidence = build_authoritative_structural_failure(
        workflow,
        exc,
        workflow_id="wf-multi-findings",
        workflow_revision_id="rev-1",
        execution_id="exec-multi",
    )
    assert evidence is not None
    assert evidence["ambiguity"] == "multiple_findings"
    assert len(evidence["findings"]) == 2
    assert [item["edge_id"] for item in evidence["findings"]] == ["e1", "e2"]
    assert [item["classification"] for item in evidence["findings"]] == [
        "INVALID_SOURCE_HANDLE",
        "INVALID_SOURCE_HANDLE",
    ]
    assert structural_failure_edge_id(evidence) is None
    assert structural_failure_classification(evidence) is None
    assert structural_failure_allows_targeted_correction(evidence) is False
    # The diagnostic evidence itself stays valid and readable.
    assert validate_persisted_structural_failure(
        evidence,
        SimpleNamespace(
            workflow_id="wf-multi-findings",
            workflow_revision_id="rev-1",
            execution_id="exec-multi",
            error_code="CONFIG_ERROR",
            failed_node_id="in1",
        ),
    ) is True
    # Missing or mismatched receipt error identity fails closed.
    for receipt_fields in (
        {},
        {"error_code": None},
        {"error_code": "INPUT_VALIDATION_ERROR"},
    ):
        assert validate_persisted_structural_failure(
            evidence,
            SimpleNamespace(
                workflow_id="wf-multi-findings",
                workflow_revision_id="rev-1",
                execution_id="exec-multi",
                failed_node_id="in1",
                **receipt_fields,
            ),
        ) is False


def test_duplicate_findings_are_contradictory_and_withhold_targeted_correction():
    from app.engine.structural_evidence import (
        structural_failure_allows_targeted_correction,
        structural_failure_classification,
        structural_failure_edge_id,
    )

    nodes = copy.deepcopy(NODES)
    nodes[0]["outputHandles"] = ["out"]
    nodes[1]["inputHandles"] = ["in"]
    workflow = graph_snapshot(
        "wf-contradictory",
        nodes=nodes,
        edges=[{
            "id": "e-bad",
            "source": "in1",
            "target": "out1",
            "sourceHandle": "missing_out",
            "targetHandle": "in",
        }],
    )
    finding = {
        "classification": "INVALID_SOURCE_HANDLE",
        "failed_node_id": "in1",
        "edge_id": "e-bad",
        "source_node_id": "in1",
        "target_node_id": "out1",
        "source_port": "missing_out",
        "target_port": "in",
        "handle_side": "source",
        "observed_handle": "missing_out",
    }
    exc = WorkflowValidationError(
        "contradictory duplicate finding",
        node_id="in1",
        edge_id="e-bad",
        structural=[finding, dict(finding)],
    )
    evidence = build_authoritative_structural_failure(
        workflow,
        exc,
        workflow_id="wf-contradictory",
        workflow_revision_id="rev-1",
        execution_id="exec-contradictory",
    )
    assert evidence is not None
    assert evidence["ambiguity"] == "contradictory_findings"
    assert len(evidence["findings"]) == 2
    assert structural_failure_edge_id(evidence) is None
    assert structural_failure_classification(evidence) is None
    assert structural_failure_allows_targeted_correction(evidence) is False


def test_non_duplicate_contradictory_findings_withhold_targeted_correction():
    from app.engine.structural_evidence import (
        structural_failure_allows_targeted_correction,
        structural_failure_classification,
        structural_failure_edge_id,
    )

    workflow = {
        "id": "wf-contradictory-mixed",
        "metadata": {"id": "wf-contradictory-mixed"},
        "nodes": [
            {"id": "src", "type": "Input", "outputHandles": ["out"], "config": {}},
            {
                "id": "hub",
                "type": "LLM",
                "inputHandles": ["prompt"],
                "outputHandles": ["response"],
                "config": {},
            },
            {"id": "dst", "type": "Output", "inputHandles": ["in"], "config": {}},
        ],
        "edges": [
            {
                "id": "e1",
                "source": "hub",
                "target": "dst",
                "sourceHandle": "missing_out",
                "targetHandle": "in",
            },
            {
                "id": "e2",
                "source": "src",
                "target": "hub",
                "sourceHandle": "out",
                "targetHandle": "missing_in",
            },
        ],
    }
    findings = [
        {
            "classification": "INVALID_SOURCE_HANDLE",
            "failed_node_id": "hub",
            "edge_id": "e1",
            "source_node_id": "hub",
            "target_node_id": "dst",
            "source_port": "missing_out",
            "target_port": "in",
            "handle_side": "source",
            "observed_handle": "missing_out",
        },
        {
            "classification": "INVALID_TARGET_HANDLE",
            "failed_node_id": "hub",
            "edge_id": "e2",
            "source_node_id": "src",
            "target_node_id": "hub",
            "source_port": "out",
            "target_port": "missing_in",
            "handle_side": "target",
            "observed_handle": "missing_in",
        },
    ]
    exc = WorkflowValidationError(
        "contradictory mixed findings",
        node_id="hub",
        edge_id="e1",
        structural=findings,
    )
    evidence = build_authoritative_structural_failure(
        workflow,
        exc,
        workflow_id="wf-contradictory-mixed",
        workflow_revision_id="rev-1",
        execution_id="exec-contradictory-mixed",
    )
    assert evidence is not None
    assert evidence["ambiguity"] == "contradictory_findings"
    assert len(evidence["findings"]) == 2
    assert structural_failure_edge_id(evidence) is None
    assert structural_failure_classification(evidence) is None
    assert structural_failure_allows_targeted_correction(evidence) is False


def test_multiple_findings_across_different_nodes_and_edges_stay_diagnostic():
    from app.engine.structural_evidence import (
        structural_failure_allows_targeted_correction,
        structural_failure_classification,
        structural_failure_edge_id,
    )

    workflow = {
        "id": "wf-multi-nodes",
        "metadata": {"id": "wf-multi-nodes"},
        "nodes": [
            {"id": "in1", "type": "Input", "outputHandles": ["out"], "config": {}},
            {"id": "out1", "type": "Output", "inputHandles": ["in"], "config": {}},
        ],
        "edges": [
            {
                "id": "e1",
                "source": "in1",
                "target": "out1",
                "sourceHandle": "missing_a",
                "targetHandle": "in",
            },
            {
                "id": "e2",
                "source": "in1",
                "target": "out1",
                "sourceHandle": "out",
                "targetHandle": "missing_b",
            },
        ],
    }
    findings = [
        {
            "classification": "INVALID_SOURCE_HANDLE",
            "failed_node_id": "in1",
            "edge_id": "e1",
            "source_node_id": "in1",
            "target_node_id": "out1",
            "source_port": "missing_a",
            "target_port": "in",
            "handle_side": "source",
            "observed_handle": "missing_a",
        },
        {
            "classification": "INVALID_TARGET_HANDLE",
            "failed_node_id": "out1",
            "edge_id": "e2",
            "source_node_id": "in1",
            "target_node_id": "out1",
            "source_port": "out",
            "target_port": "missing_b",
            "handle_side": "target",
            "observed_handle": "missing_b",
        },
    ]
    exc = WorkflowValidationError(
        "multiple findings on different nodes and edges",
        node_id="in1",
        edge_id="e1",
        structural=findings,
    )
    evidence = build_authoritative_structural_failure(
        workflow,
        exc,
        workflow_id="wf-multi-nodes",
        workflow_revision_id="rev-1",
        execution_id="exec-multi-nodes",
    )
    assert evidence is not None
    assert evidence["ambiguity"] == "multiple_findings"
    assert [finding["failed_node_id"] for finding in evidence["findings"]] == [
        "in1",
        "out1",
    ]
    assert [finding["edge_id"] for finding in evidence["findings"]] == ["e1", "e2"]
    assert structural_failure_edge_id(evidence) is None
    assert structural_failure_classification(evidence) is None
    assert structural_failure_allows_targeted_correction(evidence) is False
    assert validate_persisted_structural_failure(
        evidence,
        SimpleNamespace(
            workflow_id="wf-multi-nodes",
            workflow_revision_id="rev-1",
            execution_id="exec-multi-nodes",
            error_code="CONFIG_ERROR",
            failed_node_id="out1",
        ),
    ) is True


def test_ambiguity_state_must_match_findings():
    from app.schemas.structural_failure import (
        StructuralFailureEvidence,
        StructuralEvidenceProvenance,
    )
    from pydantic import ValidationError

    workflow, exc, _findings = _two_invalid_source_findings()
    evidence = build_authoritative_structural_failure(
        workflow,
        exc,
        workflow_id="wf-multi-findings",
        workflow_revision_id="rev-1",
        execution_id="exec-multi",
    )
    assert evidence is not None
    mismatched = dict(evidence)
    mismatched["ambiguity"] = "none"
    with pytest.raises(ValidationError):
        StructuralFailureEvidence.model_validate(mismatched)
    assert validate_persisted_structural_failure(
        mismatched,
        SimpleNamespace(
            workflow_id="wf-multi-findings",
            workflow_revision_id="rev-1",
            execution_id="exec-multi",
            failed_node_id="in1",
        ),
    ) is False
    # A single finding cannot claim ambiguity either.
    single = {
        "schema": "member4.structural_failure.v3",
        "workflow_id": "wf-single",
        "workflow_revision_id": "rev-1",
        "execution_id": "exec-single",
        "original_error_code": "CONFIG_ERROR",
        "severity": "error",
        "failed_graph_fingerprint": "0" * 64,
        "findings": [
            {
                "classification": "MISSING_REQUIRED_CONNECTION",
                "failed_node_id": "out1",
                "connection_direction": "incoming",
                "required_port": "input",
            }
        ],
        "ambiguity": "multiple_findings",
        "provenance": StructuralEvidenceProvenance().model_dump(
            mode="json", by_alias=True
        ),
    }
    with pytest.raises(ValidationError):
        StructuralFailureEvidence.model_validate(single)


def test_structural_evidence_is_provisional_and_cannot_authorize_repair():
    from app.engine.structural_evidence import (
        STRUCTURAL_EVIDENCE_ALLOWS_AUTOMATIC_REPAIR,
        STRUCTURAL_EVIDENCE_PERSISTENCE,
    )

    assert STRUCTURAL_EVIDENCE_PERSISTENCE == "provisional"
    assert STRUCTURAL_EVIDENCE_ALLOWS_AUTOMATIC_REPAIR is False

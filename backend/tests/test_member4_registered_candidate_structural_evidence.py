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
from app.schemas.workflow import WorkflowCandidateRevisionCreate, WorkflowCreate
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
            failed_node_id="in1",
        ),
    ) is True


def test_contradictory_findings_withhold_targeted_correction():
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

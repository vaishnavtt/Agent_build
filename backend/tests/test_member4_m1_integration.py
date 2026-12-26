"""Real Member 1 / Member 4 integration acceptance tests.

These tests use M1's real WorkflowService/auth models, real file-backed
SQLite, and the real M4 execution engine. No receipt store, revision
reader, or persistence is faked. The only test doubles are a counting
wrapper around the real engine (to prove dispatch counts / captured
workflows) — execution itself is always performed by the real engine.

Run on the project's supported Python (>=3.11) normally. On Python 3.10
the StrEnum shim below lets the assembly repair schemas import; it is a
no-op where StrEnum exists.
"""

import enum as _enum

if not hasattr(_enum, "StrEnum"):  # Python < 3.11 test-harness shim only
    class _StrEnum(str, _enum.Enum):
        pass

    _enum.StrEnum = _StrEnum

import typing as _typing

if not hasattr(_typing, "Self"):  # Python < 3.11 test-harness shim only
    _typing.Self = _typing.TypeVar("Self")

import asyncio
import copy
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401  (register M1 models)
from app.core.security import (
    DEFAULT_USER_PERMISSIONS,
    VerifiedPrincipal,
    derive_principal_id,
    get_current_principal,
)
from app.database.base import Base
from app.database.session import get_db
from app.models.workflow import WorkflowExecutionModel
from app.schemas.workflow import WorkflowCreate, WorkflowUpdate
from app.services.member4_execution_adapter import (
    IdempotencyConflict,
    Member4AuthorizedExecutionAdapter,
    ReceiptIntegrityError,
    _input_digest,
)
from app.services.member4_execution_adapter import WorkflowRevisionUnavailable
from app.services.member4_execution_bindings import (
    M1AuthorizedRevisionReader,
    M1ExecutionReceiptStore,
    build_authorized_execution_adapter,
    canonical_graph_digest,
)
from app.services.workflow_service import WorkflowService

ISSUER = "https://test-project.supabase.co/auth/v1"

INPUT_OUTPUT_NODES = [
    {
        "id": "in1",
        "type": "Input",
        "name": "Input",
        "position": {"x": 0, "y": 0},
        "config": {"required": True},
    },
    {
        "id": "out1",
        "type": "Output",
        "name": "Output",
        "position": {"x": 1, "y": 0},
        "config": {},
    },
]
INPUT_OUTPUT_EDGES = [{"id": "e1", "source": "in1", "target": "out1"}]


def make_principal(subject: str) -> VerifiedPrincipal:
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
    """Wrap the real M4 engine, recording dispatches and captured workflows."""

    def __init__(self, delay: float = 0.0) -> None:
        from app.engine.runner import execution_engine

        self._real = execution_engine
        self.delay = delay
        self.calls: list[dict] = []
        self._lock = threading.Lock()

    async def execute(self, workflow=None, inputs=None, execution_id=None, workflow_revision_id=None, **kwargs):
        with self._lock:
            self.calls.append(copy.deepcopy(workflow))
        if self.delay:
            await asyncio.sleep(self.delay)
        report = await self._real.execute(
            workflow=workflow, inputs=inputs, execution_id=execution_id
        )
        if workflow_revision_id is not None:
            report.workflow_revision_id = workflow_revision_id
        return report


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
    engine = _make_engine(tmp_path / "m1m4_integration.db")
    SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    yield engine, SessionLocal
    engine.dispose()


def seed_workflow(SessionLocal, owner: VerifiedPrincipal, name="M1M4 WF"):
    session = SessionLocal()
    try:
        workflow = WorkflowService(session).create_workflow(
            WorkflowCreate(name=name, nodes=copy.deepcopy(INPUT_OUTPUT_NODES), edges=copy.deepcopy(INPUT_OUTPUT_EDGES)),
            creator_id=owner.principal_id,
        )
        return workflow.id, workflow.active_revision_id
    finally:
        session.close()


def run_execute(SessionLocal, principal, workflow_id, revision_id, key, inputs, engine=None):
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


# ---------------------------------------------------------------------------
# 1, 7, 10: authorized execution, persisted evidence, no M5 dependency
# ---------------------------------------------------------------------------

def test_authorized_owner_executes_stored_revision_input_to_output(db_env):
    _engine, SessionLocal = db_env
    alice = make_principal("alice")
    workflow_id, revision_id = seed_workflow(SessionLocal, alice)
    inputs = {"in1": "hello-₹"}  # non-ASCII: exercises digest canonicalization

    result = run_execute(SessionLocal, alice, workflow_id, revision_id, "key-1", inputs)

    assert result.status == "SUCCESS"
    receipt = result.receipt
    assert receipt is not None
    assert receipt.execution_id == result.execution_id
    assert receipt.owner_id == alice.principal_id
    assert receipt.workflow_id == workflow_id
    assert receipt.workflow_revision_id == revision_id
    assert receipt.idempotency_key == "key-1"
    assert receipt.input_digest == _input_digest(inputs)
    assert receipt.status == "SUCCESS"
    assert receipt.output_result["result"] == "hello-₹"
    assert receipt.error_message is None
    assert receipt.error_code is None
    assert receipt.failed_node_id is None
    assert [log["node_id"] for log in receipt.node_logs] == ["in1", "out1"]
    assert receipt.metrics["nodes_executed"] == 2

    row = fetch_row(SessionLocal, result.execution_id)
    assert row.status == "SUCCESS"
    assert row.revision_id == revision_id
    assert row.idempotency_key == "key-1"
    assert row.output_data["result"] == "hello-₹"
    assert row.metrics["nodes_executed"] == 2
    assert row.execution_duration is not None
    assert row.execution_duration == pytest.approx(row.metrics["total_duration_ms"] / 1000.0)
    assert row.error_code is None and row.failed_node_id is None
    # Criterion 10: terminal receipt exists with no M5 evaluation involved.
    assert row.reliability_report is None


def test_failure_evidence_persists(db_env):
    _engine, SessionLocal = db_env
    alice = make_principal("alice")
    workflow_id, revision_id = seed_workflow(SessionLocal, alice)

    # Input node requires a value; {} makes the real engine fail the node.
    result = run_execute(SessionLocal, alice, workflow_id, revision_id, "fail-key", {})

    assert result.status == "FAILED"
    receipt = result.receipt
    assert receipt.status == "FAILED"
    assert receipt.error_code == "INPUT_VALIDATION_ERROR"
    assert receipt.failed_node_id == "in1"
    assert receipt.error_message
    assert isinstance(receipt.node_logs, list) and receipt.node_logs
    assert isinstance(receipt.metrics, dict)

    row = fetch_row(SessionLocal, result.execution_id)
    assert row.status == "FAILED"
    assert row.error_code == "INPUT_VALIDATION_ERROR"
    assert row.failed_node_id == "in1"
    assert row.error_message == receipt.error_message
    assert row.execution_duration is not None


# ---------------------------------------------------------------------------
# 2: exact stored revision, not the mutable current workflow
# ---------------------------------------------------------------------------

def test_runner_receives_exact_stored_revision(db_env):
    _engine, SessionLocal = db_env
    alice = make_principal("alice")
    workflow_id, revision_id = seed_workflow(SessionLocal, alice)

    # Mutate the active workflow to rev2 with a different graph.
    session = SessionLocal()
    try:
        WorkflowService(session).update_workflow(
            workflow_id,
            WorkflowUpdate(name="M1M4 WF v2", nodes=INPUT_OUTPUT_NODES[:1], edges=[]),
            modifier_id=alice.principal_id,
        )
    finally:
        session.close()

    engine = CountingEngine()
    inputs = {"in1": "exact-revision"}
    result = run_execute(
        SessionLocal, alice, workflow_id, revision_id, "exact-key", inputs, engine=engine
    )

    assert result.status == "SUCCESS"
    assert len(engine.calls) == 1
    captured = engine.calls[0]
    assert captured["id"] == workflow_id
    assert captured["name"] == "M1M4 WF"  # rev1 name, not the rev2 name
    assert [n["id"] for n in captured["nodes"]] == ["in1", "out1"]  # rev1 graph
    assert result.receipt.workflow_revision_id == revision_id


# ---------------------------------------------------------------------------
# 3, 4, 5: atomic claim / duplicate / conflict behaviour
# ---------------------------------------------------------------------------

def test_concurrent_identical_requests_dispatch_once(db_env):
    _engine, SessionLocal = db_env
    alice = make_principal("alice")
    workflow_id, revision_id = seed_workflow(SessionLocal, alice)
    engine = CountingEngine(delay=0.3)
    inputs = {"in1": "concurrent"}
    barrier = threading.Barrier(2)

    def worker(_idx):
        barrier.wait(timeout=10)
        return run_execute(
            SessionLocal, alice, workflow_id, revision_id, "race-key", inputs, engine=engine
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(worker, range(2)))

    assert len(engine.calls) == 1
    assert results[0].execution_id == results[1].execution_id
    assert {r.status for r in results} <= {"SUCCESS", "RUNNING"}
    assert "SUCCESS" in {r.status for r in results}

    session = SessionLocal()
    try:
        rows = (
            session.query(WorkflowExecutionModel)
            .filter_by(workflow_id=workflow_id, idempotency_key="race-key")
            .all()
        )
        assert len(rows) == 1
    finally:
        session.close()


def test_completed_retry_returns_existing_receipt_without_dispatch(db_env):
    _engine, SessionLocal = db_env
    alice = make_principal("alice")
    workflow_id, revision_id = seed_workflow(SessionLocal, alice)
    engine = CountingEngine()
    inputs = {"in1": "retry-me"}

    first = run_execute(
        SessionLocal, alice, workflow_id, revision_id, "retry-key", inputs, engine=engine
    )
    second = run_execute(
        SessionLocal, alice, workflow_id, revision_id, "retry-key", inputs, engine=engine
    )

    assert len(engine.calls) == 1
    assert second.execution_id == first.execution_id
    assert second.status == "SUCCESS"
    assert second.receipt.output_result == first.receipt.output_result
    assert second.receipt.metrics == first.receipt.metrics


def test_changed_input_or_revision_with_same_key_rejected(db_env):
    _engine, SessionLocal = db_env
    alice = make_principal("alice")
    workflow_id, revision_id = seed_workflow(SessionLocal, alice)
    engine = CountingEngine()
    inputs = {"in1": "original"}

    run_execute(SessionLocal, alice, workflow_id, revision_id, "conflict-key", inputs, engine=engine)
    assert len(engine.calls) == 1

    with pytest.raises(IdempotencyConflict):
        run_execute(
            SessionLocal, alice, workflow_id, revision_id, "conflict-key",
            {"in1": "changed"}, engine=engine,
        )

    session = SessionLocal()
    try:
        updated = WorkflowService(session).update_workflow(
            workflow_id,
            WorkflowUpdate(name="M1M4 WF v2"),
            modifier_id=alice.principal_id,
        )
        revision2_id = updated.active_revision_id
    finally:
        session.close()

    with pytest.raises(IdempotencyConflict):
        run_execute(
            SessionLocal, alice, workflow_id, revision2_id, "conflict-key",
            inputs, engine=engine,
        )

    assert len(engine.calls) == 1


# ---------------------------------------------------------------------------
# 8, 9: restart readback and cross-user authorization
# ---------------------------------------------------------------------------

def test_receipt_readable_after_restart(db_env, tmp_path):
    _engine, SessionLocal = db_env
    alice = make_principal("alice")
    workflow_id, revision_id = seed_workflow(SessionLocal, alice)
    inputs = {"in1": "restart-me"}
    result = run_execute(SessionLocal, alice, workflow_id, revision_id, "restart-key", inputs)

    # Simulate restart: brand-new engine/session factory on the same file.
    engine2 = _make_engine(tmp_path / "m1m4_integration.db")
    SessionLocal2 = sessionmaker(bind=engine2, autocommit=False, autoflush=False)
    try:
        session = SessionLocal2()
        try:
            adapter = build_authorized_execution_adapter(session, inputs={})
            receipt = adapter.get_receipt(principal=alice, execution_id=result.execution_id)
        finally:
            session.close()
    finally:
        engine2.dispose()

    assert receipt.execution_id == result.execution_id
    assert receipt.status == "SUCCESS"
    assert receipt.output_result == result.receipt.output_result
    assert receipt.node_logs == result.receipt.node_logs
    assert receipt.metrics == result.receipt.metrics
    assert receipt.input_digest == result.receipt.input_digest


def test_other_user_cannot_execute_or_read_receipt(db_env):
    _engine, SessionLocal = db_env
    alice = make_principal("alice")
    bob = make_principal("bob")
    workflow_id, revision_id = seed_workflow(SessionLocal, alice)
    engine = CountingEngine()
    inputs = {"in1": "alice-only"}

    with pytest.raises(PermissionError):
        run_execute(
            SessionLocal, bob, workflow_id, revision_id, "bob-key", inputs, engine=engine
        )
    assert engine.calls == []

    result = run_execute(
        SessionLocal, alice, workflow_id, revision_id, "alice-key", inputs, engine=engine
    )

    session = SessionLocal()
    try:
        adapter = build_authorized_execution_adapter(session, inputs={})
        with pytest.raises(PermissionError):
            adapter.get_receipt(principal=bob, execution_id=result.execution_id)
    finally:
        session.close()


# ---------------------------------------------------------------------------
# HTTP layer: M4 endpoint + cross-user denial; M1 PATCH terminal-evidence hole
# ---------------------------------------------------------------------------

@pytest.fixture
def http_env(db_env):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api.v1.endpoints import executions as m1_executions
    from app.api.v1.endpoints import member4_authorized_execution as m4_execution

    _engine, SessionLocal = db_env
    app = FastAPI()
    app.include_router(m1_executions.router, prefix="/api/v1/executions")
    app.include_router(m4_execution.router, prefix="/api/v1")

    def override_db():
        session = SessionLocal()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_db
    return app, TestClient


def _client_as(http_env, principal):
    app, TestClient = http_env
    app.dependency_overrides[get_current_principal] = lambda: principal
    return TestClient(app)


def test_endpoint_authorized_execution_and_cross_user_denial(http_env, db_env):
    _engine, SessionLocal = db_env
    alice = make_principal("alice")
    bob = make_principal("bob")
    workflow_id, revision_id = seed_workflow(SessionLocal, alice)
    payload = {
        "workflow_revision_id": revision_id,
        "idempotency_key": "http-key-1",
        "inputs": {"in1": "via-http"},
    }

    with _client_as(http_env, alice) as client:
        res = client.post(f"/api/v1/workflows/{workflow_id}/executions", json=payload)
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["status"] == "SUCCESS"
        assert body["receipt"]["output_result"]["result"] == "via-http"
        execution_id = body["execution_id"]

        receipt_res = client.get(f"/api/v1/member4-executions/{execution_id}/receipt")
        assert receipt_res.status_code == 200
        assert receipt_res.json()["execution_id"] == execution_id

    with _client_as(http_env, bob) as client:
        denied = client.post(
            f"/api/v1/workflows/{workflow_id}/executions",
            json={**payload, "idempotency_key": "bob-http-key"},
        )
        assert denied.status_code == 403

        receipt_denied = client.get(f"/api/v1/member4-executions/{execution_id}/receipt")
        assert receipt_denied.status_code == 403


def test_owner_cannot_alter_terminal_evidence_via_m1_patch(http_env, db_env):
    _engine, SessionLocal = db_env
    alice = make_principal("alice")
    workflow_id, revision_id = seed_workflow(SessionLocal, alice)
    result = run_execute(
        SessionLocal, alice, workflow_id, revision_id, "patch-key", {"in1": "genuine"}
    )

    app, TestClient = http_env
    app.dependency_overrides[get_current_principal] = lambda: alice
    with TestClient(app) as client:
        res = client.patch(
            f"/api/v1/executions/{result.execution_id}",
            json={
                "status": "SUCCESS",
                "output_result": {"forged": True},
                "metrics": {"forged": 1},
            },
        )
        assert res.status_code == 403

    row = fetch_row(SessionLocal, result.execution_id)
    assert row.output_data != {"forged": True}


# ---------------------------------------------------------------------------
# Input-digest integrity: stored digest verified, never blindly recomputed
# ---------------------------------------------------------------------------

def test_stored_input_digest_matches_canonical_nonascii_nested(db_env):
    _engine, SessionLocal = db_env
    alice = make_principal("alice")
    workflow_id, revision_id = seed_workflow(SessionLocal, alice)
    inputs = {"in1": "héllo-₹", "nested": {"deep": [1, 2, {"x": "✓"}], "n": 3.5}}

    result = run_execute(SessionLocal, alice, workflow_id, revision_id, "digest-key", inputs)

    assert result.status == "SUCCESS"
    row = fetch_row(SessionLocal, result.execution_id)
    # Transitional (pre-9c8a44b foundation on this branch): stored digest
    # verifies against this branch's M1 canonical algorithm, receipt
    # surfaces the adapter canonical (ensure_ascii=False). Both are
    # asserted explicitly; they collapse to one digest after Alan's
    # foundation sync.
    from app.services.workflow_service import compute_input_digest as _m1_digest

    assert row.input_digest == _m1_digest(inputs)
    assert result.receipt.input_digest == _input_digest(inputs)


def test_tampered_stored_input_digest_fails_closed_on_readback(db_env):
    _engine, SessionLocal = db_env
    alice = make_principal("alice")
    workflow_id, revision_id = seed_workflow(SessionLocal, alice)
    inputs = {"in1": "digest-tamper"}
    result = run_execute(SessionLocal, alice, workflow_id, revision_id, "dt-key", inputs)

    session = SessionLocal()
    try:
        row = session.query(WorkflowExecutionModel).filter_by(id=result.execution_id).one()
        row.input_digest = "0" * 64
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


def test_tampered_persisted_input_fails_closed_on_readback(db_env):
    _engine, SessionLocal = db_env
    alice = make_principal("alice")
    workflow_id, revision_id = seed_workflow(SessionLocal, alice)
    inputs = {"in1": "input-tamper"}
    result = run_execute(SessionLocal, alice, workflow_id, revision_id, "it-key", inputs)

    session = SessionLocal()
    try:
        row = session.query(WorkflowExecutionModel).filter_by(id=result.execution_id).one()
        row.input_data = {"in1": "swapped"}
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


def test_claim_with_mismatched_stored_digest_never_dispatches():
    """Binding store rejects a claim whose stored digest != canonical digest."""
    from types import SimpleNamespace

    from app.schemas.workflow import ExecutionClaimOutcome, ExecutionClaimResponse

    alice = make_principal("alice")
    inputs = {"in1": "unit-digest"}

    class StubService:
        def get_workflow(self, workflow_id, include_inactive=False):
            return SimpleNamespace(owner_id=alice.principal_id)

        def claim_execution(self, workflow_id, claim_in):
            return ExecutionClaimResponse(
                outcome=ExecutionClaimOutcome.NEWLY_CLAIMED,
                should_dispatch=True,
                execution_id="claimed-id",
                execution=None,
                idempotency_key=claim_in.idempotency_key,
                input_digest="f" * 64,  # wrong: not the canonical digest
                revision_id=claim_in.revision_id,
            )

    store = M1ExecutionReceiptStore(StubService(), inputs=inputs)
    with pytest.raises(ReceiptIntegrityError):
        store.claim(
            owner_id=alice.principal_id,
            workflow_id="wf-1",
            workflow_revision_id="rev-1",
            idempotency_key="k",
            input_digest=_input_digest(inputs),
        )


# ---------------------------------------------------------------------------
# Binding trust gate: explicit is_trusted=False never returned as evidence
# ---------------------------------------------------------------------------

def _trust_record(alice, inputs, **extra):
    from types import SimpleNamespace

    from app.services.workflow_service import compute_input_digest as _m1_digest

    fields = {
        "id": "exec-trust",
        "workflow_id": "wf-1",
        "revision_id": "rev-1",
        "idempotency_key": "k1",
        "input_digest": _m1_digest(inputs),
        "input_data": copy.deepcopy(inputs),
        "status": "SUCCESS",
        "output_data": {"result": "x"},
        "error_message": None,
        "error_code": None,
        "failed_node_id": None,
        "node_logs": [],
        "metrics": {"total_duration_ms": 1.0},
        "workflow": SimpleNamespace(owner_id=alice.principal_id),
    }
    fields.update(extra)
    return SimpleNamespace(**fields)


def _binding_store_for_record(record):
    class StubService:
        def get_authorized_execution_receipt(self, execution_id, principal):
            return record

    return M1ExecutionReceiptStore(StubService(), inputs={})


def test_binding_untrusted_receipt_rejected():
    alice = make_principal("alice")
    record = _trust_record(alice, {"in1": "x"}, is_trusted=False)
    with pytest.raises(ReceiptIntegrityError):
        _binding_store_for_record(record).get_authorized_receipt(alice, "exec-trust")


def test_binding_trusted_receipt_returned():
    alice = make_principal("alice")
    record = _trust_record(alice, {"in1": "x"}, is_trusted=True)
    receipt = _binding_store_for_record(record).get_authorized_receipt(alice, "exec-trust")
    assert receipt.execution_id == "exec-trust"
    assert receipt.input_digest == _input_digest({"in1": "x"})


def test_binding_invalid_trust_metadata_rejected():
    alice = make_principal("alice")
    record = _trust_record(alice, {"in1": "x"}, is_trusted="yes")
    with pytest.raises(ReceiptIntegrityError):
        _binding_store_for_record(record).get_authorized_receipt(alice, "exec-trust")


@pytest.mark.parametrize("metadata", [{}, {"is_trusted": None}, {"is_trusted": False}, {"is_trusted": 1}])
def test_binding_rejects_missing_or_invalid_trust_after_migration_006(metadata):
    alice = make_principal("alice")
    record = _trust_record(alice, {"in1": "x"}, **metadata)
    with pytest.raises(ReceiptIntegrityError):
        _binding_store_for_record(record).get_authorized_receipt(alice, "exec-trust")


# ---------------------------------------------------------------------------
# M6 read-only receipt entry point (preserved accepted adapter API)
# ---------------------------------------------------------------------------

def test_m6_readonly_receipt_entry_point(db_env):
    _engine, SessionLocal = db_env
    alice = make_principal("alice")
    bob = make_principal("bob")
    workflow_id, revision_id = seed_workflow(SessionLocal, alice)
    inputs = {"in1": "m6-read"}
    result = run_execute(SessionLocal, alice, workflow_id, revision_id, "m6-key", inputs)

    session = SessionLocal()
    try:
        adapter = build_authorized_execution_adapter(session, inputs={})
        # Reader-only view: no claim/persist surface exists on this object.
        reader = type(
            "ReadOnlyReader",
            (),
            {"get_authorized_receipt": lambda _s, p, e: adapter._receipts.get_authorized_receipt(p, e)},
        )()
        assert not hasattr(reader, "claim")
        assert not hasattr(reader, "persist_terminal")

        receipt = Member4AuthorizedExecutionAdapter.read_terminal_receipt(
            reader, principal=alice, execution_id=result.execution_id
        )
        assert receipt.execution_id == result.execution_id
        assert receipt.owner_id == alice.principal_id
        assert receipt.output_result == result.receipt.output_result

        with pytest.raises(PermissionError):
            Member4AuthorizedExecutionAdapter.read_terminal_receipt(
                reader, principal=bob, execution_id=result.execution_id
            )
    finally:
        session.close()


# ---------------------------------------------------------------------------
# Registered graph-digest verification (Phase 3)
# ---------------------------------------------------------------------------

def _reader_with_revision(snapshot, *, graph_digest_attr="ABSENT", require=False):
    from types import SimpleNamespace

    revision = SimpleNamespace(id="rev-1", workflow_id="wf-1", snapshot=copy.deepcopy(snapshot))
    if graph_digest_attr != "ABSENT":
        revision.graph_digest = graph_digest_attr

    class StubService:
        def authorize_workflow(self, workflow_id, principal, include_inactive=False):
            # Current mutable name differs from any stored snapshot name.
            return SimpleNamespace(id="wf-1", name="CURRENT-MUTABLE-NAME")

        def get_revision(self, workflow_id, revision_id):
            return revision

    return M1AuthorizedRevisionReader(StubService(), require_registered_graph_digest=require)


def _sample_snapshot():
    return {
        "schemaVersion": "1.0.0",
        "metadata": {"id": "wf-1", "name": "Stored Name"},
        "configuration": {},
        "nodes": copy.deepcopy(INPUT_OUTPUT_NODES),
        "edges": copy.deepcopy(INPUT_OUTPUT_EDGES),
    }


def test_canonical_graph_digest_matches_member6_fingerprint():
    from app.services.repair.graph_policy import fingerprint

    snapshot = _sample_snapshot()
    assert canonical_graph_digest(snapshot) == fingerprint(snapshot)


def test_registered_graph_digest_valid_passes_and_uses_stored_name():
    alice = make_principal("alice")
    snapshot = _sample_snapshot()
    reader = _reader_with_revision(snapshot, graph_digest_attr=canonical_graph_digest(snapshot))
    revision = reader.get_authorized_revision(alice, "wf-1", "rev-1")
    assert revision.id == "rev-1"
    assert revision.snapshot["name"] == "Stored Name"  # not CURRENT-MUTABLE-NAME
    assert revision.snapshot["id"] == "wf-1"


def test_registered_graph_digest_tampered_snapshot_rejected_before_dispatch():
    alice = make_principal("alice")
    snapshot = _sample_snapshot()
    registered = canonical_graph_digest(snapshot)
    snapshot["nodes"] = snapshot["nodes"][:1]  # tamper after registration
    reader = _reader_with_revision(snapshot, graph_digest_attr=registered)
    with pytest.raises(WorkflowRevisionUnavailable):
        reader.get_authorized_revision(alice, "wf-1", "rev-1")


def test_registered_graph_digest_malformed_rejected():
    alice = make_principal("alice")
    reader = _reader_with_revision(_sample_snapshot(), graph_digest_attr="not-a-digest")
    with pytest.raises(WorkflowRevisionUnavailable):
        reader.get_authorized_revision(alice, "wf-1", "rev-1")


def test_missing_registered_graph_digest_rejected_in_strict_mode():
    alice = make_principal("alice")
    reader = _reader_with_revision(_sample_snapshot(), require=True)
    with pytest.raises(WorkflowRevisionUnavailable):
        reader.get_authorized_revision(alice, "wf-1", "rev-1")


def test_missing_registered_graph_digest_currently_allowed_pending_m1_registry():
    """Documents the open M1 dependency: no registry column exists yet, so
    production (non-strict) mode cannot reject yet. Remove when Alan ships
    WorkflowRevisionModel.graph_digest and strict mode becomes default."""
    alice = make_principal("alice")
    reader = _reader_with_revision(_sample_snapshot())
    revision = reader.get_authorized_revision(alice, "wf-1", "rev-1")
    assert revision.id == "rev-1"


# ---------------------------------------------------------------------------
# Registered-case end-to-end acceptance tests (M5 registry -> M4 -> M1)
# ---------------------------------------------------------------------------



REG_BASELINE_ID = "bl-0123456789abcdef"
REG_BASELINE_DIGEST = "a" * 64
REG_NODES = copy.deepcopy(INPUT_OUTPUT_NODES)
REG_EDGES = copy.deepcopy(INPUT_OUTPUT_EDGES)
REG_PAYLOAD = {"in1": "registered-claim-🚀"}


def _seed_registered_workflow(SessionLocal, owner, baseline_id=REG_BASELINE_ID, baseline_digest=REG_BASELINE_DIGEST):
    session = SessionLocal()
    try:
        from app.schemas.canonical_workflow import RequirementsBaselineReference

        workflow = WorkflowService(session).create_workflow(
            WorkflowCreate(
                name="Registered Claim WF",
                nodes=copy.deepcopy(REG_NODES),
                edges=copy.deepcopy(REG_EDGES),
                requirements_baseline=RequirementsBaselineReference(
                    baseline_id=baseline_id, baseline_digest=baseline_digest
                ),
            ),
            creator_id=owner.principal_id,
            principal=owner,
        )
        return workflow.id, workflow.active_revision_id
    finally:
        session.close()


def _make_registered_definition(case_id="case-1", definition_revision_id="definition-case-1"):
    from app.schemas.testing import TestCaseSchema as Member5TestCase
    from app.schemas.testing import TypedOutputAssertion

    case = Member5TestCase(
        test_case_id=case_id,
        name=case_id,
        description="Registered claim acceptance case",
        category="normal",
        sample_input=copy.deepcopy(REG_PAYLOAD),
        expected_behavior="Preserve the approved output",
        criterion_id=f"criterion-{case_id}",
        generation_source="structured_requirement",
        typed_assertions=[
            TypedOutputAssertion(assertion_type="exact_value", target_field="result", expected_value=REG_PAYLOAD["in1"])
        ],
    )
    from app.services.repair.recovery_contracts import BaselineTest
    from app.services.repair.receipt_verification import ImmutableTestDefinition
    from app.services.testing.definition_digest import compute_test_definition_digest

    reference = BaselineTest(test_id=case_id, definition_revision_id=definition_revision_id)
    return ImmutableTestDefinition(reference, compute_test_definition_digest(case), case)


def _make_registered_lookup(owner, scope, definition):
    from app.services.repair.receipt_verification import RegisteredVerificationBaseline, VerificationBaseline
    from app.services.testing.registered_case_registry import RegisteredTestCaseLookup

    class HostBaselineSource:
        def __init__(self, registered, scope):
            self._registered = registered
            self._scope = scope

        def get_baseline(self, principal, scope):
            if scope != self._scope:
                return None
            return self._registered

        def get_candidate_run(self, principal, scope, candidate_revision_id):
            return None

    baseline = VerificationBaseline(
        **scope.model_dump(), failed_tests=(), regression_tests=(definition.reference,)
    )
    registered = RegisteredVerificationBaseline(
        owner.principal_id, baseline, (REG_BASELINE_ID, REG_BASELINE_DIGEST), (definition,)
    )
    return RegisteredTestCaseLookup(HostBaselineSource(registered, scope))


def _resolve_registered(owner, scope, definition, definition_digest=None):
    from app.services.member4_execution_bindings import resolve_registered_case_for_execution

    return resolve_registered_case_for_execution(
        lookup=_make_registered_lookup(owner, scope, definition),
        principal=owner,
        scope=scope,
        baseline_id=REG_BASELINE_ID,
        baseline_digest=REG_BASELINE_DIGEST,
        case_id="case-1",
        definition_digest=definition_digest or definition.digest,
    )


def _run_registered_claim(SessionLocal, owner, scope, definition, counting_engine=None):
    import asyncio

    from app.services.member4_execution_bindings import execute_registered_case
    from app.services.member4_execution_bindings import M1AuthorizedRevisionReader, M1ExecutionReceiptStore
    from app.services.workflow_service import WorkflowService

    context = _resolve_registered(owner, scope, definition)
    payload = copy.deepcopy(dict(context.input_payload))
    session = SessionLocal()
    try:
        service = WorkflowService(session)
        revisions = M1AuthorizedRevisionReader(service, require_registered_graph_digest=True)
        receipts = M1ExecutionReceiptStore(WorkflowService(session), inputs=payload)
        from app.services.member4_execution_bindings import M4EngineRunner

        runner = counting_engine if counting_engine is not None else M4EngineRunner()
        result = asyncio.run(
            execute_registered_case(
                lookup=_make_registered_lookup(owner, scope, definition),
                principal=owner,
                scope=scope,
                baseline_id=REG_BASELINE_ID,
                baseline_digest=REG_BASELINE_DIGEST,
                case_id="case-1",
                definition_digest=definition.digest,
                receipts=receipts,
                revisions=revisions,
                runner=runner,
            )
        )
        return result, context
    finally:
        session.close()


def test_registered_case_end_to_end_successful_claim(db_env):
    _engine, SessionLocal = db_env
    from app.services.repair.recovery_contracts import RecoveryScope

    alice = make_principal("alice")
    workflow_id, revision_id = _seed_registered_workflow(SessionLocal, alice)
    scope = RecoveryScope(
        workflow_id=workflow_id, workflow_revision_id=revision_id, execution_run_id="reg-run-1"
    )
    definition = _make_registered_definition()
    counting = CountingEngine()
    result, context = _run_registered_claim(SessionLocal, alice, scope, definition, counting)

    assert result.status == "SUCCESS"
    assert result.execution_id
    assert counting.calls and len(counting.calls) == 1

    row = fetch_row(SessionLocal, result.execution_id)
    assert row.case_id == "case-1"
    assert row.definition_digest == definition.digest
    assert row.definition_revision_id == definition.reference.definition_revision_id
    assert row.revision_id == revision_id
    from app.services.member4_execution_adapter import registered_case_claim_key

    assert row.idempotency_key == registered_case_claim_key(
        workflow_id, revision_id, "reg-run-1", "case-1"
    )

    session = SessionLocal()
    try:
        from app.services.workflow_service import WorkflowService

        provenance = WorkflowService(session).get_registered_case_provenance(result.execution_id, alice)
    finally:
        session.close()
    assert provenance is not None
    assert provenance.case_id == "case-1"
    assert provenance.definition_digest == definition.digest
    assert provenance.definition_revision_id == definition.reference.definition_revision_id
    assert provenance.workflow_revision_id == revision_id


def test_registered_case_identical_replay_returns_existing_execution(db_env):
    _engine, SessionLocal = db_env
    from app.services.repair.recovery_contracts import RecoveryScope

    alice = make_principal("alice")
    workflow_id, revision_id = _seed_registered_workflow(SessionLocal, alice)
    scope = RecoveryScope(
        workflow_id=workflow_id, workflow_revision_id=revision_id, execution_run_id="reg-run-replay"
    )
    definition = _make_registered_definition()
    counting = CountingEngine()

    first, _ = _run_registered_claim(SessionLocal, alice, scope, definition, counting)
    second, _ = _run_registered_claim(SessionLocal, alice, scope, definition, counting)

    assert second.execution_id == first.execution_id
    assert len(counting.calls) == 1

    session = SessionLocal()
    try:
        rows = session.query(WorkflowExecutionModel).filter_by(
            workflow_id=workflow_id
        ).all()
        rows = [r for r in rows if r.case_id == "case-1"]
    finally:
        session.close()
    assert len(rows) == 1




def test_registered_case_conflicting_replay_rejected(db_env):
    _engine, SessionLocal = db_env
    from app.services.repair.recovery_contracts import RecoveryScope

    alice = make_principal("alice")
    workflow_id, revision_id = _seed_registered_workflow(SessionLocal, alice)
    scope = RecoveryScope(
        workflow_id=workflow_id, workflow_revision_id=revision_id, execution_run_id="reg-run-conflict"
    )
    definition = _make_registered_definition()
    first, _ = _run_registered_claim(SessionLocal, alice, scope, definition)

    conflicting_definition = _make_registered_definition(definition_revision_id="definition-case-1-v2")
    conflicting_lookup = _make_registered_lookup(alice, scope, conflicting_definition)

    from app.services.member4_execution_bindings import resolve_registered_case_for_execution

    context = resolve_registered_case_for_execution(
        lookup=conflicting_lookup,
        principal=alice,
        scope=scope,
        baseline_id=REG_BASELINE_ID,
        baseline_digest=REG_BASELINE_DIGEST,
        case_id="case-1",
        definition_digest=conflicting_definition.digest,
    )
    assert context.definition_revision_id == "definition-case-1-v2"

    from app.services.member4_execution_adapter import IdempotencyConflict
    from app.services.member4_execution_bindings import execute_registered_case
    from app.services.member4_execution_bindings import M1AuthorizedRevisionReader, M1ExecutionReceiptStore
    from app.services.workflow_service import WorkflowService
    import asyncio

    payload = copy.deepcopy(dict(context.input_payload))
    session = SessionLocal()
    try:
        service = WorkflowService(session)
        revisions = M1AuthorizedRevisionReader(service, require_registered_graph_digest=True)
        receipts = M1ExecutionReceiptStore(WorkflowService(session), inputs=payload)
        from app.services.member4_execution_bindings import M4EngineRunner

        with pytest.raises(IdempotencyConflict):
            asyncio.run(
                execute_registered_case(
                    lookup=conflicting_lookup,
                    principal=alice,
                    scope=scope,
                    baseline_id=REG_BASELINE_ID,
                    baseline_digest=REG_BASELINE_DIGEST,
                    case_id="case-1",
                    definition_digest=conflicting_definition.digest,
                    receipts=receipts,
                    revisions=revisions,
                    runner=M4EngineRunner(),
                )
            )
    finally:
        session.close()

    session = SessionLocal()
    try:
        rows = session.query(WorkflowExecutionModel).filter_by(
            workflow_id=workflow_id
        ).all()
        rows = [r for r in rows if r.case_id == "case-1"]
        assert len(rows) == 1
        row = rows[0]
    finally:
        session.close()
    assert row.definition_revision_id == definition.reference.definition_revision_id


def test_registered_case_missing_definition_revision_fails_closed(db_env):
    _engine, SessionLocal = db_env
    from app.services.repair.recovery_contracts import RecoveryScope

    alice = make_principal("alice")
    workflow_id, revision_id = _seed_registered_workflow(SessionLocal, alice)
    scope = RecoveryScope(
        workflow_id=workflow_id, workflow_revision_id=revision_id, execution_run_id="reg-run-missing"
    )

    before = SessionLocal()
    try:
        count_before = before.query(WorkflowExecutionModel).count()
    finally:
        before.close()

    # A real M5 registry cannot emit an empty definition revision because
    # Identifier strips and requires at least one character. Exercise the M4
    # fail-closed validation with an incomplete context shape.
    class IncompleteContext:
        case_id = "case-1"
        workflow_id = scope.workflow_id
        workflow_revision_id = scope.workflow_revision_id
        baseline_id = REG_BASELINE_ID
        baseline_digest = REG_BASELINE_DIGEST
        definition_digest = "b" * 64
        definition_revision_id = None
        input_payload = copy.deepcopy(REG_PAYLOAD)
        input_digest = _input_digest(REG_PAYLOAD)
        typed_assertions = ()

    class IncompleteLookup:
        def resolve_registered_case(self, *args, **kwargs):
            return IncompleteContext()

    from app.services.member4_execution_bindings import resolve_registered_case_for_execution
    from app.services.member4_execution_adapter import ReceiptIntegrityError

    with pytest.raises(ReceiptIntegrityError):
        resolve_registered_case_for_execution(
            lookup=IncompleteLookup(),
            principal=alice,
            scope=scope,
            baseline_id=REG_BASELINE_ID,
            baseline_digest=REG_BASELINE_DIGEST,
            case_id="case-1",
            definition_digest="b" * 64,
        )

    after = SessionLocal()
    try:
        count_after = after.query(WorkflowExecutionModel).count()
    finally:
        after.close()
    assert count_after == count_before


def test_registered_case_provenance_readback_and_authorization(db_env):
    _engine, SessionLocal = db_env
    from app.services.repair.recovery_contracts import RecoveryScope
    from fastapi import HTTPException

    alice = make_principal("alice")
    bob = make_principal("bob")
    workflow_id, revision_id = _seed_registered_workflow(SessionLocal, alice)
    scope = RecoveryScope(
        workflow_id=workflow_id, workflow_revision_id=revision_id, execution_run_id="reg-run-prov"
    )
    definition = _make_registered_definition()
    result, _ = _run_registered_claim(SessionLocal, alice, scope, definition)

    session = SessionLocal()
    try:
        from app.services.workflow_service import WorkflowService

        provenance = WorkflowService(session).get_registered_case_provenance(result.execution_id, alice)
    finally:
        session.close()
    assert provenance is not None
    assert provenance.case_id == "case-1"
    assert provenance.definition_digest == definition.digest
    assert provenance.definition_revision_id == definition.reference.definition_revision_id
    assert provenance.workflow_revision_id == revision_id

    session = SessionLocal()
    try:
        from app.services.workflow_service import WorkflowService

        with pytest.raises(HTTPException) as exc:
            WorkflowService(session).get_registered_case_provenance(result.execution_id, bob)
    finally:
        session.close()
    assert exc.value.status_code == 403


def test_registered_case_durability_after_session_close(db_env):
    _engine, SessionLocal = db_env
    from app.services.repair.recovery_contracts import RecoveryScope

    alice = make_principal("alice")
    workflow_id, revision_id = _seed_registered_workflow(SessionLocal, alice)
    scope = RecoveryScope(
        workflow_id=workflow_id, workflow_revision_id=revision_id, execution_run_id="reg-run-durable"
    )
    definition = _make_registered_definition()
    result, _ = _run_registered_claim(SessionLocal, alice, scope, definition)

    session = SessionLocal()
    try:
        from app.services.workflow_service import WorkflowService

        provenance = WorkflowService(session).get_registered_case_provenance(result.execution_id, alice)
        row = session.query(WorkflowExecutionModel).filter_by(id=result.execution_id).one()
    finally:
        session.close()

    assert row.case_id == "case-1"
    assert row.definition_revision_id == definition.reference.definition_revision_id
    assert provenance is not None
    assert provenance.case_id == "case-1"

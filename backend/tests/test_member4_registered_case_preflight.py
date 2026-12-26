"""Fail-closed registered-case preflight boundary tests.

The registry lookup doubles here are test stubs for Member 5's
``RegisteredTestCaseLookup`` (not published into this tree yet); they
exercise only Member 4's validation boundary. Case-bound execution must
never claim or dispatch while durable case binding is unavailable.
"""

import asyncio
import copy
import inspect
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
from app.schemas.workflow import WorkflowCreate
from app.services.member4_execution_adapter import ReceiptIntegrityError, _input_digest
from app.services.member4_execution_bindings import (
    build_authorized_execution_adapter,
    execute_registered_case,
    resolve_registered_case_for_execution,
)
from app.services.repair.recovery_contracts import RecoveryScope
from app.services.workflow_service import WorkflowService

ISSUER = "https://test-project.supabase.co/auth/v1"
BASELINE_ID = "bl-0123456789abcdef"
BASELINE_DIGEST = "a" * 64
CASE_ID = "case-1"
DEFINITION_DIGEST = "b" * 64
DEFINITION_REVISION_ID = "defrev-1"
SCOPE = RecoveryScope(
    workflow_id="wf-1", workflow_revision_id="rev-1", execution_run_id="orig-run"
)
PAYLOAD = {"in1": "case-value-മലയാളം"}

NODES = [
    {"id": "in1", "type": "Input", "name": "Input", "position": {"x": 0, "y": 0}, "config": {"required": True}},
    {"id": "out1", "type": "Output", "name": "Output", "position": {"x": 1, "y": 0}, "config": {}},
]
EDGES = [{"id": "e1", "source": "in1", "target": "out1"}]


def make_principal(subject="alice", authenticated=True):
    return VerifiedPrincipal(
        principal_id=derive_principal_id(ISSUER, subject),
        issuer=ISSUER,
        subject=subject,
        provider_role="authenticated",
        roles=["user"],
        permissions=DEFAULT_USER_PERMISSIONS,
        is_authenticated=authenticated,
    )


def make_context(**overrides):
    fields = {
        "case_id": CASE_ID,
        "workflow_id": SCOPE.workflow_id,
        "workflow_revision_id": SCOPE.workflow_revision_id,
        "baseline_id": BASELINE_ID,
        "baseline_digest": BASELINE_DIGEST,
        "definition_digest": DEFINITION_DIGEST,
        "definition_revision_id": DEFINITION_REVISION_ID,
        "input_digest": _input_digest(PAYLOAD),
        "input_payload": copy.deepcopy(PAYLOAD),
        "typed_assertions": (),
    }
    fields.update(overrides)
    return SimpleNamespace(**fields)


class StubLookup:
    """Test double for Member 5's RegisteredTestCaseLookup (structural)."""

    def __init__(self, context):
        self._context = context
        self.calls = 0

    def resolve_registered_case(self, principal, scope, *, baseline_id, baseline_digest, case_id, definition_digest):
        self.calls += 1
        return self._context


def resolve(lookup, principal=None, **overrides):
    kwargs = {
        "lookup": lookup,
        "principal": principal or make_principal(),
        "scope": SCOPE,
        "baseline_id": BASELINE_ID,
        "baseline_digest": BASELINE_DIGEST,
        "case_id": CASE_ID,
        "definition_digest": DEFINITION_DIGEST,
    }
    kwargs.update(overrides)
    return resolve_registered_case_for_execution(**kwargs)


def test_successful_resolution_returns_validated_context():
    lookup = StubLookup(make_context())
    context = resolve(lookup)
    assert context.case_id == CASE_ID
    assert context.input_digest == _input_digest(PAYLOAD)
    assert lookup.calls == 1


def test_case_bound_execution_fails_closed_without_durable_binding():
    lookup = StubLookup(make_context())
    with pytest.raises(ReceiptIntegrityError, match="durable receipt binding"):
        asyncio.run(
            execute_registered_case(
                lookup=lookup,
                principal=make_principal(),
                scope=SCOPE,
                baseline_id=BASELINE_ID,
                baseline_digest=BASELINE_DIGEST,
                case_id=CASE_ID,
                definition_digest=DEFINITION_DIGEST,
            )
        )
    assert lookup.calls == 1  # resolution happened; dispatch structurally impossible


def test_missing_lookup_or_context_rejected():
    with pytest.raises(PermissionError):
        resolve(None)
    with pytest.raises(PermissionError):
        resolve(StubLookup(None))


def test_unauthenticated_principal_rejected_before_lookup():
    lookup = StubLookup(make_context())
    with pytest.raises(PermissionError):
        resolve(lookup, principal=make_principal(authenticated=False))
    assert lookup.calls == 0


@pytest.mark.parametrize(
    "field,value",
    [
        ("workflow_id", "wf-other"),
        ("workflow_revision_id", "rev-other"),
        ("baseline_id", "bl-0000000000000000"),
        ("baseline_digest", "c" * 64),
        ("case_id", "case-other"),
        ("definition_digest", "d" * 64),
    ],
)
def test_context_scope_mismatch_rejected(field, value):
    lookup = StubLookup(make_context(**{field: value}))
    with pytest.raises(ReceiptIntegrityError, match="does not match the authorized scope"):
        resolve(lookup)


def test_input_digest_mismatch_and_malformed_rejected():
    wrong = StubLookup(make_context(input_digest=_input_digest({"in1": "other"})))
    with pytest.raises(ReceiptIntegrityError, match="does not match its payload"):
        resolve(wrong)
    malformed = StubLookup(make_context(input_digest="not-a-digest"))
    with pytest.raises(ReceiptIntegrityError, match="does not match its payload"):
        resolve(malformed)


def test_missing_context_fields_rejected():
    context = make_context()
    del context.typed_assertions
    with pytest.raises(ReceiptIntegrityError, match="incomplete"):
        resolve(StubLookup(context))
    non_mapping = StubLookup(make_context(input_payload=["not", "a", "mapping"]))
    with pytest.raises(ReceiptIntegrityError):
        resolve(non_mapping)


def test_client_supplied_payload_cannot_be_injected():
    params = inspect.signature(execute_registered_case).parameters
    assert "inputs" not in params and "engine" not in params and "db" not in params
    with pytest.raises(TypeError):
        asyncio.run(
            execute_registered_case(
                lookup=StubLookup(make_context()),
                principal=make_principal(),
                scope=SCOPE,
                baseline_id=BASELINE_ID,
                baseline_digest=BASELINE_DIGEST,
                case_id=CASE_ID,
                definition_digest=DEFINITION_DIGEST,
                inputs={"in1": "client-forged"},
            )
        )


@pytest.fixture
def db_env(tmp_path):
    engine = create_engine(
        f"sqlite:///{(tmp_path / 'preflight.db').as_posix()}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )

    @event.listens_for(engine, "connect")
    def _pragma(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.close()

    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    yield SessionLocal
    engine.dispose()


def test_ordinary_execution_unaffected(db_env):
    alice = make_principal("alice")
    session = db_env()
    try:
        wf = WorkflowService(session).create_workflow(
            WorkflowCreate(name="Ordinary WF", nodes=copy.deepcopy(NODES), edges=copy.deepcopy(EDGES)),
            creator_id=alice.principal_id,
        )
        workflow_id, revision_id = wf.id, wf.active_revision_id
    finally:
        session.close()

    session = db_env()
    try:
        adapter = build_authorized_execution_adapter(session, inputs={"in1": "ordinary"})
        result = asyncio.run(
            adapter.execute(
                principal=alice,
                workflow_id=workflow_id,
                workflow_revision_id=revision_id,
                idempotency_key="ordinary-key",
                inputs={"in1": "ordinary"},
            )
        )
    finally:
        session.close()
    assert result.status == "SUCCESS"
    assert result.receipt.is_trusted is True


def test_definition_revision_extracted_from_context():
    lookup = StubLookup(make_context())
    context = resolve(lookup)
    assert context.definition_revision_id == DEFINITION_REVISION_ID


def test_missing_definition_revision_rejected():
    ctx = make_context()
    del ctx.definition_revision_id
    with pytest.raises(ReceiptIntegrityError):
        resolve(StubLookup(ctx))


@pytest.mark.parametrize("value", ["", "   ", " bad", "bad ", "a" * 129, None, 123])
def test_invalid_definition_revision_rejected(value):
    ctx = make_context(definition_revision_id=value)
    with pytest.raises(ReceiptIntegrityError):
        resolve(StubLookup(ctx))


def test_definition_revision_forwarded_to_claim():
    import asyncio
    from app.services.member4_execution_adapter import ClaimState, ExecutionClaim

    class FakeReceipts:
        def __init__(self):
            self.claim_calls = []

        def claim(self, **kwargs):
            return None

        def persist_terminal(self, claim, report):
            return None

        def get_authorized_receipt(self, principal, execution_id):
            return None

        def claim_registered_case(self, **kwargs):
            self.claim_calls.append(kwargs)
            return ExecutionClaim(
                state=ClaimState.IN_PROGRESS,
                execution_id="exec-1",
                owner_id=kwargs["owner_id"],
                workflow_id=kwargs["workflow_id"],
                workflow_revision_id=kwargs["workflow_revision_id"],
                idempotency_key=kwargs["idempotency_key"],
                input_digest=kwargs["input_digest"],
                case_id=kwargs["case_id"],
                definition_digest=kwargs["definition_digest"],
            )

        def get_registered_case_provenance(self, principal, execution_id):
            return None

    from app.services.member4_execution_bindings import canonical_graph_digest

    class FakeRevisions:
        def get_authorized_revision(self, principal, workflow_id, revision_id):
            snapshot = {
                "id": workflow_id,
                "name": "WF",
                "nodes": NODES,
                "edges": EDGES,
                "metadata": {
                    "requirements_baseline": {
                        "baseline_id": BASELINE_ID,
                        "baseline_digest": BASELINE_DIGEST,
                    }
                },
            }
            return SimpleNamespace(
                id=revision_id,
                workflow_id=workflow_id,
                snapshot=snapshot,
                is_candidate=False,
                graph_digest=canonical_graph_digest(snapshot),
                requirements_baseline={
                    "baseline_id": BASELINE_ID,
                    "baseline_digest": BASELINE_DIGEST,
                },
            )

    receipts = FakeReceipts()
    principal = make_principal()
    asyncio.run(
        execute_registered_case(
            lookup=StubLookup(make_context()),
            principal=principal,
            scope=SCOPE,
            baseline_id=BASELINE_ID,
            baseline_digest=BASELINE_DIGEST,
            case_id=CASE_ID,
            definition_digest=DEFINITION_DIGEST,
            receipts=receipts,
            revisions=FakeRevisions(),
        )
    )
    assert len(receipts.claim_calls) == 1
    assert receipts.claim_calls[0]["definition_revision_id"] == DEFINITION_REVISION_ID

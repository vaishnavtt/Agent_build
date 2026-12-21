"""Real M5 registry -> M4 preflight integration.

Uses the actual ``RegisteredTestCaseLookup.resolve_registered_case`` from
Member 5 (``app.services.testing.registered_case_registry``) — the registry
itself is never mocked. Only the host-side ``VerificationEvidenceSource``
is stubbed, supplying a controlled authoritative baseline (the production
M1/M2 source is still pending). No execution is claimed or dispatched:
case-bound execution remains fail-closed until durable receipt binding
(case_id/definition_digest persistence) is approved.
"""

import asyncio
import copy
import inspect
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401
from app.database.base import Base
from app.models.workflow import WorkflowExecutionModel, WorkflowRevisionModel
from app.schemas.testing import TestCaseSchema as Member5TestCase
from app.schemas.testing import TypedOutputAssertion
from app.schemas.workflow import WorkflowCreate
from app.services.member4_execution_adapter import ReceiptIntegrityError, _input_digest
from app.services.member4_execution_bindings import (
    build_authorized_execution_adapter,
    execute_registered_case,
    resolve_registered_case_for_execution,
)
from app.services.repair.receipt_verification import (
    ImmutableTestDefinition,
    RegisteredVerificationBaseline,
)
from app.services.repair.recovery_contracts import BaselineTest, RecoveryScope, VerificationBaseline
from app.services.testing.definition_digest import compute_test_definition_digest
from app.services.testing.registered_case_registry import RegisteredTestCaseLookup
from app.services.workflow_service import WorkflowService
from tests.conftest import make_test_principal


class RevisionAwareRegistryLookup:
    """Mirror the published M5 branch definition-revision context field.

    The base M5 registry context does not yet carry ``definition_revision_id``.
    This wrapper copies the authoritative ``BaselineTest`` revision from the
    registered baseline, matching
    ``origin/integration/member5-definition-revision`` (63c9cda). The real M5
    registry still performs every resolution check.
    """

    def __init__(self, inner, registered):
        self.inner = inner
        self._registered = registered

    def resolve_registered_case(self, principal, scope, **kwargs):
        from types import SimpleNamespace

        context = self.inner.resolve_registered_case(principal, scope, **kwargs)
        if context is None:
            return None
        matches = [
            definition
            for definition in self._registered.definitions
            if definition.case.test_case_id == context.case_id
            and definition.digest == context.definition_digest
        ]
        data = dict(vars(context))
        if len(matches) == 1:
            data["definition_revision_id"] = matches[0].reference.definition_revision_id
        return SimpleNamespace(**data)

    def get_registered_case(self, *args, **kwargs):
        return self.resolve_registered_case(*args, **kwargs)

BASELINE_ID = "bl-0123456789abcdef"
BASELINE_DIGEST = "a" * 64
PAYLOAD = {"in1": "മലയാളം-🚀"}
DEFINITION_DIGEST_PLACEHOLDER = "b" * 64

NODES = [
    {"id": "in1", "type": "Input", "name": "Input", "position": {"x": 0, "y": 0}, "config": {"required": True}},
    {"id": "out1", "type": "Output", "name": "Output", "position": {"x": 1, "y": 0}, "config": {}},
]
EDGES = [{"id": "e1", "source": "in1", "target": "out1"}]


class HostBaselineSource:
    """Host-side VerificationEvidenceSource stub (baseline supply only).

    The M5 registry itself is real; only the authoritative baseline
    *source* is controlled here, pending the M1/M2 production source.
    """

    def __init__(self, registered, scope):
        self._registered = registered
        self._scope = scope

    def get_baseline(self, principal, scope):
        if scope != self._scope:
            return None
        return self._registered

    def get_candidate_run(self, principal, scope, candidate_revision_id):
        return None


def make_definition(case_id="case-1", sample_input=None, expected="മലയാളം-🚀"):
    case = Member5TestCase(
        test_case_id=case_id,
        name=case_id,
        description="Real registry preflight case",
        category="normal",
        sample_input=copy.deepcopy(sample_input if sample_input is not None else PAYLOAD),
        expected_behavior="Preserve the approved output",
        criterion_id=f"criterion-{case_id}",
        generation_source="structured_requirement",
        typed_assertions=[
            TypedOutputAssertion(assertion_type="exact_value", target_field="result", expected_value=expected)
        ],
    )
    reference = BaselineTest(test_id=case_id, definition_revision_id=f"definition-{case_id}")
    return ImmutableTestDefinition(reference, compute_test_definition_digest(case), case)


@pytest.fixture
def db_env(tmp_path):
    engine = create_engine(
        f"sqlite:///{(tmp_path / 'real_registry.db').as_posix()}",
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


@pytest.fixture
def seeded(db_env):
    owner = make_test_principal("registry-owner")
    session = db_env()
    try:
        wf = WorkflowService(session).create_workflow(
            WorkflowCreate(name="Registry WF", nodes=copy.deepcopy(NODES), edges=copy.deepcopy(EDGES)),
            creator_id=owner.principal_id,
        )
        workflow_id, revision_id = wf.id, wf.active_revision_id
    finally:
        session.close()
    scope = RecoveryScope(
        workflow_id=workflow_id, workflow_revision_id=revision_id, execution_run_id="orig-run"
    )
    definition = make_definition()
    baseline = VerificationBaseline(
        **scope.model_dump(), failed_tests=(), regression_tests=(definition.reference,)
    )
    registered = RegisteredVerificationBaseline(
        owner.principal_id, baseline, (BASELINE_ID, BASELINE_DIGEST), (definition,)
    )
    raw_lookup = RegisteredTestCaseLookup(HostBaselineSource(registered, scope))
    lookup = RevisionAwareRegistryLookup(raw_lookup, registered)
    return owner, scope, definition, lookup


def _resolve(lookup, principal, scope, **overrides):
    kwargs = {
        "lookup": lookup,
        "principal": principal,
        "scope": scope,
        "baseline_id": BASELINE_ID,
        "baseline_digest": BASELINE_DIGEST,
        "case_id": "case-1",
        "definition_digest": overrides.pop("definition_digest", None),
    }
    kwargs.update(overrides)
    return resolve_registered_case_for_execution(**kwargs)


def test_real_registry_resolution_success(seeded):
    owner, scope, definition, lookup = seeded
    context = _resolve(lookup, owner, scope, definition_digest=definition.digest)
    assert context.case_id == "case-1"
    assert context.workflow_id == scope.workflow_id
    assert context.workflow_revision_id == scope.workflow_revision_id
    assert context.baseline_id == BASELINE_ID
    assert context.baseline_digest == BASELINE_DIGEST
    assert context.definition_digest == definition.digest
    assert context.input_payload == PAYLOAD
    assert context.input_digest == _input_digest(PAYLOAD)
    assert context.typed_assertions == tuple(definition.case.typed_assertions)
    assert context.definition_revision_id == definition.reference.definition_revision_id


def test_real_registry_base_context_carries_authoritative_revision(seeded):
    owner, scope, definition, lookup = seeded
    context = _resolve(
        lookup.inner,
        owner,
        scope,
        definition_digest=definition.digest,
    )
    assert context.definition_revision_id == definition.reference.definition_revision_id

    malformed = ImmutableTestDefinition(
        BaselineTest.model_construct(test_id="case-1"),
        definition.digest,
        definition.case,
    )
    malformed_lookup = RegisteredTestCaseLookup(
        HostBaselineSource(
            RegisteredVerificationBaseline(
                owner.principal_id,
                scope_baseline(scope, malformed),
                (BASELINE_ID, BASELINE_DIGEST),
                (malformed,),
            ),
            scope,
        )
    )
    with pytest.raises(PermissionError):
        _resolve(
            malformed_lookup,
            owner,
            scope,
            definition_digest=definition.digest,
        )


def test_real_registry_base_context_without_revision_fails_closed(seeded):
    owner, scope, definition, lookup = seeded

    class MissingRevisionLookup:
        def resolve_registered_case(self, *args, **kwargs):
            context = lookup.inner.resolve_registered_case(*args, **kwargs)
            assert context is not None
            assert context.definition_revision_id == definition.reference.definition_revision_id
            fields = dict(vars(context))
            del fields["definition_revision_id"]
            return SimpleNamespace(**fields)

    with pytest.raises(ReceiptIntegrityError, match="incomplete|revision"):
        _resolve(
            MissingRevisionLookup(),
            owner,
            scope,
            definition_digest=definition.digest,
        )


def test_real_registry_missing_case_fails_closed(seeded):
    owner, scope, definition, lookup = seeded
    with pytest.raises(PermissionError):
        _resolve(lookup, owner, scope, definition_digest=definition.digest, case_id="unknown-case")


def test_real_registry_wrong_definition_digest_fails_closed(seeded):
    owner, scope, definition, lookup = seeded
    with pytest.raises(PermissionError):
        _resolve(lookup, owner, scope, definition_digest="0" * 64)


@pytest.mark.parametrize("field,value", [("baseline_id", "bl-0000000000000000"), ("baseline_digest", "c" * 64)])
def test_real_registry_wrong_baseline_fails_closed(seeded, field, value):
    owner, scope, definition, lookup = seeded
    with pytest.raises(PermissionError):
        _resolve(lookup, owner, scope, definition_digest=definition.digest, **{field: value})


def test_real_registry_wrong_scope_and_principal_fail_closed(seeded):
    owner, scope, definition, lookup = seeded
    other_scope = scope.model_copy(update={"workflow_revision_id": "rev-other"})
    with pytest.raises(PermissionError):
        _resolve(lookup, owner, other_scope, definition_digest=definition.digest)
    outsider = make_test_principal("outsider")
    with pytest.raises(PermissionError):
        _resolve(lookup, outsider, scope, definition_digest=definition.digest)


def test_real_registry_tampered_definition_digest_rejected(seeded):
    owner, scope, definition, lookup = seeded
    tampered_case = definition.case.model_copy(update={"sample_input": {"in1": "tampered"}})
    tampered = ImmutableTestDefinition(definition.reference, definition.digest, tampered_case)
    baseline = RegisteredVerificationBaseline(
        owner.principal_id,
        scope_baseline(scope, tampered),
        (BASELINE_ID, BASELINE_DIGEST),
        (tampered,),
    )
    tampered_lookup = RegisteredTestCaseLookup(HostBaselineSource(baseline, scope))
    # Even the originally-correct definition digest no longer matches the
    # mutated case content inside the registry.
    with pytest.raises(PermissionError):
        _resolve(tampered_lookup, owner, scope, definition_digest=definition.digest)


def scope_baseline(scope, definition):
    return VerificationBaseline(
        **scope.model_dump(), failed_tests=(), regression_tests=(definition.reference,)
    )


def test_execute_registered_case_never_dispatches(seeded, db_env):
    owner, scope, definition, lookup = seeded
    signature = inspect.signature(execute_registered_case)
    assert "inputs" not in signature.parameters
    assert "engine" not in signature.parameters
    assert "db" not in signature.parameters
    session = db_env()
    try:
        rev_before = session.query(WorkflowRevisionModel).filter_by(id=scope.workflow_revision_id).one()
        snapshot_before = copy.deepcopy(rev_before.snapshot)
        executions_before = session.query(WorkflowExecutionModel).count()
    finally:
        session.close()
    with pytest.raises(ReceiptIntegrityError, match="durable receipt binding"):
        asyncio.run(
            execute_registered_case(
                lookup=lookup,
                principal=owner,
                scope=scope,
                baseline_id=BASELINE_ID,
                baseline_digest=BASELINE_DIGEST,
                case_id="case-1",
                definition_digest=definition.digest,
            )
        )
    session = db_env()
    try:
        assert session.query(WorkflowExecutionModel).count() == executions_before
        rev_after = session.query(WorkflowRevisionModel).filter_by(id=scope.workflow_revision_id).one()
        assert rev_after.snapshot == snapshot_before
    finally:
        session.close()


def test_ordinary_execution_unaffected(seeded, db_env):
    owner, scope, _definition, _lookup = seeded
    session = db_env()
    try:
        adapter = build_authorized_execution_adapter(session, inputs={"in1": "ordinary"})
        result = asyncio.run(
            adapter.execute(
                principal=owner,
                workflow_id=scope.workflow_id,
                workflow_revision_id=scope.workflow_revision_id,
                idempotency_key="ordinary-k",
                inputs={"in1": "ordinary"},
            )
        )
    finally:
        session.close()
    assert result.status == "SUCCESS"
    assert result.receipt.is_trusted is True

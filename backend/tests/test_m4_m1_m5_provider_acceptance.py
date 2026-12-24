"""DB-backed M4/M1/M5 provider acceptance.

This suite is **DB-backed acceptance**, not a contract mock suite:

* SQLite database is created by the real Alembic migration chain (head = 010).
* Authoritative baselines are registered through M1 ``RequirementBaselineService``.
* Workflows/revisions are created through M1 ``WorkflowService`` with an
  authoritative ``RequirementsBaselineReference`` (snapshot metadata,
  baseline columns, graph digest).
* Registered-case claims, terminal writes, receipts, and protected provenance
  are read from the real M1 persistence provider (``M1ExecutionReceiptStore``
  over ``WorkflowService``, file-backed DB, fresh engine after "restart").
* The M5 registry is the real ``RegisteredTestCaseLookup`` with the real
  ``RegisteredTestCaseContext.definition_revision_id`` contract.
* The M4 adapter and the real M4 execution engine perform the execution.

The only fixture stand-in is the host-side ``VerificationEvidenceSource``
supply of ``RegisteredVerificationBaseline`` (no production M1/M2 source exists
yet) and a counting wrapper around the real M4 engine to observe dispatch
counts. No M1 persistence, provenance, receipt, or M5 registry logic is faked.
"""

from __future__ import annotations

import asyncio
import copy
import inspect

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401
from app.database.base import Base  # noqa: F401
from app.database.migration_runner import run_migrations
from app.models.workflow import WorkflowExecutionModel
from app.schemas.canonical_workflow import RequirementsBaselineReference
from app.schemas.testing import TestCaseSchema as Member5TestCase
from app.schemas.testing import TypedOutputAssertion
from app.schemas.workflow import (
    ExecutionClaimRequest,
    WorkflowCreate,
    WorkflowExecutionUpdate,
)
from app.services.member4_execution_adapter import (
    CaseBindingError,
    IdempotencyConflict,
    Member4AuthorizedExecutionAdapter,
    ReceiptIntegrityError,
    RegisteredCaseBinding,
    RegisteredCaseReceiptReader,
    WorkflowRevisionUnavailable,
    _input_digest,
)
from app.services.member4_execution_bindings import (
    M1AuthorizedRevisionReader,
    M1ExecutionReceiptStore,
    M4EngineRunner,
    build_authorized_execution_adapter,
    execute_registered_case,
    registered_case_idempotency_key,
)
from app.services.reliability.orchestration import ReliabilityOrchestrator
from app.services.repair.receipt_verification import (
    ImmutableTestDefinition,
    RegisteredVerificationBaseline,
    TerminalReceiptAssertions,
)
from app.services.repair.recovery_contracts import (
    BaselineTest,
    RecoveryScope,
    VerificationBaseline,
)
from app.services.requirement_analysis_service import RequirementAnalysisService
from app.services.requirement_baseline_service import RequirementBaselineService
from app.services.testing.definition_digest import compute_test_definition_digest
from app.services.testing.registered_case_registry import (
    RegisteredTestCaseContext,
    RegisteredTestCaseLookup,
)
from app.services.workflow_service import WorkflowService
from tests.conftest import make_test_principal

PAYLOAD = {"in1": "മലയാളം-🚀"}
EXPECTED = "മലയാളം-🚀"
CASE_ID = "case-1"
DEFINITION_REVISION_ID = "definition-case-1"
NODES = [
    {"id": "in1", "type": "Input", "name": "Input", "position": {"x": 0, "y": 0}, "config": {"required": True}},
    {"id": "out1", "type": "Output", "name": "Output", "position": {"x": 1, "y": 0}, "config": {}},
]
EDGES = [{"id": "e1", "source": "in1", "target": "out1"}]


class CountingEngine:
    """Observe dispatch count around the real M4 execution engine."""

    def __init__(self) -> None:
        from app.engine.runner import execution_engine

        self._real = execution_engine
        self.dispatch_count = 0

    async def execute(self, workflow=None, inputs=None, execution_id=None, **kwargs):
        self.dispatch_count += 1
        return await self._real.execute(
            workflow=workflow, inputs=inputs, execution_id=execution_id
        )


class HostEvidenceSource:
    """Host-side baseline source fixture; M5 registry logic remains real."""

    def __init__(self, registered, scope):
        self._registered = registered
        self._scope = scope

    def get_baseline(self, principal, scope):
        if not getattr(principal, "is_authenticated", False):
            return None
        if principal.principal_id != self._registered.subject_id:
            return None
        if scope != self._scope:
            return None
        return self._registered

    def get_candidate_run(self, principal, scope, candidate_revision_id):
        return None


def make_definition(
    *,
    case_id: str = CASE_ID,
    definition_revision_id: str = DEFINITION_REVISION_ID,
    sample_input=None,
):
    case = Member5TestCase(
        test_case_id=case_id,
        name=case_id,
        description="Provider-backed acceptance definition",
        category="normal",
        sample_input=copy.deepcopy(sample_input if sample_input is not None else PAYLOAD),
        expected_behavior="Preserve the approved output",
        criterion_id=f"criterion-{case_id}",
        generation_source="structured_requirement",
        typed_assertions=[
            TypedOutputAssertion(
                assertion_type="exact_value",
                target_field="result",
                expected_value=EXPECTED,
            )
        ],
    )
    reference = BaselineTest(
        test_id=case_id, definition_revision_id=definition_revision_id
    )
    return ImmutableTestDefinition(
        reference, compute_test_definition_digest(case), case
    )


def registered_baseline(owner, scope, baseline_id, baseline_digest, definitions):
    baseline = VerificationBaseline(
        **scope.model_dump(),
        failed_tests=(),
        regression_tests=tuple(d.reference for d in definitions),
    )
    return RegisteredVerificationBaseline(
        owner.principal_id,
        baseline,
        (baseline_id, baseline_digest),
        tuple(definitions),
    )


def open_engine(db_url: str):
    engine = create_engine(
        db_url, connect_args={"check_same_thread": False, "timeout": 30}
    )

    @event.listens_for(engine, "connect")
    def _pragma(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.close()

    return engine


def fetch_row(SessionFactory, execution_id):
    session = SessionFactory()
    try:
        row = session.query(WorkflowExecutionModel).filter_by(id=execution_id).one()
        session.expunge(row)
        return row
    finally:
        session.close()


def execution_count(SessionFactory) -> int:
    session = SessionFactory()
    try:
        return session.query(WorkflowExecutionModel).count()
    finally:
        session.close()


@pytest.fixture
def acceptance(tmp_path):
    db_file = tmp_path / "m4_m1_m5_acceptance.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    run_migrations(target_url=db_url)
    engine = open_engine(db_url)
    SessionFactory = sessionmaker(bind=engine, autocommit=False, autoflush=False)

    owner = make_test_principal("accept-owner")
    other = make_test_principal("accept-other")

    plan = RequirementAnalysisService().analyze_requirements(
        "Translate the supplied Malayalam product reviews into English summaries and flag toxic reviews.",
        {"output_language": "English"},
        offline=True,
    )
    data = plan.model_dump(mode="json")

    session = SessionFactory()
    try:
        record = RequirementBaselineService(session).register_baseline(
            original_text=data.get("original_text")
            or data.get("project_objective")
            or "",
            project_objective=data.get("project_objective") or "",
            clarification_answers=data.get("clarification_answers") or {},
            requirements=data.get("requirements") or {},
            acceptance_criteria=data.get("acceptance_criteria") or [],
            edge_cases=data.get("edge_cases") or [],
            test_scenarios=data.get("test_scenarios") or [],
            plan_snapshot=data,
            principal=owner,
        )
        baseline_id, baseline_digest = record.baseline_id, record.baseline_digest
        workflow = WorkflowService(session).create_workflow(
            WorkflowCreate(
                name="M4 M1 M5 acceptance WF",
                nodes=copy.deepcopy(NODES),
                edges=copy.deepcopy(EDGES),
                requirements_baseline=RequirementsBaselineReference(
                    baseline_id=baseline_id, baseline_digest=baseline_digest
                ),
            ),
            creator_id=owner.principal_id,
            principal=owner,
        )
        workflow_id, workflow_revision_id = workflow.id, workflow.active_revision_id
    finally:
        session.close()

    definition = make_definition()
    scope = RecoveryScope(
        workflow_id=workflow_id,
        workflow_revision_id=workflow_revision_id,
        execution_run_id="original-run",
    )
    registered = registered_baseline(
        owner, scope, baseline_id, baseline_digest, (definition,)
    )
    lookup = RegisteredTestCaseLookup(HostEvidenceSource(registered, scope))

    yield {
        "db_file": db_file,
        "db_url": db_url,
        "engine": engine,
        "SessionFactory": SessionFactory,
        "owner": owner,
        "other": other,
        "baseline_id": baseline_id,
        "baseline_digest": baseline_digest,
        "workflow_id": workflow_id,
        "workflow_revision_id": workflow_revision_id,
        "definition": definition,
        "scope": scope,
        "registered": registered,
        "lookup": lookup,
    }
    engine.dispose()


def run_registered(
    env, *, lookup=None, principal=None, engine=None, scope=None, inputs=None, **overrides
):
    counting = engine or CountingEngine()
    session = env["SessionFactory"]()
    try:
        service = WorkflowService(session)
        definition = env["definition"]
        request_inputs = copy.deepcopy(
            inputs if inputs is not None else definition.case.sample_input
        )
        result = asyncio.run(
            execute_registered_case(
                lookup=lookup or env["lookup"],
                principal=principal or env["owner"],
                scope=scope or env["scope"],
                baseline_id=overrides.pop("baseline_id", env["baseline_id"]),
                baseline_digest=overrides.pop(
                    "baseline_digest", env["baseline_digest"]
                ),
                case_id=overrides.pop("case_id", case_id_of(definition)),
                definition_digest=overrides.pop(
                    "definition_digest", definition.digest
                ),
                receipts=M1ExecutionReceiptStore(service, inputs=request_inputs),
                revisions=M1AuthorizedRevisionReader(service),
                runner=M4EngineRunner(counting),
            )
        )
        return result, counting
    finally:
        session.close()


def case_id_of(definition):
    return definition.case.test_case_id


# ---------------------------------------------------------------------------
# Positive provider-backed execution + persistence + restart/readback
# ---------------------------------------------------------------------------


def test_provider_backed_registered_execution_persists_and_reads_back_after_restart(
    acceptance,
):
    env = acceptance
    result, counting = run_registered(env)

    assert result.status == "SUCCESS"
    assert result.case_id == CASE_ID
    assert result.definition_revision_id == DEFINITION_REVISION_ID
    assert result.definition_digest == env["definition"].digest
    assert result.receipt.is_trusted is True
    assert result.receipt.case_id == CASE_ID
    assert result.receipt.definition_revision_id == DEFINITION_REVISION_ID
    assert result.receipt.definition_digest == env["definition"].digest
    assert result.receipt.definition_revision_id != result.receipt.definition_digest
    assert result.receipt.output_result["result"] == EXPECTED
    assert counting.dispatch_count == 1

    row = fetch_row(env["SessionFactory"], result.execution_id)
    key = registered_case_idempotency_key(env["scope"], CASE_ID)
    assert row.id == result.execution_id
    assert row.workflow_id == env["workflow_id"]
    assert row.revision_id == env["workflow_revision_id"]
    assert row.idempotency_key == key
    assert row.input_digest == _input_digest(PAYLOAD)
    assert row.case_id == CASE_ID
    assert row.definition_revision_id == DEFINITION_REVISION_ID
    assert row.definition_digest == env["definition"].digest
    assert row.baseline_id == env["baseline_id"]
    assert row.baseline_digest == env["baseline_digest"]
    assert row.claim_id == key
    assert row.is_trusted is True
    assert row.status == "SUCCESS"
    assert row.output_data["result"] == EXPECTED

    session = env["SessionFactory"]()
    try:
        version = session.execute(
            text("SELECT version_num FROM alembic_version")
        ).scalar()
        assert version == "010_registered_case_persistence"
        rev_row = session.execute(
            text(
                "SELECT baseline_id, baseline_digest FROM workflow_revisions WHERE id = :id"
            ),
            {"id": env["workflow_revision_id"]},
        ).one()
        assert tuple(rev_row) == (env["baseline_id"], env["baseline_digest"])
    finally:
        session.close()

    # Restart: dispose the original engine and use a new engine/session factory
    # over the same file-backed database.
    env["engine"].dispose()
    restarted_engine = open_engine(env["db_url"])
    env["engine"] = restarted_engine
    RestartedSession = sessionmaker(
        bind=restarted_engine, autocommit=False, autoflush=False
    )
    session = RestartedSession()
    try:
        service = WorkflowService(session)
        receipts = M1ExecutionReceiptStore(service, inputs=copy.deepcopy(PAYLOAD))

        provenance = receipts.get_registered_case_provenance(
            env["owner"], result.execution_id
        )
        assert provenance is not None
        assert provenance.claim_id == key
        assert provenance.execution_id == result.execution_id
        assert provenance.owner_id == env["owner"].principal_id
        assert provenance.workflow_id == env["workflow_id"]
        assert provenance.workflow_revision_id == env["workflow_revision_id"]
        assert provenance.baseline_id == env["baseline_id"]
        assert provenance.baseline_digest == env["baseline_digest"]
        assert provenance.case_id == CASE_ID
        assert provenance.definition_revision_id == DEFINITION_REVISION_ID
        assert provenance.definition_digest == env["definition"].digest
        assert provenance.input_digest == _input_digest(PAYLOAD)
        assert provenance.idempotency_key == key

        receipt = Member4AuthorizedExecutionAdapter.read_registered_case_receipt(
            receipts,
            principal=env["owner"],
            execution_id=result.execution_id,
            case_id=CASE_ID,
            definition_revision_id=DEFINITION_REVISION_ID,
            definition_digest=env["definition"].digest,
        )
        assert receipt.execution_id == result.execution_id
        assert receipt.status == "SUCCESS"
        assert receipt.is_trusted is True
        assert receipt.output_result["result"] == EXPECTED
        assert receipt.case_id == CASE_ID
        assert receipt.definition_revision_id == DEFINITION_REVISION_ID
        assert receipt.definition_digest == env["definition"].digest

        reader = RegisteredCaseReceiptReader(
            receipts,
            case_id=CASE_ID,
            definition_revision_id=DEFINITION_REVISION_ID,
            definition_digest=env["definition"].digest,
        )
        evidence = reader.read_verified_receipt(
            env["owner"],
            result.execution_id,
            definition_revision_id=DEFINITION_REVISION_ID,
        )
        assert evidence.is_intact() is True
        assert evidence.binding == RegisteredCaseBinding(
            CASE_ID, DEFINITION_REVISION_ID, env["definition"].digest
        )
        assert evidence.definition_revision_id == DEFINITION_REVISION_ID
        assert evidence.provenance.claim_id == key
        assert evidence.provenance.definition_revision_id == DEFINITION_REVISION_ID
        assert evidence.provenance.case_id == CASE_ID

        # Another principal is denied both receipt and protected provenance.
        with pytest.raises(PermissionError):
            receipts.get_registered_case_provenance(env["other"], result.execution_id)
        with pytest.raises(PermissionError):
            Member4AuthorizedExecutionAdapter.read_registered_case_receipt(
                receipts,
                principal=env["other"],
                execution_id=result.execution_id,
                case_id=CASE_ID,
                definition_revision_id=DEFINITION_REVISION_ID,
                definition_digest=env["definition"].digest,
            )

        # M5 assertion verification and orchestration over the real receipt.
        run_scope = env["scope"].model_copy(
            update={"execution_run_id": result.execution_id}
        )
        assertions = TerminalReceiptAssertions(
            receipts, evidence_source="member4_engine"
        )
        assertion_evidence = assertions.evaluate_registered(
            env["owner"], run_scope, env["definition"]
        )
        assert assertion_evidence is not None
        assert assertion_evidence.passed is True
        assert assertion_evidence.execution_status == "SUCCESS"
        assert assertion_evidence.definition_digest == env["definition"].digest
        assert assertion_evidence.scope.execution_run_id == result.execution_id

        post_registered = registered_baseline(
            env["owner"],
            run_scope,
            env["baseline_id"],
            env["baseline_digest"],
            (env["definition"],),
        )
        orchestrator = ReliabilityOrchestrator(
            HostEvidenceSource(post_registered, run_scope),
            assertions=assertions,
        )
        outcomes = orchestrator.evaluate_case(
            env["owner"],
            run_scope,
            baseline_id=env["baseline_id"],
            baseline_digest=env["baseline_digest"],
            case_id=CASE_ID,
            definition_digest=env["definition"].digest,
            execution_id=result.execution_id,
        )
        assert outcomes is not None and len(outcomes) == 1
        assert all(passed for _, passed in outcomes)
    finally:
        session.close()

    assert counting.dispatch_count == 1


# ---------------------------------------------------------------------------
# Replay and conflict: no redispatch, no extra rows
# ---------------------------------------------------------------------------


def test_provider_backed_replay_reuses_row_without_dispatch(acceptance):
    env = acceptance
    first, first_engine = run_registered(env)
    second_engine = CountingEngine()
    second, _ = run_registered(env, engine=second_engine)

    assert second.execution_id == first.execution_id
    assert second.status == "SUCCESS"
    assert first_engine.dispatch_count == 1
    assert second_engine.dispatch_count == 0
    assert execution_count(env["SessionFactory"]) == 1


@pytest.mark.parametrize(
    "variant",
    ["definition-revision", "definition-digest"],
)
def test_provider_backed_conflict_rejected_with_zero_dispatch(acceptance, variant):
    env = acceptance
    first, first_engine = run_registered(env)
    assert first_engine.dispatch_count == 1
    rows_before = execution_count(env["SessionFactory"])

    if variant == "definition-revision":
        modified = make_definition(definition_revision_id="definition-case-1-v2")
    else:
        modified = make_definition(sample_input={"in1": "changed-input"})
    assert modified.digest != env["definition"].digest or (
        modified.reference.definition_revision_id
        != env["definition"].reference.definition_revision_id
    )
    modified_registered = registered_baseline(
        env["owner"],
        env["scope"],
        env["baseline_id"],
        env["baseline_digest"],
        (modified,),
    )
    modified_lookup = RegisteredTestCaseLookup(
        HostEvidenceSource(modified_registered, env["scope"])
    )
    conflict_engine = CountingEngine()
    with pytest.raises(IdempotencyConflict):
        run_registered(
            env,
            lookup=modified_lookup,
            engine=conflict_engine,
            definition_digest=modified.digest,
            inputs=copy.deepcopy(modified.case.sample_input),
        )

    assert conflict_engine.dispatch_count == 0
    assert execution_count(env["SessionFactory"]) == rows_before == 1
    row = fetch_row(env["SessionFactory"], first.execution_id)
    assert row.definition_revision_id == DEFINITION_REVISION_ID
    assert row.definition_digest == env["definition"].digest


# ---------------------------------------------------------------------------
# Rejected registered-case claims: zero dispatch, zero rows, fail closed
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_revision", [None, "", " padded ", "x" * 129])
def test_store_rejects_missing_or_malformed_definition_revision_without_claim(
    acceptance, bad_revision
):
    env = acceptance
    session = env["SessionFactory"]()
    try:
        store = M1ExecutionReceiptStore(
            WorkflowService(session), inputs=copy.deepcopy(PAYLOAD)
        )
        with pytest.raises(ReceiptIntegrityError):
            store.claim_registered_case(
                owner_id=env["owner"].principal_id,
                workflow_id=env["workflow_id"],
                workflow_revision_id=env["workflow_revision_id"],
                idempotency_key="m4case:manual-missing-revision",
                input_digest=_input_digest(PAYLOAD),
                case_id=CASE_ID,
                definition_revision_id=bad_revision,
                definition_digest=env["definition"].digest,
            )
    finally:
        session.close()
    assert execution_count(env["SessionFactory"]) == 0


def test_m1_claim_requires_definition_revision_and_rejects_with_zero_rows(acceptance):
    env = acceptance
    session = env["SessionFactory"]()
    try:
        service = WorkflowService(session)
        with pytest.raises(HTTPException) as exc:
            service.claim_execution(
                workflow_id=env["workflow_id"],
                claim_in=ExecutionClaimRequest(
                    idempotency_key="m1-direct-missing-revision",
                    revision_id=env["workflow_revision_id"],
                    input_payload=copy.deepcopy(PAYLOAD),
                    initial_status="running",
                ),
                case_id=CASE_ID,
                definition_digest=env["definition"].digest,
            )
        assert exc.value.status_code == 422
    finally:
        session.close()
    assert execution_count(env["SessionFactory"]) == 0


def test_unauthorized_principal_rejected_before_claim(acceptance):
    env = acceptance
    counting = CountingEngine()
    with pytest.raises(PermissionError):
        run_registered(env, principal=env["other"], engine=counting)
    assert counting.dispatch_count == 0
    assert execution_count(env["SessionFactory"]) == 0


def test_missing_revision_and_wrong_baseline_rejected_before_claim(acceptance):
    env = acceptance
    missing_scope = env["scope"].model_copy(
        update={"workflow_revision_id": "missing-revision"}
    )
    counting = CountingEngine()
    with pytest.raises(PermissionError):
        run_registered(env, scope=missing_scope, engine=counting)
    assert counting.dispatch_count == 0
    assert execution_count(env["SessionFactory"]) == 0

    counting = CountingEngine()
    with pytest.raises(PermissionError):
        run_registered(
            env,
            engine=counting,
            baseline_id="bl-" + "0" * 16,
        )
    assert counting.dispatch_count == 0
    assert execution_count(env["SessionFactory"]) == 0


def test_store_does_not_fabricate_baseline_for_unbound_revision(acceptance):
    env = acceptance
    session = env["SessionFactory"]()
    try:
        service = WorkflowService(session)
        unbound = service.create_workflow(
            WorkflowCreate(
                name="Unbound ordinary workflow",
                nodes=copy.deepcopy(NODES),
                edges=copy.deepcopy(EDGES),
            ),
            creator_id=env["owner"].principal_id,
            principal=env["owner"],
        )
        unbound_workflow_id = unbound.id
        unbound_revision_id = unbound.active_revision_id
    finally:
        session.close()

    session = env["SessionFactory"]()
    try:
        store = M1ExecutionReceiptStore(
            WorkflowService(session), inputs=copy.deepcopy(PAYLOAD)
        )
        with pytest.raises(WorkflowRevisionUnavailable):
            store.claim_registered_case(
                owner_id=env["owner"].principal_id,
                workflow_id=unbound_workflow_id,
                workflow_revision_id=unbound_revision_id,
                idempotency_key="m4case:unbound-revision",
                input_digest=_input_digest(PAYLOAD),
                case_id=CASE_ID,
                definition_revision_id=DEFINITION_REVISION_ID,
                definition_digest=env["definition"].digest,
            )
    finally:
        session.close()
    assert execution_count(env["SessionFactory"]) == 0


def test_contract_like_context_without_revision_rejected_by_real_m4_boundary(
    acceptance,
):
    env = acceptance

    class MissingRevisionLookup:
        def resolve_registered_case(
            self, principal, scope, *, baseline_id, baseline_digest, case_id, definition_digest
        ):
            from types import SimpleNamespace

            return SimpleNamespace(
                case_id=case_id,
                workflow_id=scope.workflow_id,
                workflow_revision_id=scope.workflow_revision_id,
                baseline_id=baseline_id,
                baseline_digest=baseline_digest,
                definition_digest=definition_digest,
                input_digest=_input_digest(PAYLOAD),
                input_payload=copy.deepcopy(PAYLOAD),
                typed_assertions=tuple(env["definition"].case.typed_assertions),
            )

    counting = CountingEngine()
    with pytest.raises(ReceiptIntegrityError, match="incomplete|revision"):
        run_registered(
            env, lookup=MissingRevisionLookup(), engine=counting
        )
    assert counting.dispatch_count == 0
    assert execution_count(env["SessionFactory"]) == 0


# ---------------------------------------------------------------------------
# Ordinary unbound execution compatibility
# ---------------------------------------------------------------------------


def test_ordinary_unbound_execution_remains_compatible_and_has_no_provenance(
    acceptance,
):
    env = acceptance
    counting = CountingEngine()
    session = env["SessionFactory"]()
    try:
        adapter = build_authorized_execution_adapter(
            session, inputs=copy.deepcopy(PAYLOAD), engine=counting
        )
        result = asyncio.run(
            adapter.execute(
                principal=env["owner"],
                workflow_id=env["workflow_id"],
                workflow_revision_id=env["workflow_revision_id"],
                idempotency_key="ordinary-key",
                inputs=copy.deepcopy(PAYLOAD),
            )
        )
    finally:
        session.close()

    assert result.status == "SUCCESS"
    assert counting.dispatch_count == 1
    row = fetch_row(env["SessionFactory"], result.execution_id)
    assert row.case_id is None
    assert row.definition_digest is None
    assert row.definition_revision_id is None
    assert row.baseline_id is None
    assert row.baseline_digest is None
    assert row.claim_id is None
    assert row.is_trusted is True

    session = env["SessionFactory"]()
    try:
        service = WorkflowService(session)
        receipts = M1ExecutionReceiptStore(
            service, inputs=copy.deepcopy(PAYLOAD)
        )
        assert (
            receipts.get_registered_case_provenance(
                env["owner"], result.execution_id
            )
            is None
        )

        receipt = Member4AuthorizedExecutionAdapter.read_terminal_receipt(
            receipts, principal=env["owner"], execution_id=result.execution_id
        )
        assert receipt.case_id is None
        assert receipt.definition_revision_id is None
        assert receipt.definition_digest is None

        run_scope = env["scope"].model_copy(
            update={"execution_run_id": result.execution_id}
        )
        assertions = TerminalReceiptAssertions(
            receipts, evidence_source="member4_engine"
        )
        # Historical ordinary receipt remains readable/evaluable by the
        # ordinary M5 path, but the registered gate refuses unbound evidence.
        ordinary_evidence = assertions.evaluate(
            env["owner"], run_scope, env["definition"]
        )
        assert ordinary_evidence is not None
        assert ordinary_evidence.passed is True
        assert (
            assertions.evaluate_registered(
                env["owner"], run_scope, env["definition"]
            )
            is None
        )
        reader = RegisteredCaseReceiptReader(
            receipts,
            case_id=CASE_ID,
            definition_revision_id=DEFINITION_REVISION_ID,
            definition_digest=env["definition"].digest,
        )
        with pytest.raises(CaseBindingError):
            reader.read_verified_receipt(env["owner"], result.execution_id)
    finally:
        session.close()


# ---------------------------------------------------------------------------
# Real M5 authoritative definition revision contract
# ---------------------------------------------------------------------------


def test_real_m5_context_requires_authoritative_definition_revision(acceptance):
    env = acceptance
    fields = RegisteredTestCaseContext.__dataclass_fields__
    revision_field = fields["definition_revision_id"]
    assert revision_field.type in (str, "str")
    assert revision_field.default is not None and (
        revision_field.default.__class__.__name__ == "_MISSING_TYPE"
    )

    context = env["lookup"].resolve_registered_case(
        env["owner"],
        env["scope"],
        baseline_id=env["baseline_id"],
        baseline_digest=env["baseline_digest"],
        case_id=CASE_ID,
        definition_digest=env["definition"].digest,
    )
    assert isinstance(context, RegisteredTestCaseContext)
    assert context.definition_revision_id == env["definition"].reference.definition_revision_id
    assert (
        context.definition_revision_id
        != context.definition_digest
    )

    other_revision_definition = make_definition(
        definition_revision_id="definition-case-1-authoritative-2"
    )
    other_registered = registered_baseline(
        env["owner"],
        env["scope"],
        env["baseline_id"],
        env["baseline_digest"],
        (other_revision_definition,),
    )
    other_context = RegisteredTestCaseLookup(
        HostEvidenceSource(other_registered, env["scope"])
    ).resolve_registered_case(
        env["owner"],
        env["scope"],
        baseline_id=env["baseline_id"],
        baseline_digest=env["baseline_digest"],
        case_id=CASE_ID,
        definition_digest=other_revision_definition.digest,
    )
    assert other_context is not None
    assert (
        other_context.definition_revision_id
        == "definition-case-1-authoritative-2"
    )

    malformed_definition = ImmutableTestDefinition(
        BaselineTest.model_construct(test_id=CASE_ID),
        env["definition"].digest,
        env["definition"].case,
    )
    malformed_registered = registered_baseline(
        env["owner"],
        env["scope"],
        env["baseline_id"],
        env["baseline_digest"],
        (malformed_definition,),
    )
    malformed_lookup = RegisteredTestCaseLookup(
        HostEvidenceSource(malformed_registered, env["scope"])
    )
    assert (
        malformed_lookup.resolve_registered_case(
            env["owner"],
            env["scope"],
            baseline_id=env["baseline_id"],
            baseline_digest=env["baseline_digest"],
            case_id=CASE_ID,
            definition_digest=env["definition"].digest,
        )
        is None
    )
    signature = inspect.signature(
        RegisteredTestCaseContext
    )
    assert "definition_revision_id" in signature.parameters
    assert signature.parameters["definition_revision_id"].default is inspect.Parameter.empty


# ---------------------------------------------------------------------------
# Exact M1/M4 public signature compatibility
# ---------------------------------------------------------------------------


def test_exact_m1_and_m4_public_signature_order():
    from app.services.member4_execution_adapter import RegisteredCaseClaimProvider

    claim = inspect.signature(WorkflowService.claim_execution)
    assert list(claim.parameters) == [
        "self",
        "workflow_id",
        "claim_in",
        "case_id",
        "definition_digest",
        "claim_id",
        "baseline_id",
        "baseline_digest",
        "definition_revision_id",
    ]
    for name in ("self", "workflow_id", "claim_in"):
        assert claim.parameters[name].kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
    for name in (
        "case_id",
        "definition_digest",
        "claim_id",
        "baseline_id",
        "baseline_digest",
        "definition_revision_id",
    ):
        assert claim.parameters[name].kind is inspect.Parameter.KEYWORD_ONLY
        assert claim.parameters[name].default is None

    provenance = inspect.signature(WorkflowService.get_registered_case_provenance)
    assert list(provenance.parameters) == ["self", "execution_id", "principal"]
    receipt = inspect.signature(WorkflowService.get_authorized_execution_receipt)
    assert list(receipt.parameters) == ["self", "execution_id", "principal"]
    update = inspect.signature(WorkflowService.update_execution)
    assert list(update.parameters) == [
        "self",
        "execution_id",
        "execution_in",
        "principal",
        "trusted_runner",
    ]
    for name in ("principal", "trusted_runner"):
        assert update.parameters[name].kind is inspect.Parameter.KEYWORD_ONLY
        assert update.parameters[name].default is None
    revision = inspect.signature(WorkflowService.get_revision)
    assert list(revision.parameters) == ["self", "workflow_id", "revision_id"]

    for target in (M1ExecutionReceiptStore, RegisteredCaseClaimProvider):
        signature = inspect.signature(target.claim_registered_case)
        assert list(signature.parameters) == [
            "self",
            "owner_id",
            "workflow_id",
            "workflow_revision_id",
            "idempotency_key",
            "input_digest",
            "case_id",
            "definition_revision_id",
            "definition_digest",
        ]
        for name in list(signature.parameters)[1:]:
            assert signature.parameters[name].kind is inspect.Parameter.KEYWORD_ONLY
            assert signature.parameters[name].default is inspect.Parameter.empty
        assert "baseline_id" not in signature.parameters
        assert "baseline_digest" not in signature.parameters

    assert list(
        inspect.signature(
            M1ExecutionReceiptStore.get_registered_case_provenance
        ).parameters
    ) == ["self", "principal", "execution_id"]
    assert list(
        inspect.signature(M1ExecutionReceiptStore.get_authorized_receipt).parameters
    ) == ["self", "principal", "execution_id"]
    assert list(
        inspect.signature(M1ExecutionReceiptStore.persist_terminal).parameters
    ) == ["self", "claim", "report"]


class _RecordingWorkflowService(WorkflowService):
    """Real M1 service recording exact public call shapes."""

    def __init__(self, db):
        super().__init__(db)
        self.calls = []

    def claim_execution(self, *args, **kwargs):
        self.calls.append(("claim_execution", args, dict(kwargs)))
        return super().claim_execution(*args, **kwargs)

    def get_registered_case_provenance(self, *args, **kwargs):
        self.calls.append(("get_registered_case_provenance", args, dict(kwargs)))
        return super().get_registered_case_provenance(*args, **kwargs)

    def get_authorized_execution_receipt(self, *args, **kwargs):
        self.calls.append(("get_authorized_execution_receipt", args, dict(kwargs)))
        return super().get_authorized_execution_receipt(*args, **kwargs)

    def update_execution(self, *args, **kwargs):
        self.calls.append(("update_execution", args, dict(kwargs)))
        return super().update_execution(*args, **kwargs)

    def get_revision(self, *args, **kwargs):
        self.calls.append(("get_revision", args, dict(kwargs)))
        return super().get_revision(*args, **kwargs)


def test_registered_claim_calls_exact_m1_signatures_and_argument_order(acceptance):
    env = acceptance
    session = env["SessionFactory"]()
    try:
        service = _RecordingWorkflowService(session)
        counting = CountingEngine()
        result = asyncio.run(
            execute_registered_case(
                lookup=env["lookup"],
                principal=env["owner"],
                scope=env["scope"],
                baseline_id=env["baseline_id"],
                baseline_digest=env["baseline_digest"],
                case_id=CASE_ID,
                definition_digest=env["definition"].digest,
                receipts=M1ExecutionReceiptStore(
                    service, inputs=copy.deepcopy(PAYLOAD)
                ),
                revisions=M1AuthorizedRevisionReader(service),
                runner=M4EngineRunner(counting),
            )
        )
    finally:
        session.close()

    assert result.status == "SUCCESS"
    assert counting.dispatch_count == 1

    claim_calls = [call for call in service.calls if call[0] == "claim_execution"]
    assert len(claim_calls) == 1
    _, claim_args, claim_kwargs = claim_calls[0]
    assert len(claim_args) == 2
    assert claim_args[0] == env["workflow_id"]
    assert isinstance(claim_args[1], ExecutionClaimRequest)
    assert list(claim_kwargs) == [
        "case_id",
        "definition_digest",
        "claim_id",
        "baseline_id",
        "baseline_digest",
        "definition_revision_id",
    ]
    assert claim_kwargs["case_id"] == CASE_ID
    assert claim_kwargs["definition_digest"] == env["definition"].digest
    assert claim_kwargs["claim_id"] == registered_case_idempotency_key(
        env["scope"], CASE_ID
    )
    assert claim_kwargs["baseline_id"] == env["baseline_id"]
    assert claim_kwargs["baseline_digest"] == env["baseline_digest"]
    assert claim_kwargs["definition_revision_id"] == DEFINITION_REVISION_ID
    inspect.signature(WorkflowService.claim_execution).bind(
        None, *claim_args, **claim_kwargs
    )

    provenance_calls = [
        call for call in service.calls if call[0] == "get_registered_case_provenance"
    ]
    assert provenance_calls
    for _, args, kwargs in provenance_calls:
        assert args == (result.execution_id, env["owner"])
        assert kwargs == {}
    inspect.signature(WorkflowService.get_registered_case_provenance).bind(
        None, *provenance_calls[0][1], **provenance_calls[0][2]
    )

    receipt_calls = [
        call for call in service.calls if call[0] == "get_authorized_execution_receipt"
    ]
    assert receipt_calls
    for _, args, kwargs in receipt_calls:
        assert args == (result.execution_id, env["owner"])
        assert kwargs == {}
    inspect.signature(WorkflowService.get_authorized_execution_receipt).bind(
        None, *receipt_calls[0][1], **receipt_calls[0][2]
    )

    update_calls = [call for call in service.calls if call[0] == "update_execution"]
    assert len(update_calls) == 1
    _, update_args, update_kwargs = update_calls[0]
    assert len(update_args) == 2
    assert update_args[0] == result.execution_id
    assert isinstance(update_args[1], WorkflowExecutionUpdate)
    assert update_kwargs == {"trusted_runner": True}
    inspect.signature(WorkflowService.update_execution).bind(
        None, *update_args, **update_kwargs
    )

    revision_calls = [call for call in service.calls if call[0] == "get_revision"]
    assert revision_calls
    for _, args, kwargs in revision_calls:
        assert len(args) == 2
        assert kwargs == {}


def test_ordinary_execution_uses_exact_m1_signatures_and_remains_compatible(
    acceptance,
):
    env = acceptance
    session = env["SessionFactory"]()
    try:
        service = _RecordingWorkflowService(session)
        counting = CountingEngine()
        adapter = Member4AuthorizedExecutionAdapter(
            revisions=M1AuthorizedRevisionReader(service),
            receipts=M1ExecutionReceiptStore(service, inputs=copy.deepcopy(PAYLOAD)),
            runner=M4EngineRunner(counting),
        )
        result = asyncio.run(
            adapter.execute(
                principal=env["owner"],
                workflow_id=env["workflow_id"],
                workflow_revision_id=env["workflow_revision_id"],
                idempotency_key="ordinary-exact-signature-1",
                inputs=copy.deepcopy(PAYLOAD),
            )
        )
    finally:
        session.close()

    assert result.status == "SUCCESS"
    assert counting.dispatch_count == 1
    claim_calls = [call for call in service.calls if call[0] == "claim_execution"]
    assert len(claim_calls) == 1
    _, args, kwargs = claim_calls[0]
    assert len(args) == 2
    assert args[0] == env["workflow_id"]
    assert isinstance(args[1], ExecutionClaimRequest)
    assert kwargs == {}
    inspect.signature(WorkflowService.claim_execution).bind(None, *args, **kwargs)
    assert [
        call for call in service.calls if call[0] == "get_registered_case_provenance"
    ] == []
    receipt_calls = [
        call for call in service.calls if call[0] == "get_authorized_execution_receipt"
    ]
    assert receipt_calls
    for _, receipt_args, receipt_kwargs in receipt_calls:
        assert receipt_args == (result.execution_id, env["owner"])
        assert receipt_kwargs == {}
    row = fetch_row(env["SessionFactory"], result.execution_id)
    assert row.case_id is None
    assert row.definition_revision_id is None
    assert row.definition_digest is None
    assert row.baseline_id is None
    assert row.baseline_digest is None


def test_store_claim_registered_case_missing_revision_argument_creates_no_row(
    acceptance,
):
    env = acceptance
    session = env["SessionFactory"]()
    try:
        store = M1ExecutionReceiptStore(
            WorkflowService(session), inputs=copy.deepcopy(PAYLOAD)
        )
        with pytest.raises(TypeError):
            store.claim_registered_case(
                owner_id=env["owner"].principal_id,
                workflow_id=env["workflow_id"],
                workflow_revision_id=env["workflow_revision_id"],
                idempotency_key="m4case:missing-revision-argument",
                input_digest=_input_digest(PAYLOAD),
                case_id=CASE_ID,
                definition_digest=env["definition"].digest,
            )
    finally:
        session.close()
    assert execution_count(env["SessionFactory"]) == 0


@pytest.mark.parametrize(
    "overrides",
    [
        {"baseline_id": "bl-" + "0" * 16},
        {"baseline_digest": "b" * 64},
        {"definition_digest": "e" * 64},
    ],
)
def test_contradictory_baseline_or_definition_rejected_before_claim(
    acceptance, overrides
):
    env = acceptance
    counting = CountingEngine()
    with pytest.raises(PermissionError):
        run_registered(env, engine=counting, **overrides)
    assert counting.dispatch_count == 0
    assert execution_count(env["SessionFactory"]) == 0


def test_contradictory_definition_revision_rejected_without_redispatch(acceptance):
    env = acceptance
    first, first_engine = run_registered(env)
    assert first_engine.dispatch_count == 1
    modified = make_definition(
        definition_revision_id=DEFINITION_REVISION_ID + "-contradictory"
    )
    assert modified.digest == env["definition"].digest
    modified_registered = registered_baseline(
        env["owner"],
        env["scope"],
        env["baseline_id"],
        env["baseline_digest"],
        (modified,),
    )
    modified_lookup = RegisteredTestCaseLookup(
        HostEvidenceSource(modified_registered, env["scope"])
    )
    counting = CountingEngine()
    with pytest.raises(IdempotencyConflict):
        run_registered(env, lookup=modified_lookup, engine=counting)
    assert counting.dispatch_count == 0
    assert execution_count(env["SessionFactory"]) == 1
    row = fetch_row(env["SessionFactory"], first.execution_id)
    assert row.definition_revision_id == DEFINITION_REVISION_ID

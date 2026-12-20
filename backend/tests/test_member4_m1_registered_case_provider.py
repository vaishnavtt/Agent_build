"""Focused M4 adapter tests against the actual M1 WorkflowService and database.

These tests use the real M1 persistence provider:

* SQLite database created by the real Alembic migration chain (head 010).
* Authoritative baseline registered through ``RequirementBaselineService``.
* Workflow/revision created through ``WorkflowService`` with an authoritative
  ``RequirementsBaselineReference``.
* Registered-case claims, row readback, protected provenance and authorized
  receipts read through ``M1ExecutionReceiptStore`` over ``WorkflowService``.

Only the host runner is a counting test double. No M1 claim, persistence,
provenance or authorization behavior is faked.
"""

from __future__ import annotations

import asyncio
import copy

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401
from app.database.migration_runner import run_migrations
from app.models.workflow import WorkflowExecutionModel
from app.schemas.canonical_workflow import RequirementsBaselineReference
from app.schemas.workflow import (
    ExecutionClaimOutcome,
    ExecutionClaimRequest,
    WorkflowCreate,
)
from app.services.member4_execution_adapter import (
    IdempotencyConflict,
    Member4AuthorizedExecutionAdapter,
    ReceiptIntegrityError,
    RegisteredCaseBinding,
    RegisteredCaseReceiptReader,
    RegisteredClaimProvenance,
    WorkflowRevisionUnavailable,
    _input_digest,
)
from app.services.member4_execution_bindings import (
    M1AuthorizedRevisionReader,
    M1ExecutionReceiptStore,
)
from app.services.requirement_analysis_service import RequirementAnalysisService
from app.services.requirement_baseline_service import RequirementBaselineService
from app.services.workflow_service import WorkflowService
from tests.conftest import make_test_principal

PAYLOAD = {"in1": "héllo-₹"}
CASE_ID = "case-1"
DEFINITION_REVISION_ID = "definition-case-1"
DEFINITION_DIGEST = "d" * 64
NODES = [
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
EDGES = [{"id": "e1", "source": "in1", "target": "out1"}]


class CountingRunner:
    def __init__(self):
        self.dispatch_count = 0

    async def execute(self, workflow, inputs, execution_id, workflow_revision_id):
        self.dispatch_count += 1
        return type(
            "Report",
            (),
            {
                "execution_id": execution_id,
                "workflow_id": workflow.get("id"),
                "workflow_revision_id": workflow_revision_id,
                "status": "SUCCESS",
                "result": {"result": inputs["in1"]},
                "error_message": None,
                "error_code": None,
                "failed_node_id": None,
                "node_logs": [{"node_id": "in1", "status": "SUCCESS"}],
                "metrics": {"total_duration_ms": 5.0},
            },
        )()


def _open_engine(db_url: str):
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


def _execution_count(SessionFactory) -> int:
    session = SessionFactory()
    try:
        return session.query(WorkflowExecutionModel).count()
    finally:
        session.close()


def _binding(
    *,
    case_id: str = CASE_ID,
    definition_revision_id: str = DEFINITION_REVISION_ID,
    definition_digest: str = DEFINITION_DIGEST,
) -> RegisteredCaseBinding:
    return RegisteredCaseBinding(
        case_id=case_id,
        definition_revision_id=definition_revision_id,
        definition_digest=definition_digest,
    )


@pytest.fixture(scope="module")
def provider_env(tmp_path_factory):
    db_file = tmp_path_factory.mktemp("m4_phase3") / "provider.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    run_migrations(target_url=db_url)
    engine = _open_engine(db_url)
    SessionFactory = sessionmaker(bind=engine, autocommit=False, autoflush=False)

    owner = make_test_principal("phase3-owner")
    other = make_test_principal("phase3-other")

    plan = RequirementAnalysisService().analyze_requirements(
        "Translate supplied product reviews into English summaries.",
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
        baseline_id = record.baseline_id
        baseline_digest = record.baseline_digest
        workflow = WorkflowService(session).create_workflow(
            WorkflowCreate(
                name="M4 Phase 3 provider workflow",
                nodes=copy.deepcopy(NODES),
                edges=copy.deepcopy(EDGES),
                requirements_baseline=RequirementsBaselineReference(
                    baseline_id=baseline_id,
                    baseline_digest=baseline_digest,
                ),
            ),
            creator_id=owner.principal_id,
            principal=owner,
        )
        env = {
            "db_url": db_url,
            "SessionFactory": SessionFactory,
            "owner": owner,
            "other": other,
            "baseline_id": baseline_id,
            "baseline_digest": baseline_digest,
            "workflow_id": workflow.id,
            "workflow_revision_id": workflow.active_revision_id,
        }
    finally:
        session.close()

    yield env
    engine.dispose()


def _execute(
    env,
    *,
    key: str,
    binding: RegisteredCaseBinding | None = None,
    principal=None,
    workflow_revision_id: str | None = None,
    service_cls=WorkflowService,
    runner=None,
    session_factory=None,
):
    factory = session_factory or env["SessionFactory"]
    runner = runner or CountingRunner()
    session = factory()
    try:
        service = service_cls(session)
        adapter = Member4AuthorizedExecutionAdapter(
            revisions=M1AuthorizedRevisionReader(service),
            receipts=M1ExecutionReceiptStore(service, inputs=PAYLOAD),
            runner=runner,
        )
        result = asyncio.run(
            adapter.execute(
                principal=principal or env["owner"],
                workflow_id=env["workflow_id"],
                workflow_revision_id=workflow_revision_id
                or env["workflow_revision_id"],
                idempotency_key=key,
                inputs=copy.deepcopy(PAYLOAD),
                registered_case=binding,
            )
        )
        return result, runner, service
    finally:
        session.close()


def test_actual_m1_execution_persists_associations_and_reads_protected_provenance(
    provider_env,
):
    env = provider_env
    key = "phase3-success-1"
    result, runner, _ = _execute(env, key=key, binding=_binding())

    assert runner.dispatch_count == 1
    assert result.status == "SUCCESS"
    assert result.case_id == CASE_ID
    assert result.definition_revision_id == DEFINITION_REVISION_ID
    assert result.definition_digest == DEFINITION_DIGEST

    session = env["SessionFactory"]()
    try:
        service = WorkflowService(session)
        row = service.get_execution(execution_id=result.execution_id)
        assert row is not None
        assert row.workflow_id == env["workflow_id"]
        assert row.revision_id == env["workflow_revision_id"]
        assert row.idempotency_key == key
        assert row.input_digest == _input_digest(PAYLOAD)
        assert row.case_id == CASE_ID
        assert row.definition_revision_id == DEFINITION_REVISION_ID
        assert row.definition_digest == DEFINITION_DIGEST
        assert row.claim_id == key
        assert row.baseline_id == env["baseline_id"]
        assert row.baseline_digest == env["baseline_digest"]
        assert row.is_trusted is True
        assert row.status == "SUCCESS"

        provenance = service.get_registered_case_provenance(
            execution_id=result.execution_id,
            principal=env["owner"],
        )
        assert isinstance(provenance, RegisteredClaimProvenance)
        assert provenance.claim_id == key
        assert provenance.execution_id == result.execution_id
        assert provenance.owner_id == env["owner"].principal_id
        assert provenance.workflow_id == env["workflow_id"]
        assert provenance.workflow_revision_id == env["workflow_revision_id"]
        assert provenance.baseline_id == env["baseline_id"]
        assert provenance.baseline_digest == env["baseline_digest"]
        assert provenance.case_id == CASE_ID
        assert provenance.definition_revision_id == DEFINITION_REVISION_ID
        assert provenance.definition_digest == DEFINITION_DIGEST
        assert provenance.input_digest == _input_digest(PAYLOAD)
        assert provenance.idempotency_key == key

        store = M1ExecutionReceiptStore(service, inputs=PAYLOAD)
        receipt = store.get_authorized_receipt(
            principal=env["owner"],
            execution_id=result.execution_id,
        )
        assert receipt is not None
        assert receipt.execution_id == result.execution_id
        assert receipt.case_id == CASE_ID
        assert receipt.definition_revision_id == DEFINITION_REVISION_ID
        assert receipt.definition_digest == DEFINITION_DIGEST

        evidence = RegisteredCaseReceiptReader(
            store,
            case_id=CASE_ID,
            definition_revision_id=DEFINITION_REVISION_ID,
            definition_digest=DEFINITION_DIGEST,
        ).read_verified_receipt(
            principal=env["owner"],
            execution_id=result.execution_id,
        )
        assert evidence.execution_id == result.execution_id
        assert evidence.case_id == CASE_ID
        assert evidence.definition_revision_id == DEFINITION_REVISION_ID
        assert evidence.definition_digest == DEFINITION_DIGEST
    finally:
        session.close()


def test_actual_m1_exact_replay_reuses_execution_without_dispatch(provider_env):
    env = provider_env
    key = "phase3-replay-1"
    first, first_runner, _ = _execute(env, key=key, binding=_binding())
    assert first_runner.dispatch_count == 1
    count_after_first = _execution_count(env["SessionFactory"])

    replay_runner = CountingRunner()
    replay, _, _ = _execute(
        env,
        key=key,
        binding=_binding(),
        runner=replay_runner,
        session_factory=_fresh_session_factory(env),
    )

    assert replay_runner.dispatch_count == 0
    assert replay.execution_id == first.execution_id
    assert replay.status == "SUCCESS"
    assert _execution_count(env["SessionFactory"]) == count_after_first
    session = env["SessionFactory"]()
    try:
        row = WorkflowService(session).get_execution(execution_id=first.execution_id)
        assert row is not None
        assert row.definition_revision_id == DEFINITION_REVISION_ID
        assert row.claim_id == key
    finally:
        session.close()


def test_actual_m1_conflicting_replay_rejected_with_zero_dispatch(provider_env):
    env = provider_env
    key = "phase3-conflict-1"
    first, first_runner, _ = _execute(env, key=key, binding=_binding())
    assert first_runner.dispatch_count == 1
    before = _execution_count(env["SessionFactory"])

    conflict_runner = CountingRunner()
    with pytest.raises(IdempotencyConflict):
        _execute(
            env,
            key=key,
            binding=_binding(definition_revision_id="definition-case-other"),
            runner=conflict_runner,
        )

    assert conflict_runner.dispatch_count == 0
    assert _execution_count(env["SessionFactory"]) == before
    session = env["SessionFactory"]()
    try:
        row = WorkflowService(session).get_execution(execution_id=first.execution_id)
        assert row is not None
        assert row.definition_revision_id == DEFINITION_REVISION_ID
    finally:
        session.close()


def test_missing_or_malformed_definition_revision_rejected_without_claim(provider_env):
    env = provider_env
    before = _execution_count(env["SessionFactory"])
    for index, bad_revision in enumerate((None, "", " padded ", "x" * 129)):
        session = env["SessionFactory"]()
        try:
            store = M1ExecutionReceiptStore(
                WorkflowService(session), inputs=PAYLOAD
            )
            with pytest.raises(ReceiptIntegrityError):
                store.claim_registered_case(
                    owner_id=env["owner"].principal_id,
                    workflow_id=env["workflow_id"],
                    workflow_revision_id=env["workflow_revision_id"],
                    idempotency_key=f"phase3-bad-revision-{index}",
                    input_digest=_input_digest(PAYLOAD),
                    case_id=CASE_ID,
                    definition_revision_id=bad_revision,
                    definition_digest=DEFINITION_DIGEST,
                )
        finally:
            session.close()
    assert _execution_count(env["SessionFactory"]) == before


class _TamperingWorkflowService(WorkflowService):
    """Real WorkflowService that alters one persisted row field after claim."""

    def __init__(self, db, *, field_name: str, tampered_value):
        super().__init__(db)
        self._field_name = field_name
        self._tampered_value = tampered_value

    def claim_execution(self, *args, **kwargs):
        response = super().claim_execution(*args, **kwargs)
        if (
            response.outcome is ExecutionClaimOutcome.NEWLY_CLAIMED
            and response.execution_id
        ):
            row = self.get_execution(execution_id=response.execution_id)
            if row is not None:
                setattr(row, self._field_name, self._tampered_value)
                self.db.commit()
        return response


@pytest.mark.parametrize(
    ("field_name", "tampered_value"),
    [
        ("case_id", "other-case"),
        ("definition_revision_id", "other-definition-revision"),
        ("definition_digest", "e" * 64),
        ("baseline_id", "bl-contradictory"),
        ("baseline_digest", "f" * 64),
        ("claim_id", "other-claim-id"),
        ("idempotency_key", "other-idempotency-key"),
    ],
)
def test_contradictory_persisted_association_fails_closed_before_dispatch(
    provider_env, field_name, tampered_value
):
    env = provider_env
    runner = CountingRunner()

    def service_class(session):
        return _TamperingWorkflowService(
            session, field_name=field_name, tampered_value=tampered_value
        )

    with pytest.raises(ReceiptIntegrityError):
        _execute(
            env,
            key=f"phase3-tamper-{field_name}",
            binding=_binding(),
            service_cls=service_class,
            runner=runner,
        )

    assert runner.dispatch_count == 0
    assert _execution_count(env["SessionFactory"]) >= 1


def test_cross_owner_rejected_before_claim_and_receipt_provenance_denied(provider_env):
    env = provider_env
    before = _execution_count(env["SessionFactory"])
    runner = CountingRunner()
    with pytest.raises(PermissionError):
        _execute(
            env,
            key="phase3-cross-owner-1",
            binding=_binding(),
            principal=env["other"],
            runner=runner,
        )
    assert runner.dispatch_count == 0
    assert _execution_count(env["SessionFactory"]) == before

    result, owner_runner, _ = _execute(
        env, key="phase3-owner-auth-1", binding=_binding()
    )
    assert owner_runner.dispatch_count == 1

    session = env["SessionFactory"]()
    try:
        service = WorkflowService(session)
        store = M1ExecutionReceiptStore(service, inputs=PAYLOAD)
        with pytest.raises(PermissionError):
            store.get_authorized_receipt(
                principal=env["other"], execution_id=result.execution_id
            )
        with pytest.raises(PermissionError):
            store.get_registered_case_provenance(
                principal=env["other"], execution_id=result.execution_id
            )
    finally:
        session.close()


def test_unknown_revision_rejected_before_claim_with_zero_dispatch(provider_env):
    env = provider_env
    before = _execution_count(env["SessionFactory"])
    runner = CountingRunner()
    with pytest.raises(WorkflowRevisionUnavailable):
        _execute(
            env,
            key="phase3-unknown-revision-1",
            binding=_binding(),
            workflow_revision_id="missing-revision",
            runner=runner,
        )
    assert runner.dispatch_count == 0
    assert _execution_count(env["SessionFactory"]) == before


def test_ordinary_unbound_execution_remains_compatible(provider_env):
    env = provider_env
    result, runner, _ = _execute(env, key="phase3-ordinary-1", binding=None)
    assert runner.dispatch_count == 1
    assert result.status == "SUCCESS"

    session = env["SessionFactory"]()
    try:
        service = WorkflowService(session)
        row = service.get_execution(execution_id=result.execution_id)
        assert row is not None
        assert row.case_id is None
        assert row.definition_revision_id is None
        assert row.definition_digest is None
        assert row.claim_id is None
        provenance = service.get_registered_case_provenance(
            execution_id=result.execution_id,
            principal=env["owner"],
        )
        assert provenance is None
        store = M1ExecutionReceiptStore(service, inputs=PAYLOAD)
        receipt = store.get_authorized_receipt(
            principal=env["owner"], execution_id=result.execution_id
        )
        assert receipt is not None
        assert receipt.case_id is None
        assert receipt.definition_revision_id is None
        assert receipt.definition_digest is None
    finally:
        session.close()


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Pending M1 correction requested on PR #36: claim_execution must "
        "reject explicitly supplied baseline_id/baseline_digest that "
        "contradict the immutable revision"
    ),
)
def test_m1_direct_claim_must_reject_contradictory_baseline(provider_env):
    env = provider_env
    before = _execution_count(env["SessionFactory"])
    session = env["SessionFactory"]()
    try:
        service = WorkflowService(session)
        with pytest.raises(HTTPException) as exc:
            service.claim_execution(
                workflow_id=env["workflow_id"],
                claim_in=ExecutionClaimRequest(
                    idempotency_key="phase3-contradictory-baseline-1",
                    revision_id=env["workflow_revision_id"],
                    input_payload=copy.deepcopy(PAYLOAD),
                    initial_status="running",
                ),
                case_id=CASE_ID,
                definition_digest=DEFINITION_DIGEST,
                claim_id="phase3-contradictory-baseline-1",
                baseline_id="bl-contradictory",
                baseline_digest="f" * 64,
                definition_revision_id=DEFINITION_REVISION_ID,
            )
        assert exc.value.status_code in (409, 422)
    finally:
        session.close()
    assert _execution_count(env["SessionFactory"]) == before


def _fresh_session_factory(env):
    engine = _open_engine(env["db_url"])
    return sessionmaker(bind=engine, autocommit=False, autoflush=False)

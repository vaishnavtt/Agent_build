"""Registered-case execution boundary — CONTRACT / INTERFACE tests.

Every provider, reply and receipt double in this module is a fixture stand-in
for the Member 1 authoritative ledger extension (nullable ``case_id`` /
``definition_digest`` columns plus atomic claim-time binding). These tests
prove the Member 4 boundary behaviour only. They are **not** production
acceptance: no authoritative persistence provider exists yet, so
``execute_registered_case`` still refuses to dispatch without one.
"""

import asyncio
import copy
from dataclasses import dataclass, replace
from types import SimpleNamespace

import pytest

from app.schemas.testing import TestCaseSchema as Member5TestCase
from app.schemas.testing import TypedOutputAssertion
from app.services.member4_execution_adapter import (
    CaseBindingError,
    ClaimState,
    ExecutionClaim,
    IdempotencyConflict,
    Member4AuthorizedExecutionAdapter,
    ReceiptIntegrityError,
    ReceiptUnavailable,
    RegisteredCaseBinding,
    RegisteredCaseReceiptReader,
    RegisteredClaimProvenance,
    VerifiedReceiptEvidence,
    WorkflowRevisionUnavailable,
    _input_digest,
)
from app.services.member4_execution_bindings import (
    execute_registered_case,
    registered_case_idempotency_key,
    resolve_registered_case_for_execution,
)
from app.services.repair.receipt_verification import (
    ImmutableTestDefinition,
    RegisteredVerificationBaseline,
    TerminalReceiptAssertions,
)
from app.services.repair.graph_policy import fingerprint
from app.services.repair.recovery_contracts import (
    BaselineTest,
    RecoveryScope,
    VerificationBaseline,
)
from app.services.reliability.execution_adapter import (
    ExecutionEvidenceExpectation,
    ExecutionResult,
    validate_execution_evidence,
)
from app.services.reliability.orchestration import (
    AssertionPersistenceAcknowledgment,
    ReliabilityOrchestrator,
)
from app.services.testing.definition_digest import compute_test_definition_digest
from app.services.testing.registered_case_registry import RegisteredTestCaseLookup

WORKFLOW_ID = "workflow-1"
REVISION_ID = "revision-1"
ORIGINAL_RUN = "original-run"
CASE_ID = "case-1"
BASELINE_ID = "bl-0123456789abcdef"
BASELINE_DIGEST = "a" * 64
PAYLOAD = {"in1": "മലയാളം-🚀"}
EXPECTED = "മലയാളം-🚀"

NODES = [
    {"id": "in1", "type": "Input", "name": "Input", "position": {"x": 0, "y": 0}, "config": {"required": True}},
    {"id": "out1", "type": "Output", "name": "Output", "position": {"x": 1, "y": 0}, "config": {}},
]
EDGES = [{"id": "e1", "source": "in1", "target": "out1"}]

SCOPE = RecoveryScope(
    workflow_id=WORKFLOW_ID, workflow_revision_id=REVISION_ID, execution_run_id=ORIGINAL_RUN
)


@dataclass(frozen=True)
class Principal:
    principal_id: str = "owner"
    is_authenticated: bool = True


OWNER = Principal("owner")


def make_definition(case_id: str = CASE_ID) -> ImmutableTestDefinition:
    case = Member5TestCase(
        test_case_id=case_id,
        name=case_id,
        description="Registered-case boundary definition",
        category="normal",
        sample_input=copy.deepcopy(PAYLOAD),
        expected_behavior="Preserve the approved output",
        criterion_id=f"criterion-{case_id}",
        generation_source="structured_requirement",
        typed_assertions=[
            TypedOutputAssertion(
                assertion_type="exact_value", target_field="result", expected_value=EXPECTED
            )
        ],
    )
    reference = BaselineTest(test_id=case_id, definition_revision_id=f"definition-{case_id}")
    return ImmutableTestDefinition(reference, compute_test_definition_digest(case), case)


DEFINITION = make_definition()
DEFINITION_DIGEST = DEFINITION.digest
DEFINITION_REVISION_ID = DEFINITION.reference.definition_revision_id


@dataclass(frozen=True)
class Revision:
    id: str
    workflow_id: str
    snapshot: dict
    graph_digest: str | None = None
    requirements_baseline: dict | None = None
    is_candidate: bool = False
    source_revision_id: str | None = None


_AUTO = object()


class RevisionReader:
    """CONTRACT DOUBLE: authorized immutable revision reader."""

    def __init__(
        self,
        owner_id: str = "owner",
        workflow_id: str = WORKFLOW_ID,
        revision_id: str = REVISION_ID,
        *,
        snapshot: dict | None = None,
        graph_digest=_AUTO,
        requirements_baseline=_AUTO,
        is_candidate: bool = False,
    ):
        self.owner_id = owner_id
        if snapshot is None:
            snapshot = {
                "id": workflow_id,
                "name": "Registered case workflow",
                "revision_id": revision_id,
                "metadata": {
                    "id": workflow_id,
                    "name": "Registered case workflow",
                    "requirements_baseline": {
                        "baseline_id": BASELINE_ID,
                        "baseline_digest": BASELINE_DIGEST,
                    },
                },
                "nodes": copy.deepcopy(NODES),
                "edges": copy.deepcopy(EDGES),
            }
        snapshot = copy.deepcopy(snapshot)
        if requirements_baseline is _AUTO:
            metadata = snapshot.get("metadata")
            requirements_baseline = (
                dict(metadata["requirements_baseline"])
                if isinstance(metadata, dict)
                and isinstance(metadata.get("requirements_baseline"), dict)
                else None
            )
        self.revision = Revision(
            id=revision_id,
            workflow_id=workflow_id,
            snapshot=snapshot,
            graph_digest=fingerprint(snapshot) if graph_digest is _AUTO else graph_digest,
            requirements_baseline=requirements_baseline,
            is_candidate=is_candidate,
        )
        self.calls = 0

    def get_authorized_revision(self, principal, workflow_id, revision_id):
        self.calls += 1
        if principal.is_authenticated is not True:
            raise PermissionError("A verified host principal is required.")
        if principal.principal_id != self.owner_id:
            raise PermissionError("Workflow access denied.")
        if (workflow_id, revision_id) != (self.revision.workflow_id, self.revision.id):
            return None
        return self.revision


class Runner:
    """CONTRACT DOUBLE: M4 engine runner; counts dispatches."""

    def __init__(self, status: str = "SUCCESS", result: dict | None = None):
        self.status = status
        self.result = {"result": EXPECTED} if result is None else result
        self.dispatch_count = 0
        self.calls: list[tuple] = []

    async def execute(self, workflow, inputs, execution_id, workflow_revision_id):
        self.dispatch_count += 1
        self.calls.append((copy.deepcopy(inputs), execution_id, workflow_revision_id))
        return SimpleNamespace(
            execution_id=execution_id,
            workflow_id=workflow.get("id"),
            workflow_revision_id=workflow_revision_id,
            status=self.status,
            result=copy.deepcopy(self.result),
            error_message=None,
            error_code=None,
            failed_node_id=None,
            node_logs=[{"node_id": "in1", "status": "SUCCESS"}],
            metrics={"total_duration_ms": 12.0},
        )


class RegisteredCaseStore:
    """CONTRACT DOUBLE: atomic claim-time binding over one ledger.

    This is deliberately not a persistence implementation. ``claim_overrides``
    and ``receipt_overrides`` let a test simulate a provider that returns
    inconsistent claims or receipts, which the M4 boundary must reject.
    """

    def __init__(self) -> None:
        self.claims: dict[str, ExecutionClaim] = {}
        self.receipts: dict[str, SimpleNamespace] = {}
        self.persisted_reports: list = []
        self.reads = 0
        self.claim_overrides: dict = {}
        self.receipt_overrides: dict = {}
        self.untrusted = False
        self.deny_principals: set[str] = set()
        self._sequence = 0

    # -- provider surface -------------------------------------------------
    def claim(self, **kwargs):
        raise AssertionError("ordinary claim used for a registered-case execution")

    def claim_registered_case(
        self,
        *,
        owner_id,
        workflow_id,
        workflow_revision_id,
        idempotency_key,
        input_digest,
        case_id,
        definition_revision_id,
        definition_digest,
    ):
        requested = (
            owner_id,
            workflow_id,
            workflow_revision_id,
            idempotency_key,
            input_digest,
            case_id,
            definition_revision_id,
            definition_digest,
        )
        existing = self.claims.get(idempotency_key)
        if existing is not None:
            bound = (
                existing.owner_id,
                existing.workflow_id,
                existing.workflow_revision_id,
                existing.idempotency_key,
                existing.input_digest,
                existing.case_id,
                existing.definition_revision_id,
                existing.definition_digest,
            )
            if bound != requested:
                return replace(existing, state=ClaimState.CONFLICT)
            state = (
                ClaimState.COMPLETED
                if existing.state is ClaimState.COMPLETED
                else ClaimState.IN_PROGRESS
            )
            return replace(existing, state=state)

        self._sequence += 1
        claim = ExecutionClaim(
            state=ClaimState.CLAIMED,
            execution_id=f"run-{self._sequence}",
            owner_id=owner_id,
            workflow_id=workflow_id,
            workflow_revision_id=workflow_revision_id,
            idempotency_key=idempotency_key,
            input_digest=input_digest,
            case_id=case_id,
            definition_revision_id=definition_revision_id,
            definition_digest=definition_digest,
        )
        self.claims[idempotency_key] = claim
        return replace(claim, **self.claim_overrides)

    def seed_claim(self, claim: ExecutionClaim) -> None:
        self.claims[claim.idempotency_key] = claim

    def persist_terminal(self, claim, report):
        self.persisted_reports.append(report)
        self.claims[claim.idempotency_key] = replace(claim, state=ClaimState.COMPLETED)
        evidence = {
            "execution_id": claim.execution_id,
            "owner_id": claim.owner_id,
            "workflow_id": claim.workflow_id,
            "workflow_revision_id": claim.workflow_revision_id,
            "idempotency_key": claim.idempotency_key,
            "input_digest": claim.input_digest,
            "status": report.status,
            "output_result": report.result,
            "error_message": report.error_message,
            "error_code": report.error_code,
            "failed_node_id": report.failed_node_id,
            "node_logs": report.node_logs,
            "metrics": report.metrics,
            "is_trusted": not self.untrusted,
            "case_id": claim.case_id,
            "definition_revision_id": claim.definition_revision_id,
            "definition_digest": claim.definition_digest,
        }
        evidence.update(self.receipt_overrides)
        self.receipts[claim.execution_id] = SimpleNamespace(**evidence)

    def get_authorized_receipt(self, principal, execution_id):
        self.reads += 1
        if principal.is_authenticated is not True:
            raise PermissionError("A verified host principal is required.")
        receipt = self.receipts.get(execution_id)
        if receipt is None:
            return None
        if principal.principal_id in self.deny_principals or principal.principal_id != receipt.owner_id:
            raise PermissionError("Execution receipt access denied.")
        return receipt

    def get_registered_case_provenance(self, principal, execution_id):
        """Provenance comes from the atomic claim, not from receipt fields."""
        if principal.is_authenticated is not True:
            raise PermissionError("A verified host principal is required.")
        for claim in self.claims.values():
            if claim.execution_id != execution_id or claim.case_id is None:
                continue
            if principal.principal_id != claim.owner_id:
                raise PermissionError("Execution receipt access denied.")
            return RegisteredClaimProvenance(
                claim_id=claim.idempotency_key,
                execution_id=claim.execution_id,
                owner_id=claim.owner_id,
                workflow_id=claim.workflow_id,
                workflow_revision_id=claim.workflow_revision_id,
                baseline_id=BASELINE_ID,
                baseline_digest=BASELINE_DIGEST,
                case_id=claim.case_id,
                definition_revision_id=claim.definition_revision_id,
                definition_digest=claim.definition_digest,
                input_digest=claim.input_digest,
                idempotency_key=claim.idempotency_key,
            )
        return None


class PlainStore:
    """CONTRACT DOUBLE: ordinary-only store (no atomic case binding)."""

    def __init__(
        self,
        claim_case_id: str | None = None,
        claim_definition: str | None = None,
        claim_definition_revision: str | None = None,
    ):
        self._claim_case_id = claim_case_id
        self._claim_definition = claim_definition
        self._claim_definition_revision = claim_definition_revision
        self.receipts: dict[str, SimpleNamespace] = {}
        self.claim_count = 0

    def claim(self, *, owner_id, workflow_id, workflow_revision_id, idempotency_key, input_digest):
        self.claim_count += 1
        return ExecutionClaim(
            state=ClaimState.CLAIMED,
            execution_id="run-plain",
            owner_id=owner_id,
            workflow_id=workflow_id,
            workflow_revision_id=workflow_revision_id,
            idempotency_key=idempotency_key,
            input_digest=input_digest,
            case_id=self._claim_case_id,
            definition_revision_id=self._claim_definition_revision,
            definition_digest=self._claim_definition,
        )

    def persist_terminal(self, claim, report):
        self.receipts[claim.execution_id] = SimpleNamespace(
            execution_id=claim.execution_id,
            owner_id=claim.owner_id,
            workflow_id=claim.workflow_id,
            workflow_revision_id=claim.workflow_revision_id,
            idempotency_key=claim.idempotency_key,
            input_digest=claim.input_digest,
            status=report.status,
            output_result=report.result,
            error_message=report.error_message,
            error_code=report.error_code,
            failed_node_id=report.failed_node_id,
            node_logs=report.node_logs,
            metrics=report.metrics,
            is_trusted=True,
            case_id=None,
            definition_revision_id=None,
            definition_digest=None,
        )

    def get_authorized_receipt(self, principal, execution_id):
        return self.receipts.get(execution_id)


class StubLookup:
    """CONTRACT DOUBLE for Member 5's registered-case lookup."""

    def __init__(self, context):
        self._context = context
        self.calls = 0

    def resolve_registered_case(self, principal, scope, *, baseline_id, baseline_digest, case_id, definition_digest):
        self.calls += 1
        return self._context


def make_context(**overrides):
    fields = {
        "case_id": CASE_ID,
        "definition_revision_id": DEFINITION_REVISION_ID,
        "workflow_id": WORKFLOW_ID,
        "workflow_revision_id": REVISION_ID,
        "baseline_id": BASELINE_ID,
        "baseline_digest": BASELINE_DIGEST,
        "definition_digest": DEFINITION_DIGEST,
        "input_digest": _input_digest(PAYLOAD),
        "input_payload": copy.deepcopy(PAYLOAD),
        "typed_assertions": tuple(DEFINITION.case.typed_assertions),
    }
    fields.update(overrides)
    return SimpleNamespace(**fields)


def run_case(
    *,
    store=None,
    revisions=None,
    runner=None,
    principal=OWNER,
    scope=SCOPE,
    context=None,
    case_id=CASE_ID,
    baseline_id=BASELINE_ID,
    baseline_digest=BASELINE_DIGEST,
    definition_digest=DEFINITION_DIGEST,
    lookup=None,
):
    return asyncio.run(
        execute_registered_case(
            lookup=lookup or StubLookup(make_context() if context is None else context),
            principal=principal,
            scope=scope,
            baseline_id=baseline_id,
            baseline_digest=baseline_digest,
            case_id=case_id,
            definition_digest=definition_digest,
            receipts=store,
            revisions=revisions,
            runner=runner or Runner(),
        )
    )


# ---------------------------------------------------------------------------
# A. Provider boundary / valid claim
# ---------------------------------------------------------------------------


def test_contract_valid_registered_case_claim_executes_once():
    store, runner, revisions = RegisteredCaseStore(), Runner(), RevisionReader()
    result = run_case(store=store, revisions=revisions, runner=runner)

    assert result.status == "SUCCESS"
    assert result.case_id == CASE_ID
    assert result.definition_revision_id == DEFINITION_REVISION_ID
    assert result.definition_digest == DEFINITION_DIGEST
    assert result.receipt.is_trusted is True
    assert result.receipt.case_id == CASE_ID
    assert result.receipt.definition_revision_id == DEFINITION_REVISION_ID
    assert result.receipt.definition_digest == DEFINITION_DIGEST
    assert runner.dispatch_count == 1
    assert runner.calls[0][2] == REVISION_ID
    # The claim (not the caller) is the binding source of truth.
    key = registered_case_idempotency_key(SCOPE, CASE_ID)
    assert store.claims[key].case_id == CASE_ID
    assert store.claims[key].definition_revision_id == DEFINITION_REVISION_ID
    assert store.claims[key].definition_digest == DEFINITION_DIGEST


def test_contract_store_without_atomic_case_binding_fails_closed():
    store, runner = PlainStore(), Runner()
    with pytest.raises(ReceiptIntegrityError, match="durable receipt binding"):
        run_case(store=store, revisions=RevisionReader(), runner=runner)
    assert runner.dispatch_count == 0
    assert store.claim_count == 0


def test_contract_adapter_rejects_store_without_case_binding():
    store, runner = PlainStore(), Runner()
    adapter = Member4AuthorizedExecutionAdapter(
        revisions=RevisionReader(), receipts=store, runner=runner
    )
    with pytest.raises(CaseBindingError, match="cannot bind a registered case"):
        asyncio.run(
            adapter.execute(
                principal=OWNER,
                workflow_id=WORKFLOW_ID,
                workflow_revision_id=REVISION_ID,
                idempotency_key=registered_case_idempotency_key(SCOPE, CASE_ID),
                inputs=copy.deepcopy(PAYLOAD),
                registered_case=RegisteredCaseBinding(
                    CASE_ID, DEFINITION_REVISION_ID, DEFINITION_DIGEST
                ),
            )
        )
    assert runner.dispatch_count == 0
    assert store.claim_count == 0


class ClaimOnlyStore:
    """CONTRACT DOUBLE: atomic case claim but no provenance readback surface."""

    def __init__(self):
        self.inner = RegisteredCaseStore()

    @property
    def claims(self):
        return self.inner.claims

    @property
    def persisted_reports(self):
        return self.inner.persisted_reports

    def claim(self, **kwargs):
        return self.inner.claim(**kwargs)

    def claim_registered_case(self, **kwargs):
        return self.inner.claim_registered_case(**kwargs)

    def persist_terminal(self, claim, report):
        return self.inner.persist_terminal(claim, report)

    def get_authorized_receipt(self, principal, execution_id):
        return self.inner.get_authorized_receipt(principal, execution_id)


def test_contract_store_without_provenance_fails_closed_before_claim():
    store, runner = ClaimOnlyStore(), Runner()
    with pytest.raises(ReceiptIntegrityError, match="provenance"):
        run_case(store=store, revisions=RevisionReader(), runner=runner)
    assert store.claims == {}
    assert runner.dispatch_count == 0
    assert store.persisted_reports == []


def test_contract_adapter_requires_provenance_before_registered_claim():
    store, runner = ClaimOnlyStore(), Runner()
    adapter = Member4AuthorizedExecutionAdapter(
        revisions=RevisionReader(), receipts=store, runner=runner
    )
    with pytest.raises(CaseBindingError, match="provenance"):
        asyncio.run(
            adapter.execute(
                principal=OWNER,
                workflow_id=WORKFLOW_ID,
                workflow_revision_id=REVISION_ID,
                idempotency_key=registered_case_idempotency_key(SCOPE, CASE_ID),
                inputs=copy.deepcopy(PAYLOAD),
                registered_case=RegisteredCaseBinding(
                    CASE_ID, DEFINITION_REVISION_ID, DEFINITION_DIGEST
                ),
            )
        )
    assert store.claims == {}
    assert runner.dispatch_count == 0
    assert store.persisted_reports == []


# ---------------------------------------------------------------------------
# B. Required / forbidden binding fields
# ---------------------------------------------------------------------------


def test_contract_missing_case_id_rejected_before_claim():
    store, runner = RegisteredCaseStore(), Runner()
    with pytest.raises(CaseBindingError):
        run_case(
            store=store,
            revisions=RevisionReader(),
            runner=runner,
            context=make_context(case_id=""),
            case_id="",
        )
    assert store.claims == {}
    assert runner.dispatch_count == 0


def test_contract_missing_definition_digest_rejected_before_claim():
    store, runner = RegisteredCaseStore(), Runner()
    with pytest.raises(ReceiptIntegrityError, match="canonical"):
        run_case(
            store=store,
            revisions=RevisionReader(),
            runner=runner,
            context=make_context(definition_digest=""),
            definition_digest="",
        )
    with pytest.raises(ReceiptIntegrityError, match="canonical"):
        run_case(
            store=store,
            revisions=RevisionReader(),
            runner=runner,
            context=make_context(definition_digest=None),
            definition_digest=None,
        )
    assert store.claims == {}
    assert runner.dispatch_count == 0


@pytest.mark.parametrize(
    "overrides",
    [
        {"definition_digest": None},
        {"case_id": None},
        {"case_id": None, "definition_digest": None},
    ],
)
def test_contract_partial_binding_on_claim_rejected(overrides):
    store, runner = RegisteredCaseStore(), Runner()
    store.claim_overrides = overrides
    with pytest.raises(CaseBindingError, match="different registered case"):
        run_case(store=store, revisions=RevisionReader(), runner=runner)
    assert runner.dispatch_count == 0


def test_contract_ordinary_execution_with_case_fields_rejected():
    store = PlainStore(claim_case_id=CASE_ID, claim_definition=DEFINITION_DIGEST)
    runner = Runner()
    adapter = Member4AuthorizedExecutionAdapter(
        revisions=RevisionReader(), receipts=store, runner=runner
    )
    with pytest.raises(CaseBindingError, match="ordinary execution claim"):
        asyncio.run(
            adapter.execute(
                principal=OWNER,
                workflow_id=WORKFLOW_ID,
                workflow_revision_id=REVISION_ID,
                idempotency_key="ordinary-key",
                inputs=copy.deepcopy(PAYLOAD),
            )
        )
    assert runner.dispatch_count == 0


# ---------------------------------------------------------------------------
# Replay and conflicts
# ---------------------------------------------------------------------------


def test_contract_exact_replay_returns_existing_without_redispatched():
    store, runner, revisions = RegisteredCaseStore(), Runner(), RevisionReader()
    first = run_case(store=store, revisions=revisions, runner=runner)
    second = run_case(store=store, revisions=revisions, runner=runner)

    assert second.execution_id == first.execution_id
    assert second.status == "SUCCESS"
    assert second.case_id == CASE_ID
    assert second.receipt.definition_digest == DEFINITION_DIGEST
    assert runner.dispatch_count == 1  # replay never redispatches


def test_contract_idempotency_key_is_deterministic_and_case_scoped():
    key = registered_case_idempotency_key(SCOPE, CASE_ID)
    assert key == registered_case_idempotency_key(SCOPE, CASE_ID)
    assert key.startswith("m4case:")
    assert len(key) <= 100
    assert key != registered_case_idempotency_key(SCOPE, "case-2")
    assert key != registered_case_idempotency_key(
        SCOPE.model_copy(update={"execution_run_id": "other-run"}), CASE_ID
    )
    with pytest.raises(ReceiptIntegrityError):
        registered_case_idempotency_key(SCOPE, "")


@pytest.mark.parametrize(
    "field,value",
    [
        ("case_id", "case-other"),
        ("definition_revision_id", "revision-other"),
        ("definition_digest", "c" * 64),
        ("input_digest", _input_digest({"in1": "other"})),
        ("workflow_id", "workflow-other"),
        ("workflow_revision_id", "revision-other"),
        ("owner_id", "other-owner"),
    ],
)
def test_contract_conflicting_binding_rejected(field, value):
    store, runner = RegisteredCaseStore(), Runner()
    key = registered_case_idempotency_key(SCOPE, CASE_ID)
    store.seed_claim(
        ExecutionClaim(
            state=ClaimState.CLAIMED,
            execution_id="run-existing",
            owner_id=OWNER.principal_id,
            workflow_id=WORKFLOW_ID,
            workflow_revision_id=REVISION_ID,
            idempotency_key=key,
            input_digest=_input_digest(PAYLOAD),
            case_id=CASE_ID,
            definition_revision_id=DEFINITION_REVISION_ID,
            definition_digest=DEFINITION_DIGEST,
        )
    )
    store.claims[key] = replace(store.claims[key], **{field: value})
    with pytest.raises(IdempotencyConflict):
        run_case(store=store, revisions=RevisionReader(), runner=runner)
    assert runner.dispatch_count == 0


@pytest.mark.parametrize(
    "field,value",
    [("workflow_id", "workflow-other"), ("workflow_revision_id", "revision-other")],
)
def test_contract_claim_with_wrong_workflow_identity_rejected(field, value):
    store, runner = RegisteredCaseStore(), Runner()
    store.claim_overrides = {field: value}
    with pytest.raises(ReceiptIntegrityError, match="different request data"):
        run_case(store=store, revisions=RevisionReader(), runner=runner)
    assert runner.dispatch_count == 0


# ---------------------------------------------------------------------------
# C. Independent input integrity
# ---------------------------------------------------------------------------


def test_contract_independent_digest_mismatch_rejected_before_claim():
    store, runner = RegisteredCaseStore(), Runner()
    with pytest.raises(ReceiptIntegrityError, match="does not match its payload"):
        run_case(
            store=store,
            revisions=RevisionReader(),
            runner=runner,
            context=make_context(input_digest=_input_digest({"in1": "other"})),
        )
    assert store.claims == {}
    assert runner.dispatch_count == 0


def test_contract_context_identity_mismatch_rejected_before_claim():
    store, runner = RegisteredCaseStore(), Runner()
    with pytest.raises(ReceiptIntegrityError, match="does not match the authorized scope"):
        run_case(
            store=store,
            revisions=RevisionReader(),
            runner=runner,
            context=make_context(workflow_revision_id="revision-other"),
        )
    assert store.claims == {}
    assert runner.dispatch_count == 0


# ---------------------------------------------------------------------------
# D. Receipt validation
# ---------------------------------------------------------------------------


def test_contract_untrusted_terminal_receipt_rejected():
    store, runner = RegisteredCaseStore(), Runner()
    store.untrusted = True
    with pytest.raises(ReceiptIntegrityError, match="not trusted terminal evidence"):
        run_case(store=store, revisions=RevisionReader(), runner=runner)
    assert runner.dispatch_count == 1  # dispatched, but the receipt can never be accepted


def test_contract_wrong_execution_receipt_rejected():
    store, runner = RegisteredCaseStore(), Runner()
    store.receipt_overrides = {"execution_id": "other-run"}
    with pytest.raises(ReceiptIntegrityError, match="invalid identity or scope"):
        run_case(store=store, revisions=RevisionReader(), runner=runner)


def test_contract_missing_receipt_readback_rejected():
    store = ReceiptOnlyStore(None)
    with pytest.raises(ReceiptUnavailable, match="unavailable"):
        Member4AuthorizedExecutionAdapter.read_registered_case_receipt(
            store,
            principal=OWNER,
            execution_id="run-missing",
            case_id=CASE_ID,
            definition_revision_id=DEFINITION_REVISION_ID,
            definition_digest=DEFINITION_DIGEST,
        )


@pytest.mark.parametrize(
    "overrides",
    [
        {"case_id": "case-other"},
        {"definition_digest": "c" * 64},
        {"case_id": CASE_ID, "definition_digest": None},
        {"case_id": None, "definition_digest": DEFINITION_DIGEST},
        {"case_id": None, "definition_digest": None},
    ],
)
def test_contract_wrong_case_binding_on_receipt_rejected(overrides):
    store, runner = RegisteredCaseStore(), Runner()
    store.receipt_overrides = overrides
    with pytest.raises(CaseBindingError):
        run_case(store=store, revisions=RevisionReader(), runner=runner)


def test_contract_authorized_readback_after_restart_preserves_binding():
    store, runner = RegisteredCaseStore(), Runner()
    first = run_case(store=store, revisions=RevisionReader(), runner=runner)
    reads_before = store.reads

    # "Restart": a brand-new adapter/reader over the same durable store.
    receipt = Member4AuthorizedExecutionAdapter.read_registered_case_receipt(
        store,
        principal=OWNER,
        execution_id=first.execution_id,
        case_id=CASE_ID,
        definition_revision_id=DEFINITION_REVISION_ID,
        definition_digest=DEFINITION_DIGEST,
    )
    assert receipt.execution_id == first.execution_id
    assert receipt.status == "SUCCESS"
    assert receipt.output_result == {"result": EXPECTED}
    assert receipt.case_id == CASE_ID
    assert receipt.definition_digest == DEFINITION_DIGEST
    assert store.reads > reads_before
    assert runner.dispatch_count == 1

    reader = RegisteredCaseReceiptReader(
        store,
        case_id=CASE_ID,
        definition_revision_id=DEFINITION_REVISION_ID,
        definition_digest=DEFINITION_DIGEST,
    )
    assert reader.get_authorized_receipt(OWNER, first.execution_id).case_id == CASE_ID
    assert reader.get_registered_case_provenance(OWNER, first.execution_id).case_id == CASE_ID
    assert reader.read_verified_receipt(OWNER, first.execution_id).binding == RegisteredCaseBinding(
        CASE_ID, DEFINITION_REVISION_ID, DEFINITION_DIGEST
    )

    with pytest.raises(CaseBindingError):
        Member4AuthorizedExecutionAdapter.read_registered_case_receipt(
            store,
            principal=OWNER,
            execution_id=first.execution_id,
            case_id="case-2",
            definition_revision_id=DEFINITION_REVISION_ID,
            definition_digest=DEFINITION_DIGEST,
        )


def test_contract_registered_binding_immutable_after_claim():
    class DriftingClaimStore(RegisteredCaseStore):
        def persist_terminal(self, claim, report):
            super().persist_terminal(claim, report)
            stored = self.claims[claim.idempotency_key]
            self.claims[claim.idempotency_key] = replace(stored, case_id="case-other")

    store, runner = DriftingClaimStore(), Runner()
    with pytest.raises(CaseBindingError):
        run_case(store=store, revisions=RevisionReader(), runner=runner)
    assert runner.dispatch_count == 1
    assert store.claims[registered_case_idempotency_key(SCOPE, CASE_ID)].case_id == "case-other"


@pytest.mark.parametrize(
    "field,value",
    [("workflow_id", "workflow-other"), ("workflow_revision_id", "revision-other")],
)
def test_contract_authorized_registered_readback_rejects_scope_drift(field, value):
    store, runner = RegisteredCaseStore(), Runner()
    first = run_case(store=store, revisions=RevisionReader(), runner=runner)
    setattr(store.receipts[first.execution_id], field, value)
    with pytest.raises(CaseBindingError):
        Member4AuthorizedExecutionAdapter.read_registered_case_receipt(
            store,
            principal=OWNER,
            execution_id=first.execution_id,
            case_id=CASE_ID,
            definition_revision_id=DEFINITION_REVISION_ID,
            definition_digest=DEFINITION_DIGEST,
        )


# ---------------------------------------------------------------------------
# Cross-user / wrong scope
# ---------------------------------------------------------------------------


def test_contract_cross_user_and_wrong_scope_denied():
    store, runner = RegisteredCaseStore(), Runner()
    with pytest.raises(PermissionError):
        run_case(
            store=store,
            revisions=RevisionReader(),
            runner=runner,
            principal=Principal("intruder"),
        )
    assert store.claims == {}
    assert runner.dispatch_count == 0

    first = run_case(store=store, revisions=RevisionReader(), runner=runner)
    with pytest.raises(PermissionError):
        Member4AuthorizedExecutionAdapter.read_registered_case_receipt(
            store,
            principal=Principal("intruder"),
            execution_id=first.execution_id,
            case_id=CASE_ID,
            definition_revision_id=DEFINITION_REVISION_ID,
            definition_digest=DEFINITION_DIGEST,
        )

    # Authorized revision reader resolves a different immutable revision.
    with pytest.raises(WorkflowRevisionUnavailable):
        run_case(
            store=RegisteredCaseStore(),
            revisions=RevisionReader(workflow_id="workflow-other"),
            runner=Runner(),
        )


def test_contract_unauthenticated_principal_denied_before_claim():
    store, runner = RegisteredCaseStore(), Runner()
    with pytest.raises(PermissionError):
        run_case(
            store=store,
            revisions=RevisionReader(),
            runner=runner,
            principal=Principal("owner", is_authenticated=False),
        )
    assert runner.dispatch_count == 0


# ---------------------------------------------------------------------------
# E. M5 receipt-bound assertions
# ---------------------------------------------------------------------------


def test_contract_m5_assertion_rejects_receipt_bound_to_other_case():
    store = ReceiptOnlyStore(_receipt(execution_id=ORIGINAL_RUN, case_id="case-other"))
    assertions = TerminalReceiptAssertions(store, evidence_source="member4_engine")
    # The registered entry point enforces the binding even though the configured
    # reader is only a general authorized reader.
    assert assertions.evaluate_registered(OWNER, SCOPE, DEFINITION) is None


def test_contract_m5_assertion_rejects_receipt_bound_to_other_definition():
    store = ReceiptOnlyStore(
        _receipt(execution_id=ORIGINAL_RUN, definition_digest="c" * 64)
    )
    assertions = TerminalReceiptAssertions(store, evidence_source="member4_engine")
    assert assertions.evaluate_registered(OWNER, SCOPE, DEFINITION) is None


def test_contract_m5_assertion_uses_exact_bound_receipt():
    store, runner = RegisteredCaseStore(), Runner()
    result = run_case(store=store, revisions=RevisionReader(), runner=runner)
    run_scope = SCOPE.model_copy(update={"execution_run_id": result.execution_id})

    assertions = TerminalReceiptAssertions(
        RegisteredCaseReceiptReader(
            store,
            case_id=CASE_ID,
            definition_revision_id=DEFINITION_REVISION_ID,
            definition_digest=DEFINITION_DIGEST,
        ),
        evidence_source="member4_engine",
    )
    evidence = assertions.evaluate(OWNER, run_scope, DEFINITION)
    assert evidence is not None
    assert evidence.passed is True
    assert evidence.execution_status == "SUCCESS"
    assert evidence.definition_digest == DEFINITION_DIGEST
    assert evidence.scope.execution_run_id == result.execution_id
    assert runner.dispatch_count == 1

    # A reader bound to another definition cannot evaluate the same receipt.
    mismatched = TerminalReceiptAssertions(
        RegisteredCaseReceiptReader(
            store,
            case_id=CASE_ID,
            definition_revision_id=DEFINITION_REVISION_ID,
            definition_digest="c" * 64,
        ),
        evidence_source="member4_engine",
    )
    assert mismatched.evaluate(OWNER, run_scope, DEFINITION) is None


# ---------------------------------------------------------------------------
# F. M6 rejection of unbound / partial case evidence
# ---------------------------------------------------------------------------


def _receipt(**overrides):
    fields = {
        "execution_id": "run-1",
        "owner_id": "owner",
        "workflow_id": WORKFLOW_ID,
        "workflow_revision_id": REVISION_ID,
        "idempotency_key": registered_case_idempotency_key(SCOPE, CASE_ID),
        "input_digest": _input_digest(PAYLOAD),
        "status": "SUCCESS",
        "output_result": {"result": EXPECTED},
        "error_message": None,
        "error_code": None,
        "failed_node_id": None,
        "node_logs": [{"node_id": "in1", "status": "SUCCESS"}],
        "metrics": {"total_duration_ms": 12.0},
        "is_trusted": True,
        "case_id": CASE_ID,
        "definition_revision_id": DEFINITION_REVISION_ID,
        "definition_digest": DEFINITION_DIGEST,
    }
    fields.update(overrides)
    return SimpleNamespace(**fields)


class ReceiptOnlyStore:
    """CONTRACT DOUBLE: returns one pre-built receipt for any read.

    Deliberately exposes no protected claim provenance, modelling a general
    authorized reader that cannot prove a registered-case claim.
    """

    def __init__(self, receipt):
        self._receipt = receipt

    def get_authorized_receipt(self, principal, execution_id):
        return self._receipt


class ProtectedReceiptStore(ReceiptOnlyStore):
    """CONTRACT DOUBLE: protected claim record plus the receipt it produced.

    Provenance is derived from the stored claim, never from the receipt's own
    case fields, so an injected ordinary receipt cannot acquire provenance by
    relabelling itself. This is a test double for the M1 provider surface, not
    production acceptance.
    """

    def __init__(self, receipt, *, claim=None):
        super().__init__(receipt)
        self.claim = self._default_claim(receipt) if claim is None else claim
        self.claim_calls = 0
        self.persist_calls = 0

    @staticmethod
    def _default_claim(receipt):
        return ExecutionClaim(
            state=ClaimState.COMPLETED,
            execution_id=receipt.execution_id,
            owner_id=receipt.owner_id,
            workflow_id=receipt.workflow_id,
            workflow_revision_id=receipt.workflow_revision_id,
            idempotency_key=registered_case_idempotency_key(SCOPE, CASE_ID),
            input_digest=_input_digest(PAYLOAD),
            case_id=CASE_ID,
            definition_revision_id=DEFINITION_REVISION_ID,
            definition_digest=DEFINITION_DIGEST,
        )

    def claim(self, **kwargs):
        self.claim_calls += 1
        raise AssertionError("unexpected claim during registered-case read")

    def persist_terminal(self, *args, **kwargs):
        self.persist_calls += 1
        raise AssertionError("unexpected persistence during registered-case read")

    def get_registered_case_provenance(self, principal, execution_id):
        claim = self.claim
        if claim is None or claim.execution_id != execution_id:
            return None
        return RegisteredClaimProvenance(
            claim_id=claim.idempotency_key,
            execution_id=claim.execution_id,
            owner_id=claim.owner_id,
            workflow_id=claim.workflow_id,
            workflow_revision_id=claim.workflow_revision_id,
            baseline_id=BASELINE_ID,
            baseline_digest=BASELINE_DIGEST,
            case_id=claim.case_id,
            definition_revision_id=DEFINITION.reference.definition_revision_id,
            definition_digest=claim.definition_digest,
            input_digest=claim.input_digest,
            idempotency_key=claim.idempotency_key,
        )


@pytest.mark.parametrize(
    "overrides",
    [
        {"definition_digest": None},  # partial
        {"case_id": None},  # partial
        {"case_id": "x" * 129},  # malformed identifier
        {"definition_digest": "not-a-digest"},  # malformed digest
    ],
)
def test_contract_m6_receipt_gate_rejects_unbound_case_evidence(overrides):
    store = ReceiptOnlyStore(_receipt(**overrides))
    with pytest.raises((CaseBindingError, ReceiptIntegrityError)):
        Member4AuthorizedExecutionAdapter.read_terminal_receipt(
            store, principal=OWNER, execution_id="run-1"
        )


def test_contract_m6_registered_candidate_reader_rejects_unbound_receipt():
    from app.services.repair.registered_candidate_reader import RegisteredCandidateReader

    reader = RegisteredCandidateReader(
        workflows=None, receipts=ReceiptOnlyStore(_receipt(definition_digest=None))
    )
    assert reader(OWNER, SCOPE, "candidate-revision") is None

    bound_but_wrong = RegisteredCandidateReader(
        workflows=None, receipts=ReceiptOnlyStore(_receipt(case_id="case-other"))
    )
    # Shape is valid, but the flow is not a candidate run, so M6 still refuses.
    assert bound_but_wrong(OWNER, SCOPE, "candidate-revision") is None


# ---------------------------------------------------------------------------
# G. Real Member 5 registry alignment (registry real, provider is a double)
# ---------------------------------------------------------------------------


class HostBaselineSource:
    """CONTRACT DOUBLE: host-side ``VerificationEvidenceSource`` baseline supply.

    The M5 registry lookup itself is real; only the authoritative baseline
    *source* is controlled here, pending the production M1/M2 source.
    """

    def __init__(self, registered, scope):
        self._registered = registered
        self._scope = scope

    def get_baseline(self, principal, scope):
        return self._registered if scope == self._scope else None

    def get_candidate_run(self, principal, scope, candidate_revision_id):
        return None


class RevisionAwareRegistryLookup:
    """Mirror the published M5 definition-revision context field.

    The base M5 registry context does not yet carry ``definition_revision_id``.
    This wrapper copies the authoritative ``BaselineTest`` revision from the
    same registered baseline into the context, matching the published M5
    branch ``origin/integration/member5-definition-revision`` (63c9cda).
    The real M5 registry lookup still performs every resolution check.
    """

    def __init__(self, inner, registered):
        self.inner = inner
        self._registered = registered

    def resolve_registered_case(self, principal, scope, **kwargs):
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


def real_registry_lookup(principal_id: str = "owner", scope: RecoveryScope = SCOPE):
    baseline = VerificationBaseline(
        **scope.model_dump(),
        failed_tests=(),
        regression_tests=(DEFINITION.reference,),
    )
    registered = RegisteredVerificationBaseline(
        principal_id, baseline, (BASELINE_ID, BASELINE_DIGEST), (DEFINITION,)
    )
    return RevisionAwareRegistryLookup(
        RegisteredTestCaseLookup(HostBaselineSource(registered, scope)), registered
    )


def test_contract_base_m5_context_carries_authoritative_revision():
    baseline = VerificationBaseline(
        **SCOPE.model_dump(),
        failed_tests=(),
        regression_tests=(DEFINITION.reference,),
    )
    registered = RegisteredVerificationBaseline(
        "owner", baseline, (BASELINE_ID, BASELINE_DIGEST), (DEFINITION,)
    )
    raw_lookup = RegisteredTestCaseLookup(HostBaselineSource(registered, SCOPE))
    context = resolve_registered_case_for_execution(
        lookup=raw_lookup,
        principal=OWNER,
        scope=SCOPE,
        baseline_id=BASELINE_ID,
        baseline_digest=BASELINE_DIGEST,
        case_id=CASE_ID,
        definition_digest=DEFINITION_DIGEST,
    )
    assert context.definition_revision_id == DEFINITION.reference.definition_revision_id


def test_contract_base_m5_context_without_revision_fails_closed():
    baseline = VerificationBaseline(
        **SCOPE.model_dump(),
        failed_tests=(),
        regression_tests=(DEFINITION.reference,),
    )
    registered = RegisteredVerificationBaseline(
        "owner", baseline, (BASELINE_ID, BASELINE_DIGEST), (DEFINITION,)
    )
    raw_lookup = RegisteredTestCaseLookup(HostBaselineSource(registered, SCOPE))

    class MissingRevisionLookup:
        def resolve_registered_case(self, *args, **kwargs):
            context = raw_lookup.resolve_registered_case(*args, **kwargs)
            assert context is not None
            assert context.definition_revision_id == DEFINITION.reference.definition_revision_id
            fields = dict(vars(context))
            del fields["definition_revision_id"]
            return SimpleNamespace(**fields)

    with pytest.raises(ReceiptIntegrityError, match="incomplete|revision"):
        resolve_registered_case_for_execution(
            lookup=MissingRevisionLookup(),
            principal=OWNER,
            scope=SCOPE,
            baseline_id=BASELINE_ID,
            baseline_digest=BASELINE_DIGEST,
            case_id=CASE_ID,
            definition_digest=DEFINITION_DIGEST,
        )


def test_contract_real_registry_resolution_matches_m4_binding():
    lookup = real_registry_lookup()
    context = resolve_registered_case_for_execution(
        lookup=lookup,
        principal=OWNER,
        scope=SCOPE,
        baseline_id=BASELINE_ID,
        baseline_digest=BASELINE_DIGEST,
        case_id=CASE_ID,
        definition_digest=DEFINITION_DIGEST,
    )
    assert context.definition_digest == DEFINITION_DIGEST
    assert context.definition_revision_id == DEFINITION_REVISION_ID
    assert context.input_digest == _input_digest(DEFINITION.case.sample_input)
    assert context.workflow_revision_id == REVISION_ID


def test_contract_real_registry_execution_binds_exact_definition_digest():
    store, runner = RegisteredCaseStore(), Runner()
    result = run_case(
        lookup=real_registry_lookup(),
        store=store,
        revisions=RevisionReader(),
        runner=runner,
    )
    assert result.status == "SUCCESS"
    assert result.case_id == CASE_ID
    assert result.definition_revision_id == DEFINITION_REVISION_ID
    assert result.definition_digest == DEFINITION_DIGEST
    assert result.receipt.input_digest == _input_digest(DEFINITION.case.sample_input)
    assert result.receipt.definition_revision_id == DEFINITION_REVISION_ID
    assert result.receipt.definition_digest == DEFINITION_DIGEST
    assert runner.dispatch_count == 1


def test_contract_receipts_satisfy_exact_m5_evidence_expectation():
    store, runner = RegisteredCaseStore(), Runner()
    lookup = real_registry_lookup()
    result = run_case(lookup=lookup, store=store, revisions=RevisionReader(), runner=runner)
    context = resolve_registered_case_for_execution(
        lookup=lookup,
        principal=OWNER,
        scope=SCOPE,
        baseline_id=BASELINE_ID,
        baseline_digest=BASELINE_DIGEST,
        case_id=CASE_ID,
        definition_digest=DEFINITION_DIGEST,
    )
    receipt = Member4AuthorizedExecutionAdapter.read_registered_case_receipt(
        store,
        principal=OWNER,
        execution_id=result.execution_id,
        case_id=context.case_id,
        definition_revision_id=context.definition_revision_id,
        definition_digest=context.definition_digest,
    )
    evidence = ExecutionResult(
        status="COMPLETED",
        output_data=receipt.output_result,
        execution_id=receipt.execution_id,
        snapshot_id=receipt.workflow_revision_id,
        duration_ms=receipt.metrics["total_duration_ms"],
        case_id=context.case_id,
        definition_digest=context.definition_digest,
        evidence_source="member4_engine",
    )
    expectation = ExecutionEvidenceExpectation(
        context.case_id,
        context.definition_digest,
        context.workflow_revision_id,
        list(context.typed_assertions),
    )
    assert validate_execution_evidence(evidence, expectation) is None
    # Any receipt-level identity drift is a non-passing evidence reason.
    for field, value in (
        ("case_id", "case-other"),
        ("definition_digest", "c" * 64),
        ("snapshot_id", "revision-other"),
    ):
        assert validate_execution_evidence(
            evidence.model_copy(update={field: value}), expectation
        )


def test_contract_real_registry_assertion_evaluates_bound_receipt():
    store, runner = RegisteredCaseStore(), Runner()
    result = run_case(
        lookup=real_registry_lookup(),
        store=store,
        revisions=RevisionReader(),
        runner=runner,
    )
    run_scope = SCOPE.model_copy(update={"execution_run_id": result.execution_id})
    assertions = TerminalReceiptAssertions(
        RegisteredCaseReceiptReader(
            store,
            case_id=CASE_ID,
            definition_revision_id=DEFINITION_REVISION_ID,
            definition_digest=DEFINITION_DIGEST,
        ),
        evidence_source="member4_engine",
    )
    evidence = assertions.evaluate(OWNER, run_scope, DEFINITION)
    assert evidence is not None and evidence.passed is True
    assert evidence.definition_digest == DEFINITION_DIGEST


# ---------------------------------------------------------------------------
# H. Actual M5 registered-case assertion entry point (security regressions)
# ---------------------------------------------------------------------------


def registered_case_source(scope: RecoveryScope = SCOPE, principal_id: str = "owner"):
    baseline = VerificationBaseline(
        **scope.model_dump(),
        failed_tests=(),
        regression_tests=(DEFINITION.reference,),
    )
    registered = RegisteredVerificationBaseline(
        principal_id, baseline, (BASELINE_ID, BASELINE_DIGEST), (DEFINITION,)
    )
    return HostBaselineSource(registered, scope)


def registered_assertions(store):
    """M5 assertions configured with a *general* authorized reader only."""
    return TerminalReceiptAssertions(store, evidence_source="member4_engine")


def evaluate_through_m5(store):
    """Drive the real M5 entry point: ReliabilityOrchestrator.evaluate_case."""
    orchestrator = ReliabilityOrchestrator(
        registered_case_source(), assertions=registered_assertions(store)
    )
    return orchestrator.evaluate_case(
        OWNER,
        SCOPE,
        baseline_id=BASELINE_ID,
        baseline_digest=BASELINE_DIGEST,
        case_id=CASE_ID,
        definition_digest=DEFINITION_DIGEST,
        execution_id=ORIGINAL_RUN,
    )


@pytest.mark.parametrize(
    "receipt",
    [
        _receipt(execution_id=ORIGINAL_RUN, case_id=None, definition_digest=None),
        _receipt(execution_id=ORIGINAL_RUN, case_id=None, definition_digest=DEFINITION_DIGEST),
        _receipt(execution_id=ORIGINAL_RUN, case_id=CASE_ID, definition_digest=None),
        _receipt(execution_id=ORIGINAL_RUN, case_id="case-other"),
        _receipt(execution_id=ORIGINAL_RUN, definition_digest="c" * 64),
        _receipt(execution_id=ORIGINAL_RUN, input_digest="b" * 64),
        _receipt(execution_id=ORIGINAL_RUN, workflow_id="workflow-other"),
        _receipt(execution_id=ORIGINAL_RUN, workflow_revision_id="revision-other"),
        _receipt(execution_id=ORIGINAL_RUN, is_trusted=False),
        _receipt(execution_id=ORIGINAL_RUN, is_trusted=None),
        _receipt(execution_id=ORIGINAL_RUN, status="RUNNING"),
        _receipt(execution_id=ORIGINAL_RUN, output_result=None, node_logs=None),
        _receipt(execution_id=ORIGINAL_RUN, definition_digest="not-a-digest"),
        _receipt(execution_id=ORIGINAL_RUN, definition_digest="A" * 64),
    ],
)
def test_contract_m5_registered_entry_point_rejects_invalid_receipts(receipt):
    # Direct M5 assertion entry point.
    assert registered_assertions(ReceiptOnlyStore(receipt)).evaluate_registered(
        OWNER, SCOPE, DEFINITION
    ) is None
    # Actual orchestrated entry point used by the Reliability Lab.
    assert evaluate_through_m5(ReceiptOnlyStore(receipt)) is None


def test_contract_m5_registered_entry_point_rejects_historical_unbound_receipt():
    # A receipt persisted before case binding existed has no case fields at all.
    historical = SimpleNamespace(
        **{
            key: value
            for key, value in vars(_receipt(execution_id=ORIGINAL_RUN)).items()
            if key not in ("case_id", "definition_revision_id", "definition_digest")
        }
    )
    assert registered_assertions(
        ReceiptOnlyStore(historical)
    ).evaluate_registered(OWNER, SCOPE, DEFINITION) is None
    assert evaluate_through_m5(ReceiptOnlyStore(historical)) is None


def test_contract_m5_registered_entry_point_accepts_exact_bound_receipt():
    receipt = _receipt(execution_id=ORIGINAL_RUN)
    evidence = registered_assertions(ProtectedReceiptStore(receipt)).evaluate_registered(
        OWNER, SCOPE, DEFINITION
    )
    assert evidence is not None and evidence.passed is True
    assert evidence.execution_id == ORIGINAL_RUN
    assert evidence.definition_digest == DEFINITION_DIGEST
    assert evaluate_through_m5(ProtectedReceiptStore(receipt)) == (("assertion-1", True),)


def test_contract_m5_registered_path_cannot_bypass_strong_reader():
    # A general authorized reader (not RegisteredCaseReceiptReader) supplies a
    # receipt bound to another case. The ordinary path consumes it, but the
    # registered entry point must still refuse, proving the guard lives in the
    # registered path rather than in the caller's reader choice.
    store = ReceiptOnlyStore(_receipt(execution_id=ORIGINAL_RUN, case_id="case-other"))
    assertions = registered_assertions(store)
    assert assertions.evaluate(OWNER, SCOPE, DEFINITION) is not None
    assert assertions.evaluate_registered(OWNER, SCOPE, DEFINITION) is None
    assert evaluate_through_m5(
        ReceiptOnlyStore(_receipt(execution_id=ORIGINAL_RUN, case_id="case-other"))
    ) is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"case_id": None, "definition_digest": None},
        {"case_id": None, "definition_digest": DEFINITION_DIGEST},
        {"case_id": CASE_ID, "definition_digest": None},
        {"case_id": "case-other"},
        {"definition_digest": "c" * 64},
        {"definition_digest": "not-a-digest"},
    ],
)
def test_contract_registered_case_receipt_reader_rejects_unbound_or_mismatched(overrides):
    store = ReceiptOnlyStore(_receipt(execution_id=ORIGINAL_RUN, **overrides))
    reader = RegisteredCaseReceiptReader(
        store,
        case_id=CASE_ID,
        definition_revision_id=DEFINITION_REVISION_ID,
        definition_digest=DEFINITION_DIGEST,
    )
    with pytest.raises((CaseBindingError, ReceiptIntegrityError)):
        reader.get_authorized_receipt(OWNER, ORIGINAL_RUN)


def test_contract_ordinary_evaluation_remains_compatible_with_unbound_receipt():
    # Property 10: ordinary non-registered execution/evaluation keeps working.
    unbound = _receipt(
        execution_id=ORIGINAL_RUN,
        case_id=None,
        definition_revision_id=None,
        definition_digest=None,
    )
    evidence = registered_assertions(ReceiptOnlyStore(unbound)).evaluate(
        OWNER, SCOPE, DEFINITION
    )
    assert evidence is not None and evidence.passed is True
    assert evidence.execution_id == ORIGINAL_RUN


# ---------------------------------------------------------------------------
# H2. Zero-side-effect proof at the actual registered-case entry point
# ---------------------------------------------------------------------------
#
# The defect this section pins: an M5 entry point that routes a registered case
# through the *ordinary* ``evaluate`` accepts an ordinary trusted receipt, a
# receipt bound to another case, and a receipt bound to another definition, and
# still evaluates assertions and persists outcomes. These tests fail if that
# composition ever returns. Every invalid receipt must produce zero assertion
# evaluations and zero persistence attempts.


class CountingProtectedReceiptStore(ProtectedReceiptStore):
    def __init__(self, receipt, *, claim=None):
        super().__init__(receipt, claim=claim)
        self.reads = 0

    def get_authorized_receipt(self, principal, execution_id):
        self.reads += 1
        return super().get_authorized_receipt(principal, execution_id)


class CountingAssertionEvaluator:
    """Count real assertion evaluations so refusal cannot be masked by ``None``."""

    def __init__(self, inner):
        self._inner = inner
        self.calls = 0

    def evaluate(self, assertion, evidence):
        self.calls += 1
        return self._inner.evaluate(assertion, evidence)


class RecordingAssertionStore:
    """CONTRACT DOUBLE: records persistence attempts and acknowledges exactly."""

    def __init__(self):
        self.calls = []

    def persist(self, principal, context, execution_id, outcomes):
        self.calls.append((principal, context, execution_id, outcomes))
        return AssertionPersistenceAcknowledgment(
            principal.principal_id,
            context.workflow_id,
            context.workflow_revision_id,
            context.baseline_id,
            context.baseline_digest,
            context.case_id,
            context.definition_digest,
            context.input_digest,
            execution_id,
            outcomes,
            True,
        )


def instrumented_entry(receipt):
    """Build the real M5 entry point with counters on evaluation and persistence."""
    assertions = registered_assertions(ProtectedReceiptStore(receipt))
    evaluator = CountingAssertionEvaluator(assertions._evaluator)
    assertions._evaluator = evaluator
    store = RecordingAssertionStore()
    orchestrator = ReliabilityOrchestrator(
        registered_case_source(), assertions=assertions, store=store
    )
    return assertions, evaluator, store, orchestrator


def execute_instrumented(orchestrator, **overrides):
    kwargs = dict(
        baseline_id=BASELINE_ID,
        baseline_digest=BASELINE_DIGEST,
        case_id=CASE_ID,
        definition_digest=DEFINITION_DIGEST,
        execution_id=ORIGINAL_RUN,
    )
    kwargs.update(overrides)
    return orchestrator.evaluate_case(OWNER, SCOPE, **kwargs)


HISTORICAL_UNBOUND = SimpleNamespace(
    **{
        key: value
        for key, value in vars(_receipt(execution_id=ORIGINAL_RUN)).items()
        if key not in ("case_id", "definition_revision_id", "definition_digest")
    }
)

INVALID_REGISTERED_RECEIPTS = [
    pytest.param(
        _receipt(
            execution_id=ORIGINAL_RUN,
            case_id=None,
            definition_revision_id=None,
            definition_digest=None,
        ),
        id="ordinary-trusted",
    ),
    pytest.param(HISTORICAL_UNBOUND, id="historical-unbound"),
    pytest.param(
        _receipt(
            execution_id=ORIGINAL_RUN,
            case_id=None,
            definition_revision_id=None,
            definition_digest=DEFINITION_DIGEST,
        ),
        id="partial-definition-only",
    ),
    pytest.param(
        _receipt(execution_id=ORIGINAL_RUN, case_id=CASE_ID, definition_digest=None),
        id="partial-binding",
    ),
    pytest.param(
        _receipt(execution_id=ORIGINAL_RUN, case_id="case-other"),
        id="mismatched-case-id",
    ),
    pytest.param(
        _receipt(execution_id=ORIGINAL_RUN, definition_digest="c" * 64),
        id="mismatched-definition-digest",
    ),
    pytest.param(
        _receipt(execution_id=ORIGINAL_RUN, input_digest="b" * 64),
        id="incorrect-input-digest",
    ),
    pytest.param(
        _receipt(execution_id=ORIGINAL_RUN, workflow_id="workflow-other"),
        id="wrong-workflow-identity",
    ),
    pytest.param(
        _receipt(execution_id=ORIGINAL_RUN, workflow_revision_id="revision-other"),
        id="wrong-immutable-revision",
    ),
    pytest.param(
        _receipt(execution_id=ORIGINAL_RUN, is_trusted=False),
        id="untrusted",
    ),
    pytest.param(
        _receipt(execution_id=ORIGINAL_RUN, is_trusted=None),
        id="untrusted-missing",
    ),
    pytest.param(
        _receipt(execution_id=ORIGINAL_RUN, status="RUNNING"),
        id="nonterminal",
    ),
    pytest.param(
        _receipt(execution_id=ORIGINAL_RUN, output_result=None, node_logs=None),
        id="missing-output-and-logs",
    ),
    pytest.param(
        _receipt(execution_id=ORIGINAL_RUN, definition_digest="not-a-digest"),
        id="malformed-definition-digest",
    ),
    pytest.param(
        _receipt(execution_id=ORIGINAL_RUN, definition_digest="A" * 64),
        id="non-canonical-definition-digest",
    ),
]


@pytest.mark.parametrize("receipt", INVALID_REGISTERED_RECEIPTS)
def test_contract_invalid_registered_receipt_has_zero_side_effects(receipt):
    assertions, evaluator, store, orchestrator = instrumented_entry(receipt)

    # Direct M5 assertion entry point refuses without evaluating.
    assert assertions.evaluate_registered(OWNER, SCOPE, DEFINITION) is None
    # Orchestrated entry point refuses without evaluating or persisting.
    assert execute_instrumented(orchestrator) is None

    assert evaluator.calls == 0
    assert store.calls == []


def test_contract_valid_registered_receipt_evaluates_once_and_acknowledges_exactly():
    assertions, evaluator, store, orchestrator = instrumented_entry(
        _receipt(execution_id=ORIGINAL_RUN)
    )

    assert execute_instrumented(orchestrator) == (("assertion-1", True),)

    assert evaluator.calls == len(DEFINITION.case.typed_assertions) == 1
    assert len(store.calls) == 1
    principal, context, execution_id, outcomes = store.calls[0]
    assert principal == OWNER
    assert execution_id == ORIGINAL_RUN
    assert outcomes == (("assertion-1", True),)
    assert (context.case_id, context.definition_digest) == (CASE_ID, DEFINITION_DIGEST)
    assert context.input_digest == _input_digest(PAYLOAD)
    assert (context.baseline_id, context.baseline_digest) == (BASELINE_ID, BASELINE_DIGEST)
    assert (
        context.workflow_id,
        context.workflow_revision_id,
    ) == (WORKFLOW_ID, REVISION_ID)


def test_contract_m5_entry_point_uses_public_registered_evidence_path():
    """Pin the composition: registered cases must use the public evidence path."""

    class SpyAssertions(TerminalReceiptAssertions):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.ordinary_calls = 0
            self.read_calls = 0
            self.verified_evaluate_calls = 0
            self.read_evidence = None
            self.evaluated_evidence = None

        def evaluate(self, *args, **kwargs):
            self.ordinary_calls += 1
            return super().evaluate(*args, **kwargs)

        def read_registered_evidence(self, *args, **kwargs):
            self.read_calls += 1
            self.read_evidence = super().read_registered_evidence(*args, **kwargs)
            return self.read_evidence

        def evaluate_registered_evidence(self, principal, scope, definition, evidence):
            self.verified_evaluate_calls += 1
            self.evaluated_evidence = evidence
            return super().evaluate_registered_evidence(principal, scope, definition, evidence)

    assertions = SpyAssertions(
        ProtectedReceiptStore(_receipt(execution_id=ORIGINAL_RUN)),
        evidence_source="member4_engine",
    )
    orchestrator = ReliabilityOrchestrator(registered_case_source(), assertions=assertions)

    assert execute_instrumented(orchestrator) == (("assertion-1", True),)
    assert assertions.read_calls == 1
    assert assertions.verified_evaluate_calls == 1
    assert assertions.ordinary_calls == 0
    assert isinstance(assertions.read_evidence, VerifiedReceiptEvidence)
    assert assertions.evaluated_evidence is assertions.read_evidence
    assert assertions.read_evidence.is_intact()
    assert assertions.read_evidence.binding == RegisteredCaseBinding(
        case_id=CASE_ID, definition_revision_id=DEFINITION.reference.definition_revision_id,
        definition_digest=DEFINITION_DIGEST,
    )


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"baseline_id": "bl-other"}, id="wrong-baseline-id"),
        pytest.param({"baseline_digest": "b" * 64}, id="wrong-baseline-digest"),
    ],
)
def test_contract_registered_entry_point_rejects_unrelated_baseline_without_side_effects(
    overrides,
):
    assertions, evaluator, store, orchestrator = instrumented_entry(
        _receipt(execution_id=ORIGINAL_RUN)
    )

    assert execute_instrumented(orchestrator, **overrides) is None
    assert evaluator.calls == 0
    assert store.calls == []


def test_contract_registered_entry_point_rejects_wrong_execution_scope_without_side_effects():
    assertions, evaluator, store, orchestrator = instrumented_entry(
        _receipt(execution_id=ORIGINAL_RUN)
    )

    assert execute_instrumented(orchestrator, execution_id="other-run") is None
    assert evaluator.calls == 0
    assert store.calls == []


# ---------------------------------------------------------------------------
# Ordinary execution compatibility
# ---------------------------------------------------------------------------


def test_contract_ordinary_execution_unaffected():
    store, runner = PlainStore(), Runner()
    adapter = Member4AuthorizedExecutionAdapter(
        revisions=RevisionReader(), receipts=store, runner=runner
    )
    result = asyncio.run(
        adapter.execute(
            principal=OWNER,
            workflow_id=WORKFLOW_ID,
            workflow_revision_id=REVISION_ID,
            idempotency_key="ordinary-key",
            inputs=copy.deepcopy(PAYLOAD),
        )
    )
    assert result.status == "SUCCESS"
    assert result.case_id is None
    assert result.definition_revision_id is None
    assert result.definition_digest is None
    assert result.receipt.is_trusted is True
    assert result.receipt.case_id is None
    assert result.receipt.definition_revision_id is None
    assert result.receipt.definition_digest is None
    assert runner.dispatch_count == 1


def test_contract_ordinary_execution_rejects_bound_receipt():
    class BoundReceiptStore(PlainStore):
        def get_authorized_receipt(self, principal, execution_id):
            receipt = super().get_authorized_receipt(principal, execution_id)
            return SimpleNamespace(
                **{
                    **vars(receipt),
                    "case_id": CASE_ID,
                    "definition_revision_id": DEFINITION_REVISION_ID,
                    "definition_digest": DEFINITION_DIGEST,
                }
            )

    store, runner = BoundReceiptStore(), Runner()
    adapter = Member4AuthorizedExecutionAdapter(
        revisions=RevisionReader(), receipts=store, runner=runner
    )
    with pytest.raises(CaseBindingError, match="ordinary execution receipt"):
        asyncio.run(
            adapter.execute(
                principal=OWNER,
                workflow_id=WORKFLOW_ID,
                workflow_revision_id=REVISION_ID,
                idempotency_key="ordinary-key",
                inputs=copy.deepcopy(PAYLOAD),
            )
        )


# ---------------------------------------------------------------------------
# I. Correction 1: canonical baseline digest validation
# ---------------------------------------------------------------------------

NON_CANONICAL_DIGESTS = [
    ("uppercase", "A" * 64),
    ("short-40", "a" * 40),
    ("long-65", "a" * 65),
    ("leading-space", " " + "a" * 64),
    ("trailing-space", "a" * 64 + " "),
    ("non-hex", "g" * 64),
    ("empty", ""),
    ("not-a-digest", "not-a-digest"),
]


@pytest.mark.parametrize(
    "label,digest", NON_CANONICAL_DIGESTS, ids=[label for label, _ in NON_CANONICAL_DIGESTS]
)
def test_contract_non_canonical_baseline_digest_rejected_before_claim(label, digest):
    store, runner = RegisteredCaseStore(), Runner()
    with pytest.raises(ReceiptIntegrityError):
        run_case(
            store=store,
            revisions=RevisionReader(),
            runner=runner,
            context=make_context(baseline_digest=digest),
            baseline_digest=digest,
        )
    assert store.claims == {}
    assert runner.dispatch_count == 0
    assert store.persisted_reports == []


@pytest.mark.parametrize("digest", ["A" * 64, "a" * 40, "g" * 64])
def test_contract_matching_malformed_caller_and_provider_digest_rejected(digest):
    # The provider echoes the caller's malformed value: equality alone is not
    # canonicality and must not reach the protected claim.
    lookup = StubLookup(make_context(baseline_digest=digest))
    with pytest.raises(ReceiptIntegrityError):
        resolve_registered_case_for_execution(
            lookup=lookup,
            principal=OWNER,
            scope=SCOPE,
            baseline_id=BASELINE_ID,
            baseline_digest=digest,
            case_id=CASE_ID,
            definition_digest=DEFINITION_DIGEST,
        )
    store, runner = RegisteredCaseStore(), Runner()
    with pytest.raises(ReceiptIntegrityError):
        run_case(
            store=store,
            revisions=RevisionReader(),
            runner=runner,
            lookup=lookup,
            baseline_digest=digest,
        )
    assert store.claims == {}
    assert runner.dispatch_count == 0
    assert store.persisted_reports == []


def test_contract_valid_canonical_baseline_digest_still_executes():
    store, runner = RegisteredCaseStore(), Runner()
    result = run_case(store=store, revisions=RevisionReader(), runner=runner)
    assert result.status == "SUCCESS"
    assert runner.dispatch_count == 1


# ---------------------------------------------------------------------------
# J. Correction 2: authoritative graph and baseline association
# ---------------------------------------------------------------------------


def _assert_no_registered_side_effects(store, runner):
    assert store.claims == {}
    assert store.persisted_reports == []
    assert runner.dispatch_count == 0


def test_contract_registered_case_requires_independent_graph_digest():
    store, runner = RegisteredCaseStore(), Runner()
    with pytest.raises(WorkflowRevisionUnavailable):
        run_case(
            store=store,
            revisions=RevisionReader(graph_digest=None),
            runner=runner,
        )
    _assert_no_registered_side_effects(store, runner)


def test_contract_registered_case_rejects_stale_graph_digest():
    store, runner = RegisteredCaseStore(), Runner()
    with pytest.raises(WorkflowRevisionUnavailable):
        run_case(
            store=store,
            revisions=RevisionReader(graph_digest="b" * 64),
            runner=runner,
        )
    _assert_no_registered_side_effects(store, runner)


def test_contract_registered_case_ignores_content_derived_graph_digest():
    snapshot = RevisionReader().revision.snapshot
    snapshot["metadata"]["graph_digest"] = fingerprint(snapshot)
    store, runner = RegisteredCaseStore(), Runner()
    with pytest.raises(WorkflowRevisionUnavailable):
        run_case(
            store=store,
            revisions=RevisionReader(snapshot=snapshot, graph_digest=None),
            runner=runner,
        )
    _assert_no_registered_side_effects(store, runner)


def test_contract_registered_case_rejects_substituted_graph_content():
    clean = RevisionReader()
    substituted = copy.deepcopy(clean.revision.snapshot)
    substituted["nodes"][1]["position"] = {"x": 99, "y": 99}
    store, runner = RegisteredCaseStore(), Runner()
    with pytest.raises(WorkflowRevisionUnavailable):
        run_case(
            store=store,
            revisions=RevisionReader(
                snapshot=substituted, graph_digest=clean.revision.graph_digest
            ),
            runner=runner,
        )
    _assert_no_registered_side_effects(store, runner)


def test_contract_registered_case_rejects_missing_baseline_association():
    snapshot = RevisionReader().revision.snapshot
    del snapshot["metadata"]["requirements_baseline"]
    store, runner = RegisteredCaseStore(), Runner()
    with pytest.raises(WorkflowRevisionUnavailable):
        run_case(
            store=store,
            revisions=RevisionReader(snapshot=snapshot, requirements_baseline=None),
            runner=runner,
        )
    _assert_no_registered_side_effects(store, runner)


def test_contract_registered_case_rejects_baseline_mismatch():
    store, runner = RegisteredCaseStore(), Runner()
    with pytest.raises(WorkflowRevisionUnavailable):
        run_case(
            store=store,
            revisions=RevisionReader(
                requirements_baseline={
                    "baseline_id": BASELINE_ID,
                    "baseline_digest": "b" * 64,
                }
            ),
            runner=runner,
        )
    _assert_no_registered_side_effects(store, runner)


def test_contract_registered_case_rejects_inconsistent_baseline_column_and_metadata():
    snapshot = RevisionReader().revision.snapshot
    snapshot["metadata"]["requirements_baseline"]["baseline_digest"] = "b" * 64
    store, runner = RegisteredCaseStore(), Runner()
    with pytest.raises(WorkflowRevisionUnavailable):
        run_case(
            store=store,
            revisions=RevisionReader(
                snapshot=snapshot,
                requirements_baseline={
                    "baseline_id": BASELINE_ID,
                    "baseline_digest": BASELINE_DIGEST,
                },
            ),
            runner=runner,
        )
    _assert_no_registered_side_effects(store, runner)


def test_contract_registered_case_rejects_candidate_revision():
    store, runner = RegisteredCaseStore(), Runner()
    with pytest.raises(WorkflowRevisionUnavailable):
        run_case(
            store=store,
            revisions=RevisionReader(is_candidate=True),
            runner=runner,
        )
    _assert_no_registered_side_effects(store, runner)


# ---------------------------------------------------------------------------
# K. Correction 3: protected registered receipt provenance
# ---------------------------------------------------------------------------


def test_contract_trusted_ordinary_key_with_injected_case_fields_rejected():
    # Reproduces the independent finding: a trusted ordinary execution row is
    # labelled with a matching case_id/definition_digest. The protected claim
    # record still carries the registered-case key, so provenance cannot match
    # the ordinary execution key.
    receipt = _receipt(
        execution_id=ORIGINAL_RUN,
        idempotency_key="ordinary-owner-key",
        case_id=CASE_ID,
        definition_revision_id=DEFINITION_REVISION_ID,
        definition_digest=DEFINITION_DIGEST,
    )
    assertions, evaluator, recording, orchestrator = instrumented_entry(receipt)
    assert assertions.evaluate_registered(OWNER, SCOPE, DEFINITION) is None
    assert execute_instrumented(orchestrator) is None
    assert evaluator.calls == 0
    assert recording.calls == []

    store = ProtectedReceiptStore(receipt)
    assert registered_assertions(store).evaluate_registered(OWNER, SCOPE, DEFINITION) is None
    assert evaluate_through_m5(store) is None
    assert store.claim_calls == 0
    assert store.persist_calls == 0


def test_contract_general_reader_without_provenance_fails_closed():
    store = ReceiptOnlyStore(_receipt(execution_id=ORIGINAL_RUN))
    assertions = registered_assertions(store)
    evaluator = CountingAssertionEvaluator(assertions._evaluator)
    assertions._evaluator = evaluator

    assert assertions.evaluate_registered(OWNER, SCOPE, DEFINITION) is None
    assert evaluator.calls == 0
    with pytest.raises(CaseBindingError, match="provenance"):
        Member4AuthorizedExecutionAdapter.read_registered_case_receipt(
            store,
            principal=OWNER,
            execution_id=ORIGINAL_RUN,
            case_id=CASE_ID,
            definition_revision_id=DEFINITION_REVISION_ID,
            definition_digest=DEFINITION_DIGEST,
        )


class ProvenanceStore(ProtectedReceiptStore):
    """Test double that mutates one authoritative provenance field."""

    def __init__(self, receipt, **overrides):
        super().__init__(receipt)
        self._overrides = overrides

    def get_registered_case_provenance(self, principal, execution_id):
        provenance = super().get_registered_case_provenance(principal, execution_id)
        return None if provenance is None else replace(provenance, **self._overrides)


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"claim_id": ""}, id="missing-claim-identity"),
        pytest.param({"execution_id": "other-run"}, id="wrong-execution-identity"),
        pytest.param({"owner_id": "intruder"}, id="wrong-owner"),
        pytest.param({"workflow_id": "workflow-other"}, id="wrong-workflow"),
        pytest.param({"workflow_revision_id": "revision-other"}, id="wrong-revision"),
        pytest.param({"baseline_id": ""}, id="missing-baseline-id"),
        pytest.param({"baseline_digest": "A" * 64}, id="non-canonical-baseline-digest"),
        pytest.param({"baseline_digest": ""}, id="empty-baseline-digest"),
        pytest.param({"case_id": "case-other"}, id="wrong-case"),
        pytest.param({"definition_revision_id": "definition-other"}, id="wrong-definition-revision"),
        pytest.param({"definition_digest": "c" * 64}, id="wrong-definition-digest"),
        pytest.param({"input_digest": "b" * 64}, id="wrong-input-digest"),
        pytest.param({"idempotency_key": "ordinary-owner-key"}, id="ordinary-key"),
    ],
)
def test_contract_provenance_mismatch_rejected_without_evaluation_or_persistence(overrides):
    # A well-formed baseline id/digest is authoritative claim data: the
    # evidence boundary has no independent baseline to compare it against, so
    # identity/association is enforced at claim time (section J). Here the
    # provenance baseline must at least be canonical, otherwise it is refused.
    receipt = _receipt(execution_id=ORIGINAL_RUN)
    store = ProvenanceStore(receipt, **overrides)
    assertions = registered_assertions(store)
    evaluator = CountingAssertionEvaluator(assertions._evaluator)
    assertions._evaluator = evaluator

    assert assertions.evaluate_registered(OWNER, SCOPE, DEFINITION) is None
    assert evaluator.calls == 0
    assert store.claim_calls == 0
    assert store.persist_calls == 0
    recording = RecordingAssertionStore()
    orchestrator = ReliabilityOrchestrator(
        registered_case_source(),
        assertions=registered_assertions(ProvenanceStore(receipt, **overrides)),
        store=recording,
    )
    assert execute_instrumented(orchestrator) is None
    assert recording.calls == []
    with pytest.raises(CaseBindingError):
        Member4AuthorizedExecutionAdapter.read_registered_case_receipt(
            store,
            principal=OWNER,
            execution_id=ORIGINAL_RUN,
            case_id=CASE_ID,
            definition_revision_id=DEFINITION_REVISION_ID,
            definition_digest=DEFINITION_DIGEST,
        )


def test_contract_valid_protected_provenance_reads_and_acknowledges_once():
    receipt = _receipt(execution_id=ORIGINAL_RUN)
    store = ProtectedReceiptStore(receipt)
    read = Member4AuthorizedExecutionAdapter.read_registered_case_receipt(
        store,
        principal=OWNER,
        execution_id=ORIGINAL_RUN,
        case_id=CASE_ID,
        definition_revision_id=DEFINITION_REVISION_ID,
        definition_digest=DEFINITION_DIGEST,
    )
    assert read.execution_id == ORIGINAL_RUN

    assertions, evaluator, recording, orchestrator = instrumented_entry(receipt)
    assert execute_instrumented(orchestrator) == (("assertion-1", True),)
    assert evaluator.calls == 1
    assert len(recording.calls) == 1
    assert store.claim_calls == 0 and store.persist_calls == 0


def test_contract_read_registered_case_receipt_returns_isolated_snapshot():
    receipt = _receipt(execution_id=ORIGINAL_RUN)
    store = ProtectedReceiptStore(receipt)
    isolated = Member4AuthorizedExecutionAdapter.read_registered_case_receipt(
        store,
        principal=OWNER,
        execution_id=ORIGINAL_RUN,
        case_id=CASE_ID,
        definition_revision_id=DEFINITION_REVISION_ID,
        definition_digest=DEFINITION_DIGEST,
    )
    isolated.output_result["result"] = "tampered"
    assert store._receipt.output_result["result"] == EXPECTED


def test_contract_downstream_receipt_mutation_rejected_before_persistence():
    receipt = _receipt(execution_id=ORIGINAL_RUN)
    assertions = registered_assertions(ProtectedReceiptStore(receipt))
    evaluator = CountingAssertionEvaluator(assertions._evaluator)
    assertions._evaluator = evaluator
    original_evaluate = assertions._evaluate

    def mutating_evaluate(scope, definition, evaluated_receipt, **kwargs):
        evidence = original_evaluate(scope, definition, evaluated_receipt, **kwargs)
        evaluated_receipt.output_result["result"] = "tampered"
        return evidence

    assertions._evaluate = mutating_evaluate
    recording = RecordingAssertionStore()
    orchestrator = ReliabilityOrchestrator(
        registered_case_source(), assertions=assertions, store=recording
    )
    assert execute_instrumented(orchestrator) is None
    assert evaluator.calls == 1
    assert recording.calls == []
    assert receipt.output_result["result"] == EXPECTED


def test_contract_downstream_evidence_mutation_rejected_before_persistence():
    receipt = _receipt(execution_id=ORIGINAL_RUN)
    assertions = registered_assertions(ProtectedReceiptStore(receipt))
    inner = assertions._evaluator

    class MutatingEvidenceEvaluator:
        def __init__(self):
            self.calls = 0

        def evaluate(self, assertion, evidence):
            self.calls += 1
            result = inner.evaluate(assertion, evidence)
            evidence.output_data["result"] = "tampered"
            return result

    evaluator = MutatingEvidenceEvaluator()
    assertions._evaluator = evaluator
    recording = RecordingAssertionStore()
    orchestrator = ReliabilityOrchestrator(
        registered_case_source(), assertions=assertions, store=recording
    )
    assert execute_instrumented(orchestrator) is None
    assert evaluator.calls == 1
    assert recording.calls == []
    assert receipt.output_result["result"] == EXPECTED


def test_contract_downstream_scope_mutation_rejected_before_persistence():
    scope = SCOPE.model_copy(deep=True)
    receipt = _receipt(execution_id=ORIGINAL_RUN)
    assertions = registered_assertions(ProtectedReceiptStore(receipt))
    inner = assertions._evaluator

    class MutatingScopeEvaluator:
        def __init__(self):
            self.calls = 0

        def evaluate(self, assertion, evidence):
            self.calls += 1
            result = inner.evaluate(assertion, evidence)
            scope.workflow_id = "workflow-other"
            return result

    evaluator = MutatingScopeEvaluator()
    assertions._evaluator = evaluator
    recording = RecordingAssertionStore()
    orchestrator = ReliabilityOrchestrator(
        registered_case_source(scope=scope), assertions=assertions, store=recording
    )
    assert orchestrator.evaluate_case(
        OWNER,
        scope,
        baseline_id=BASELINE_ID,
        baseline_digest=BASELINE_DIGEST,
        case_id=CASE_ID,
        definition_digest=DEFINITION_DIGEST,
        execution_id=ORIGINAL_RUN,
    ) is None
    assert evaluator.calls == 1
    assert recording.calls == []


@pytest.mark.parametrize(
    "overrides",
    [
        {"workflow_id": "workflow-other"},
        {"workflow_revision_id": "revision-other"},
        {"execution_run_id": "other-run"},
    ],
)
def test_contract_complete_original_context_mismatch_rejected_without_side_effects(overrides):
    scope = SCOPE.model_copy(update=overrides)
    receipt = _receipt(execution_id=ORIGINAL_RUN)
    assertions = registered_assertions(ProtectedReceiptStore(receipt))
    evaluator = CountingAssertionEvaluator(assertions._evaluator)
    assertions._evaluator = evaluator
    recording = RecordingAssertionStore()
    orchestrator = ReliabilityOrchestrator(
        registered_case_source(scope=scope), assertions=assertions, store=recording
    )
    assert assertions.evaluate_registered(OWNER, scope, DEFINITION) is None
    assert orchestrator.evaluate_case(
        OWNER,
        scope,
        baseline_id=BASELINE_ID,
        baseline_digest=BASELINE_DIGEST,
        case_id=CASE_ID,
        definition_digest=DEFINITION_DIGEST,
        execution_id=ORIGINAL_RUN,
    ) is None
    assert evaluator.calls == 0
    assert recording.calls == []


def test_contract_registered_reader_exposes_immutable_verified_evidence():
    store = CountingProtectedReceiptStore(_receipt(execution_id=ORIGINAL_RUN))
    reader = RegisteredCaseReceiptReader(
        store,
        case_id=CASE_ID,
        definition_revision_id=DEFINITION_REVISION_ID,
        definition_digest=DEFINITION_DIGEST,
    )
    evidence = reader.read_verified_receipt(
        OWNER, ORIGINAL_RUN,
        definition_revision_id=DEFINITION.reference.definition_revision_id,
    )
    assert isinstance(evidence, VerifiedReceiptEvidence)
    assert (
        evidence.principal_id,
        evidence.execution_id,
        evidence.owner_id,
        evidence.workflow_id,
        evidence.workflow_revision_id,
        evidence.terminal_status,
        evidence.case_id,
        evidence.definition_digest,
    ) == ("owner", ORIGINAL_RUN, "owner", WORKFLOW_ID, REVISION_ID, "SUCCESS", CASE_ID, DEFINITION_DIGEST)
    assert evidence.binding == RegisteredCaseBinding(
        case_id=CASE_ID,
        definition_revision_id=DEFINITION_REVISION_ID,
        definition_digest=DEFINITION_DIGEST,
    )
    assert evidence.provenance is not None and evidence.provenance.case_id == CASE_ID
    assert store.reads == 1

    snapshot = evidence.receipt_snapshot()
    snapshot.output_result["result"] = "tampered"
    assert evidence.receipt_snapshot().output_result["result"] == EXPECTED
    assert store._receipt.output_result["result"] == EXPECTED
    assert evidence.is_intact() is True
    # Existing reader surface is preserved unchanged.
    assert reader.binding == RegisteredCaseBinding(
        case_id=CASE_ID,
        definition_revision_id=DEFINITION_REVISION_ID,
        definition_digest=DEFINITION_DIGEST,
    )
    assert reader.get_authorized_receipt(OWNER, ORIGINAL_RUN).execution_id == ORIGINAL_RUN
    assert reader.get_registered_case_provenance(OWNER, ORIGINAL_RUN).case_id == CASE_ID


def test_contract_m5_reuses_one_verified_registered_evidence_snapshot():
    store = CountingProtectedReceiptStore(_receipt(execution_id=ORIGINAL_RUN))
    assertions = TerminalReceiptAssertions(store, evidence_source="member4_engine")
    evidence = assertions.read_registered_evidence(OWNER, SCOPE, DEFINITION)
    assert store.reads == 1
    result = assertions.evaluate_registered_evidence(OWNER, SCOPE, DEFINITION, evidence)
    assert result is not None and result.passed is True
    assert result.execution_id == ORIGINAL_RUN
    assert store.reads == 1
    # The same verified snapshot cannot be reused for another definition.
    assert assertions.evaluate_registered_evidence(
        OWNER, SCOPE, make_definition("case-2"), evidence
    ) is None
    assert store.reads == 1
    # Nor can it stand in for another execution/scope.
    assert assertions.evaluate_registered_evidence(
        OWNER, SCOPE.model_copy(update={"execution_run_id": "other-run"}), DEFINITION, evidence
    ) is None
    assert store.reads == 1


def test_contract_verified_evidence_cannot_be_constructed_outside_member4_adapter():
    receipt = _receipt(execution_id=ORIGINAL_RUN)
    with pytest.raises(TypeError):
        VerifiedReceiptEvidence(
            principal_id=OWNER.principal_id,
            execution_id=ORIGINAL_RUN,
            owner_id=OWNER.principal_id,
            workflow_id=WORKFLOW_ID,
            workflow_revision_id=REVISION_ID,
            idempotency_key=receipt.idempotency_key,
            input_digest=receipt.input_digest,
            terminal_status="SUCCESS",
            evidence_digest="0" * 64,
            binding=RegisteredCaseBinding(
                case_id=CASE_ID,
                definition_revision_id=DEFINITION_REVISION_ID,
                definition_digest=DEFINITION_DIGEST,
            ),
            _receipt=receipt,
        )


# ---------------------------------------------------------------------------
# L. Definition revision identity extension
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("revision", [None, "", " ", " padded ", "x" * 129, 7])
def test_contract_binding_requires_valid_definition_revision_id(revision):
    with pytest.raises(CaseBindingError):
        RegisteredCaseBinding(
            case_id=CASE_ID,
            definition_revision_id=revision,
            definition_digest=DEFINITION_DIGEST,
        )


def test_contract_definition_revision_propagates_exactly_distinct_from_digest():
    authoritative = "revision-alpha-9f2c"
    assert authoritative not in (CASE_ID, DEFINITION_DIGEST)
    store, runner = RegisteredCaseStore(), Runner()
    result = run_case(
        store=store,
        revisions=RevisionReader(),
        runner=runner,
        context=make_context(definition_revision_id=authoritative),
    )
    key = registered_case_idempotency_key(SCOPE, CASE_ID)
    assert result.definition_revision_id == authoritative
    assert result.definition_digest == DEFINITION_DIGEST
    assert result.receipt.definition_revision_id == authoritative
    assert store.claims[key].definition_revision_id == authoritative
    evidence = Member4AuthorizedExecutionAdapter.read_registered_case_evidence(
        store,
        principal=OWNER,
        execution_id=result.execution_id,
        case_id=CASE_ID,
        definition_revision_id=authoritative,
        definition_digest=DEFINITION_DIGEST,
    )
    assert evidence.definition_revision_id == authoritative
    assert evidence.binding.definition_revision_id == authoritative
    assert evidence.provenance is not None
    assert evidence.provenance.definition_revision_id == authoritative
    assert evidence.provenance.definition_digest == DEFINITION_DIGEST


@pytest.mark.parametrize(
    "context",
    [
        pytest.param({}, id="missing-field"),
        pytest.param({"definition_revision_id": None}, id="none"),
        pytest.param({"definition_revision_id": ""}, id="empty"),
        pytest.param({"definition_revision_id": " padded "}, id="padded"),
        pytest.param({"definition_revision_id": "x" * 129}, id="too-long"),
    ],
)
def test_contract_missing_or_malformed_context_revision_rejected_before_dispatch(context):
    store, runner = RegisteredCaseStore(), Runner()
    lookup = StubLookup(make_context(**context) if context else _missing_revision_context())
    with pytest.raises(ReceiptIntegrityError):
        run_case(
            store=store,
            revisions=RevisionReader(),
            runner=runner,
            lookup=lookup,
        )
    assert lookup.calls == 1
    _assert_no_registered_side_effects(store, runner)


def _missing_revision_context():
    fields = vars(make_context())
    fields.pop("definition_revision_id", None)
    return SimpleNamespace(**fields)


def test_contract_replay_with_conflicting_definition_revision_rejected():
    store, runner = RegisteredCaseStore(), Runner()
    first = run_case(
        store=store,
        revisions=RevisionReader(),
        runner=runner,
        context=make_context(definition_revision_id="revision-first"),
    )
    with pytest.raises(IdempotencyConflict):
        run_case(
            store=store,
            revisions=RevisionReader(),
            runner=runner,
            context=make_context(definition_revision_id="revision-second"),
        )
    assert runner.dispatch_count == 1
    key = registered_case_idempotency_key(SCOPE, CASE_ID)
    assert store.claims[key].definition_revision_id == "revision-first"
    assert store.claims[key].execution_id == first.execution_id


def test_contract_replay_with_same_definition_revision_reuses_execution():
    store, runner = RegisteredCaseStore(), Runner()
    context = make_context(definition_revision_id="revision-exact")
    first = run_case(store=store, revisions=RevisionReader(), runner=runner, context=context)
    second = run_case(store=store, revisions=RevisionReader(), runner=runner, context=context)
    assert second.execution_id == first.execution_id
    assert second.definition_revision_id == "revision-exact"
    assert runner.dispatch_count == 1


@pytest.mark.parametrize(
    "overrides",
    [
        {"definition_revision_id": "revision-other"},
        {"definition_revision_id": None},
    ],
)
def test_contract_claim_revision_mismatch_rejected_before_dispatch(overrides):
    store, runner = RegisteredCaseStore(), Runner()
    store.claim_overrides = overrides
    with pytest.raises(CaseBindingError, match="different registered case"):
        run_case(store=store, revisions=RevisionReader(), runner=runner)
    assert runner.dispatch_count == 0
    assert store.persisted_reports == []


@pytest.mark.parametrize(
    "overrides",
    [
        {"definition_revision_id": "revision-other"},
        {"definition_revision_id": None},
    ],
)
def test_contract_receipt_revision_mismatch_rejected(overrides):
    store, runner = RegisteredCaseStore(), Runner()
    store.receipt_overrides = overrides
    with pytest.raises(CaseBindingError):
        run_case(store=store, revisions=RevisionReader(), runner=runner)
    assert store.claims != {}


def test_contract_authorized_readback_rejects_wrong_revision():
    store, runner = RegisteredCaseStore(), Runner()
    first = run_case(store=store, revisions=RevisionReader(), runner=runner)
    with pytest.raises(CaseBindingError):
        Member4AuthorizedExecutionAdapter.read_registered_case_receipt(
            store,
            principal=OWNER,
            execution_id=first.execution_id,
            case_id=CASE_ID,
            definition_revision_id="revision-other",
            definition_digest=DEFINITION_DIGEST,
        )
    wrong_reader = RegisteredCaseReceiptReader(
        store,
        case_id=CASE_ID,
        definition_revision_id="revision-other",
        definition_digest=DEFINITION_DIGEST,
    )
    with pytest.raises(CaseBindingError):
        wrong_reader.get_authorized_receipt(OWNER, first.execution_id)
    with pytest.raises(CaseBindingError):
        wrong_reader.read_verified_receipt(OWNER, first.execution_id)
    reader = RegisteredCaseReceiptReader(
        store,
        case_id=CASE_ID,
        definition_revision_id=DEFINITION_REVISION_ID,
        definition_digest=DEFINITION_DIGEST,
    )
    with pytest.raises(CaseBindingError):
        reader.read_verified_receipt(
            OWNER, first.execution_id, definition_revision_id="revision-other"
        )


def test_contract_provenance_revision_mismatch_rejected():
    receipt = _receipt(execution_id=ORIGINAL_RUN)
    store = ProvenanceStore(receipt, definition_revision_id="revision-other")
    assertions = registered_assertions(store)
    evaluator = CountingAssertionEvaluator(assertions._evaluator)
    assertions._evaluator = evaluator
    assert assertions.evaluate_registered(OWNER, SCOPE, DEFINITION) is None
    assert evaluator.calls == 0
    with pytest.raises(CaseBindingError):
        Member4AuthorizedExecutionAdapter.read_registered_case_receipt(
            store,
            principal=OWNER,
            execution_id=ORIGINAL_RUN,
            case_id=CASE_ID,
            definition_revision_id=DEFINITION_REVISION_ID,
            definition_digest=DEFINITION_DIGEST,
        )


def test_contract_m5_registered_evidence_exposes_and_checks_revision():
    store = CountingProtectedReceiptStore(_receipt(execution_id=ORIGINAL_RUN))
    assertions = TerminalReceiptAssertions(store, evidence_source="member4_engine")
    evidence = assertions.read_registered_evidence(OWNER, SCOPE, DEFINITION)
    assert evidence.definition_revision_id == DEFINITION_REVISION_ID
    assert evidence.provenance.definition_revision_id == DEFINITION_REVISION_ID
    other_definition = replace(
        DEFINITION,
        reference=BaselineTest(
            test_id=CASE_ID, definition_revision_id="revision-other"
        ),
    )
    assert assertions.evaluate_registered_evidence(
        OWNER, SCOPE, other_definition, evidence
    ) is None
    with pytest.raises(CaseBindingError):
        assertions.read_registered_evidence(OWNER, SCOPE, other_definition)


def test_contract_verified_evidence_exposes_verified_revision_only():
    store = CountingProtectedReceiptStore(_receipt(execution_id=ORIGINAL_RUN))
    reader = RegisteredCaseReceiptReader(
        store,
        case_id=CASE_ID,
        definition_revision_id=DEFINITION_REVISION_ID,
        definition_digest=DEFINITION_DIGEST,
    )
    evidence = reader.read_verified_receipt(OWNER, ORIGINAL_RUN)
    assert evidence.definition_revision_id == DEFINITION_REVISION_ID
    assert evidence.binding.definition_revision_id == DEFINITION_REVISION_ID
    assert evidence.provenance.definition_revision_id == DEFINITION_REVISION_ID
    with pytest.raises(AttributeError):
        evidence.definition_revision_id = "revision-other"
    # Caller-supplied revision cannot override the verified receipt identity.
    with pytest.raises(CaseBindingError):
        Member4AuthorizedExecutionAdapter.read_registered_case_evidence(
            store,
            principal=OWNER,
            execution_id=ORIGINAL_RUN,
            case_id=CASE_ID,
            definition_revision_id="revision-other",
            definition_digest=DEFINITION_DIGEST,
        )

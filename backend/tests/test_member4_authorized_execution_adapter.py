import asyncio
import copy
import threading
import uuid
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest

from app.services.member4_execution_adapter import (
    ClaimState,
    ExecutionClaim,
    IdempotencyConflict,
    InvalidExecutionInput,
    Member4AuthorizedExecutionAdapter,
    ReceiptIntegrityError,
    ReceiptUnavailable,
    WorkflowRevisionUnavailable,
)


@dataclass(frozen=True)
class Principal:
    principal_id: str
    is_authenticated: bool = True


@dataclass(frozen=True)
class Revision:
    id: str
    workflow_id: str
    snapshot: dict[str, Any]


@dataclass(frozen=True)
class RunnerReport:
    execution_id: str
    workflow_id: str
    workflow_revision_id: str | None
    status: str
    result: dict[str, Any] | None
    error_message: str | None
    error_code: str | None
    failed_node_id: str | None
    node_logs: list[dict[str, Any]]
    metrics: dict[str, Any]


class RevisionReader:
    def __init__(self, owner_id: str = "alice", revision_id: str = "rev-1") -> None:
        self.owner_id = owner_id
        self.revision = Revision(
            id=revision_id,
            workflow_id="workflow-1",
            snapshot={
                "id": "workflow-1",
                "name": "Workflow 1",
                "nodes": [
                    {
                        "id": "input",
                        "type": "Input",
                        "name": "Input",
                        "position": {"x": 0, "y": 0},
                        "config": {},
                    }
                ],
                "edges": [],
            },
        )
        self.calls = 0

    def get_authorized_revision(self, principal, workflow_id, revision_id):
        self.calls += 1
        if principal.is_authenticated is not True or principal.principal_id != self.owner_id:
            raise PermissionError("Workflow access denied.")
        if workflow_id != self.revision.workflow_id or revision_id != self.revision.id:
            return None
        return self.revision


class ReceiptStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._claims: dict[str, ExecutionClaim] = {}
        self._receipts: dict[str, Any] = {}
        self.persisted_reports: list[RunnerReport] = []
        self.read_count = 0
        self.hide_after_persist = False
        self.corrupt_output_after_persist = False

    def claim(
        self,
        *,
        owner_id,
        workflow_id,
        workflow_revision_id,
        idempotency_key,
        input_digest,
    ):
        requested = (owner_id, workflow_id, workflow_revision_id, idempotency_key, input_digest)
        with self._lock:
            current = self._claims.get(idempotency_key)
            if current is not None:
                existing = (
                    current.owner_id,
                    current.workflow_id,
                    current.workflow_revision_id,
                    current.idempotency_key,
                    current.input_digest,
                )
                if requested != existing:
                    return ExecutionClaim(
                        ClaimState.CONFLICT,
                        current.execution_id,
                        current.owner_id,
                        current.workflow_id,
                        current.workflow_revision_id,
                        current.idempotency_key,
                        current.input_digest,
                    )
                state = ClaimState.COMPLETED if current.state is ClaimState.COMPLETED else ClaimState.IN_PROGRESS
                return ExecutionClaim(
                    state,
                    current.execution_id,
                    current.owner_id,
                    current.workflow_id,
                    current.workflow_revision_id,
                    current.idempotency_key,
                    current.input_digest,
                )

            claim = ExecutionClaim(
                ClaimState.CLAIMED,
                str(uuid.uuid4()),
                owner_id,
                workflow_id,
                workflow_revision_id,
                idempotency_key,
                input_digest,
            )
            self._claims[idempotency_key] = claim
            return claim

    def persist_terminal(self, claim, report):
        with self._lock:
            self.persisted_reports.append(report)
            self._claims[claim.idempotency_key] = ExecutionClaim(
                ClaimState.COMPLETED,
                claim.execution_id,
                claim.owner_id,
                claim.workflow_id,
                claim.workflow_revision_id,
                claim.idempotency_key,
                claim.input_digest,
            )
            self._receipts[claim.execution_id] = SimpleNamespace(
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
            )
            if self.corrupt_output_after_persist:
                self._receipts[claim.execution_id].output_result = {"fabricated": True}

    def get_authorized_receipt(self, principal, execution_id):
        self.read_count += 1
        receipt = self._receipts.get(execution_id)
        if receipt is None or self.hide_after_persist:
            return None
        if principal.principal_id != receipt.owner_id:
            raise PermissionError("Execution receipt access denied.")
        return receipt


class Runner:
    def __init__(self, *, report_overrides: dict[str, Any] | None = None) -> None:
        self.report_overrides = report_overrides or {}
        self.calls: list[tuple[dict[str, Any], dict[str, Any], str, str]] = []

    async def execute(self, workflow, inputs, execution_id, workflow_revision_id):
        self.calls.append((copy.deepcopy(workflow), copy.deepcopy(inputs), execution_id, workflow_revision_id))
        await asyncio.sleep(0.01)
        values = {
            "execution_id": execution_id,
            "workflow_id": workflow["id"],
            "workflow_revision_id": workflow_revision_id,
            "status": "SUCCESS",
            "result": {"actual": inputs.get("value")},
            "error_message": None,
            "error_code": None,
            "failed_node_id": None,
            "node_logs": [{"node_id": "input", "status": "SUCCESS"}],
            "metrics": {"nodes_executed": 1},
        }
        values.update(self.report_overrides)
        if values["status"] == "FAILED" and "error_message" not in self.report_overrides:
            values["error_message"] = "A sanitized execution failure."
            values["error_code"] = "INPUT_VALIDATION_ERROR"
            values["failed_node_id"] = "input"
        return RunnerReport(**values)


def build_adapter(
    *,
    report_overrides=None,
    reader=None,
    store=None,
):
    reader = reader or RevisionReader()
    store = store or ReceiptStore()
    runner = Runner(report_overrides=report_overrides)
    adapter = Member4AuthorizedExecutionAdapter(
        revisions=reader,
        receipts=store,
        runner=runner,
    )
    return adapter, reader, store, runner


def execute(adapter, *, principal=None, revision_id="rev-1", idempotency_key="key-1", inputs=None):
    return asyncio.run(
        adapter.execute(
            principal=principal or Principal("alice"),
            workflow_id="workflow-1",
            workflow_revision_id=revision_id,
            idempotency_key=idempotency_key,
            inputs=inputs if inputs is not None else {"value": "actual"},
        )
    )


def test_dispatches_exact_authorized_revision_and_reads_persisted_receipt():
    adapter, reader, store, runner = build_adapter()

    result = execute(adapter)

    assert result.status == "SUCCESS"
    assert result.execution_id == store.persisted_reports[0].execution_id
    assert result.receipt.output_result == {"actual": "actual"}
    assert result.receipt.node_logs == [{"node_id": "input", "status": "SUCCESS"}]
    assert result.receipt.metrics == {"nodes_executed": 1}
    assert runner.calls[0][0] == reader.revision.snapshot
    assert runner.calls[0][2] == result.execution_id
    assert runner.calls[0][3] == "rev-1"
    assert store.read_count == 1


def test_identical_retry_replays_receipt_without_dispatching_again():
    adapter, _, store, runner = build_adapter()
    first = execute(adapter, inputs={"value": 7, "other": False})
    replay = execute(adapter, inputs={"other": False, "value": 7})

    assert replay.execution_id == first.execution_id
    assert replay.receipt.output_result == first.receipt.output_result
    assert len(runner.calls) == 1
    assert len(store.persisted_reports) == 1


def test_concurrent_duplicate_requests_dispatch_once():
    adapter, _, _, runner = build_adapter()

    async def run_both():
        return await asyncio.gather(
            adapter.execute(
                principal=Principal("alice"),
                workflow_id="workflow-1",
                workflow_revision_id="rev-1",
                idempotency_key="same-key",
                inputs={"value": "same"},
            ),
            adapter.execute(
                principal=Principal("alice"),
                workflow_id="workflow-1",
                workflow_revision_id="rev-1",
                idempotency_key="same-key",
                inputs={"value": "same"},
            ),
        )

    first, second = asyncio.run(run_both())

    assert len(runner.calls) == 1
    assert first.execution_id == second.execution_id
    assert {first.status, second.status} == {"RUNNING", "SUCCESS"}


def test_idempotency_key_reuse_with_changed_input_is_rejected():
    adapter, _, _, runner = build_adapter()
    execute(adapter, inputs={"value": "first"})

    with pytest.raises(IdempotencyConflict):
        execute(adapter, inputs={"value": "changed"})

    assert len(runner.calls) == 1


def test_idempotency_key_reuse_with_changed_owner_or_revision_is_rejected():
    adapter, _, store, _ = build_adapter()
    execute(adapter)

    other_owner = build_adapter(
        reader=RevisionReader(owner_id="bob"),
        store=store,
    )[0]
    other_revision = build_adapter(
        reader=RevisionReader(revision_id="rev-2"),
        store=store,
    )[0]

    with pytest.raises(IdempotencyConflict):
        execute(other_owner, principal=Principal("bob"))
    with pytest.raises(IdempotencyConflict):
        execute(other_revision, revision_id="rev-2")


def test_unauthenticated_or_unowned_requests_are_rejected_before_claim():
    adapter, reader, store, runner = build_adapter()

    with pytest.raises(PermissionError):
        execute(adapter, principal=Principal("alice", is_authenticated=False))
    with pytest.raises(PermissionError):
        execute(adapter, principal=Principal("bob"))

    assert reader.calls == 1
    assert not store.persisted_reports
    assert not runner.calls


def test_missing_revision_and_non_json_inputs_fail_before_claim():
    adapter, reader, store, runner = build_adapter()

    with pytest.raises(WorkflowRevisionUnavailable):
        execute(adapter, revision_id="missing")
    with pytest.raises(InvalidExecutionInput):
        execute(adapter, inputs={"value": float("nan")})

    assert not store.persisted_reports
    assert not runner.calls
    assert reader.calls == 2


@pytest.mark.parametrize(
    "overrides",
    [
        {"execution_id": "other-run"},
        {"workflow_id": "other-workflow"},
        {"workflow_revision_id": "other-revision"},
    ],
)
def test_runner_identity_mismatch_is_not_persisted_or_returned(overrides):
    adapter, _, store, runner = build_adapter(report_overrides=overrides)

    with pytest.raises(ReceiptIntegrityError):
        execute(adapter)

    assert len(runner.calls) == 1
    assert not store.persisted_reports


@pytest.mark.parametrize(
    "overrides",
    [
        {"status": "RUNNING"},
        {"node_logs": "malformed"},
        {"metrics": []},
    ],
)
def test_nonterminal_or_malformed_runner_result_is_not_persisted(overrides):
    adapter, _, store, runner = build_adapter(report_overrides=overrides)

    with pytest.raises(ReceiptIntegrityError):
        execute(adapter)

    assert len(runner.calls) == 1
    assert not store.persisted_reports


def test_failed_report_persists_actual_failure_scope_and_evidence():
    adapter, _, store, _ = build_adapter(report_overrides={"status": "FAILED"})

    result = execute(adapter)

    assert result.receipt.status == "FAILED"
    assert result.receipt.workflow_id == "workflow-1"
    assert result.receipt.workflow_revision_id == "rev-1"
    assert result.receipt.execution_id == result.execution_id
    assert result.receipt.failed_node_id == "input"
    assert result.receipt.error_code == "INPUT_VALIDATION_ERROR"
    assert result.receipt.error_message == "A sanitized execution failure."
    assert store.persisted_reports[0].result == {"actual": "actual"}


def test_receipt_readback_is_owner_authorized():
    adapter, _, _, _ = build_adapter()
    result = execute(adapter)

    with pytest.raises(PermissionError):
        adapter.get_receipt(principal=Principal("bob"), execution_id=result.execution_id)


def test_missing_persisted_receipt_is_an_explicit_failure():
    adapter, _, store, _ = build_adapter()
    store.hide_after_persist = True

    with pytest.raises(ReceiptUnavailable):
        execute(adapter)


def test_readback_must_preserve_actual_output_and_failure_fields():
    adapter, _, store, _ = build_adapter(report_overrides={"status": "FAILED"})
    store.corrupt_output_after_persist = True

    with pytest.raises(ReceiptIntegrityError):
        execute(adapter)


@pytest.mark.parametrize(
    ("revisions", "receipts", "runner"),
    [
        (None, ReceiptStore(), Runner()),
        (RevisionReader(), None, Runner()),
        (RevisionReader(), ReceiptStore(), None),
        (object(), ReceiptStore(), Runner()),
        (RevisionReader(), object(), Runner()),
        (RevisionReader(), ReceiptStore(), object()),
    ],
)
def test_missing_host_service_bindings_are_rejected_at_construction(revisions, receipts, runner):
    with pytest.raises(TypeError):
        Member4AuthorizedExecutionAdapter(revisions=revisions, receipts=receipts, runner=runner)


def test_missing_principal_fails_before_revision_lookup_or_dispatch():
    adapter, reader, store, runner = build_adapter()

    with pytest.raises(PermissionError):
        asyncio.run(
            adapter.execute(
                principal=None,
                workflow_id="workflow-1",
                workflow_revision_id="rev-1",
                idempotency_key="key-1",
                inputs={"value": "actual"},
            )
        )

    assert reader.calls == 0
    assert not store.persisted_reports
    assert not runner.calls


@pytest.mark.parametrize(
    "snapshot",
    [
        {},
        {"id": "workflow-1", "name": "Workflow 1", "nodes": [], "edges": []},
        {
            "id": "workflow-1",
            "nodes": [
                {"id": "node-1", "type": "Input", "name": "Input", "position": {"x": 0, "y": 0}, "config": {}},
            ],
            "edges": [],
        },
        {
            "id": "workflow-1",
            "name": "Workflow 1",
            "nodes": [
                {"id": "node-1", "type": "Input", "name": "Input", "position": {"x": 0, "y": 0}, "config": {}},
            ],
            "edges": [{"id": "edge-1", "source": "missing", "target": "node-1"}],
        },
        {
            "id": "workflow-1",
            "name": "Workflow 1",
            "nodes": [
                {"id": "duplicate", "type": "Input", "name": "Input", "position": {"x": 0, "y": 0}, "config": {}},
                {"id": "duplicate", "type": "Output", "name": "Output", "position": {"x": 1, "y": 1}, "config": {}},
            ],
            "edges": [],
        },
        {
            "id": "other-workflow",
            "name": "Workflow 1",
            "nodes": [
                {"id": "input", "type": "Input", "name": "Input", "position": {"x": 0, "y": 0}, "config": {}},
            ],
            "edges": [],
        },
        {
            "id": "workflow-1",
            "name": "Workflow 1",
            "workflow_revision_id": "other-revision",
            "nodes": [
                {"id": "input", "type": "Input", "name": "Input", "position": {"x": 0, "y": 0}, "config": {}},
            ],
            "edges": [],
        },
    ],
)
def test_invalid_immutable_snapshot_fails_before_claim_or_dispatch(snapshot):
    reader = RevisionReader()
    reader.revision = Revision("rev-1", "workflow-1", snapshot)
    adapter, _, store, runner = build_adapter(reader=reader)

    with pytest.raises(WorkflowRevisionUnavailable):
        execute(adapter)

    assert not store.persisted_reports
    assert not runner.calls


def test_claim_failure_or_invalid_claim_never_dispatches_runner():
    adapter, _, _, runner = build_adapter()
    adapter._receipts.claim = lambda **_: (_ for _ in ()).throw(RuntimeError("store unavailable"))

    with pytest.raises(RuntimeError, match="store unavailable"):
        execute(adapter)

    assert not runner.calls


def test_invalid_claim_shape_never_dispatches_runner():
    adapter, _, _, runner = build_adapter()
    adapter._receipts.claim = lambda **_: None

    with pytest.raises(ReceiptIntegrityError):
        execute(adapter)

    assert not runner.calls


def test_persistence_failure_does_not_report_execution_success():
    adapter, _, store, runner = build_adapter()
    store.persist_terminal = lambda *_: (_ for _ in ()).throw(RuntimeError("persistence unavailable"))

    with pytest.raises(RuntimeError, match="persistence unavailable"):
        execute(adapter)

    assert len(runner.calls) == 1
    assert not store.persisted_reports


def test_authorized_readback_failure_does_not_report_execution_success():
    adapter, _, store, runner = build_adapter()
    store.get_authorized_receipt = lambda *_: (_ for _ in ()).throw(PermissionError("readback denied"))

    with pytest.raises(PermissionError, match="readback denied"):
        execute(adapter)

    assert len(runner.calls) == 1

"""M4 orchestration boundary for host-authorized immutable workflow execution."""

from __future__ import annotations

import copy
import hashlib
import json
import math
from dataclasses import dataclass
from enum import Enum
from typing import Any, Mapping, Protocol

from pydantic import ValidationError

from app.schemas.canonical_workflow import WorkflowEdgeSchema, WorkflowNodeSchema


class ExecutionIntegrationError(RuntimeError):
    """The host execution contracts could not be satisfied safely."""


class InvalidExecutionInput(ExecutionIntegrationError):
    pass


class WorkflowRevisionUnavailable(ExecutionIntegrationError):
    pass


class IdempotencyConflict(ExecutionIntegrationError):
    pass


class ReceiptIntegrityError(ExecutionIntegrationError):
    pass


class ReceiptUnavailable(ExecutionIntegrationError):
    pass


class HostPrincipal(Protocol):
    """Principal supplied by the host authentication dependency."""

    principal_id: str
    is_authenticated: bool


class ImmutableWorkflowRevision(Protocol):
    id: str
    workflow_id: str
    snapshot: Mapping[str, Any]


class AuthorizedRevisionReader(Protocol):
    """M1-owned adapter must authorize and resolve this exact immutable revision."""

    def get_authorized_revision(
        self,
        principal: HostPrincipal,
        workflow_id: str,
        revision_id: str,
    ) -> ImmutableWorkflowRevision | None: ...


class ClaimState(str, Enum):
    CLAIMED = "claimed"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    CONFLICT = "conflict"


@dataclass(frozen=True)
class ExecutionClaim:
    """Result of the durable, atomic idempotency operation."""

    state: ClaimState
    execution_id: str
    owner_id: str
    workflow_id: str
    workflow_revision_id: str
    idempotency_key: str
    input_digest: str


class RunnerReport(Protocol):
    execution_id: str
    workflow_id: str
    workflow_revision_id: str | None
    status: Any
    result: Any
    error_message: str | None
    error_code: str | None
    failed_node_id: str | None
    node_logs: Any
    metrics: Any


class ExecutionRunner(Protocol):
    async def execute(
        self,
        workflow: dict[str, Any],
        inputs: dict[str, Any],
        execution_id: str,
        workflow_revision_id: str,
    ) -> RunnerReport: ...


class PersistedExecutionReceipt(Protocol):
    execution_id: str
    owner_id: str
    workflow_id: str
    workflow_revision_id: str
    idempotency_key: str
    input_digest: str
    status: Any
    output_result: Any
    error_message: str | None
    error_code: str | None
    failed_node_id: str | None
    node_logs: Any
    metrics: Any


class AuthorizedReceiptReader(Protocol):
    """Owner-authorized terminal receipt reads without execution or writes."""

    def get_authorized_receipt(
        self,
        principal: HostPrincipal,
        execution_id: str,
    ) -> PersistedExecutionReceipt | None: ...


class ExecutionReceiptStore(AuthorizedReceiptReader, Protocol):
    """M4 adapter over the host's existing durable execution store.

    Implementations must make `claim` atomic across workers and persist/read
    receipts in the same store used by the host. This interface is not a DB.
    """

    def claim(
        self,
        *,
        owner_id: str,
        workflow_id: str,
        workflow_revision_id: str,
        idempotency_key: str,
        input_digest: str,
    ) -> ExecutionClaim: ...

    def persist_terminal(
        self,
        claim: ExecutionClaim,
        report: RunnerReport,
    ) -> None: ...


@dataclass(frozen=True)
class AuthorizedExecution:
    execution_id: str
    status: str
    receipt: PersistedExecutionReceipt | None


_TERMINAL_STATUSES = frozenset({"SUCCESS", "FAILED", "REJECTED", "CANCELLED"})

_MISSING_TRUST = object()


def _validate_json_value(value: Any, path: str = "inputs") -> None:
    if value is None or type(value) in (str, bool, int):
        return
    if type(value) is float:
        if math.isfinite(value):
            return
        raise InvalidExecutionInput(f"{path} contains a non-finite number.")
    if type(value) is list:
        for index, item in enumerate(value):
            _validate_json_value(item, f"{path}[{index}]")
        return
    if type(value) is dict:
        for key, item in value.items():
            if type(key) is not str:
                raise InvalidExecutionInput(f"{path} contains a non-string object key.")
            _validate_json_value(item, f"{path}.{key}")
        return
    raise InvalidExecutionInput(f"{path} contains a non-JSON value.")


def _input_digest(inputs: Mapping[str, Any]) -> str:
    """Canonical input digest — the single agreed algorithm.

    Deliberately identical to Member 1's ``compute_input_digest``
    (``app.services.workflow_service``) and Member 6's ``fingerprint``
    canonicalization (``app.services.repair.graph_policy``): sorted keys,
    compact separators, ``ensure_ascii`` default (True), ``allow_nan=False``.
    Inputs are strictly validated as JSON above, so M1's ``default=str``
    fallback never triggers. One algorithm, verified end-to-end by the
    binding against the *stored* claim digest (fail-closed on mismatch).
    """
    if not isinstance(inputs, Mapping):
        raise InvalidExecutionInput("Execution inputs must be a JSON object.")
    try:
        normalized = dict(inputs)
        _validate_json_value(normalized)
        canonical = json.dumps(
            normalized,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError, RecursionError) as exc:
        raise InvalidExecutionInput("Execution inputs are not valid canonical JSON.") from exc
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _status_value(value: Any) -> str:
    status = getattr(value, "value", value)
    if not isinstance(status, str):
        raise ReceiptIntegrityError("Execution status is not a recognized string.")
    return status


def _evidence_value(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        return _evidence_value(model_dump(mode="json"))
    if isinstance(value, Mapping):
        return {key: _evidence_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_evidence_value(item) for item in value]
    return value


class Member4AuthorizedExecutionAdapter:
    """Validate host authorization and exact revision before M4 runner dispatch.

    Authentication, revision lookup, atomic claims, and receipt persistence are
    supplied by host-owned interfaces. Missing adapters fail by construction;
    this class does not create identity, revision, or storage implementations.
    """

    def __init__(
        self,
        *,
        revisions: AuthorizedRevisionReader,
        receipts: ExecutionReceiptStore,
        runner: ExecutionRunner,
    ) -> None:
        if not callable(getattr(revisions, "get_authorized_revision", None)):
            raise TypeError("An authorized immutable revision reader is required.")
        if not all(
            callable(getattr(receipts, method, None))
            for method in ("claim", "persist_terminal", "get_authorized_receipt")
        ):
            raise TypeError("A durable execution receipt store is required.")
        if not callable(getattr(runner, "execute", None)):
            raise TypeError("An execution runner is required.")
        self._revisions = revisions
        self._receipts = receipts
        self._runner = runner

    async def execute(
        self,
        *,
        principal: HostPrincipal,
        workflow_id: str,
        workflow_revision_id: str,
        idempotency_key: str,
        inputs: Mapping[str, Any],
    ) -> AuthorizedExecution:
        subject_id = self._subject_id(principal)
        if not self._valid_identifier(workflow_id) or not self._valid_identifier(workflow_revision_id):
            raise WorkflowRevisionUnavailable("A workflow ID and immutable revision ID are required.")
        if (
            not isinstance(idempotency_key, str)
            or not idempotency_key
            or idempotency_key != idempotency_key.strip()
            or len(idempotency_key) > 100
        ):
            raise InvalidExecutionInput("A non-empty idempotency key of at most 100 characters is required.")

        revision = self._revisions.get_authorized_revision(
            principal, workflow_id, workflow_revision_id
        )
        if (
            revision is None
            or revision.workflow_id != workflow_id
            or revision.id != workflow_revision_id
            or not isinstance(revision.snapshot, Mapping)
            or not revision.snapshot
        ):
            raise WorkflowRevisionUnavailable("The authorized immutable workflow revision is unavailable.")

        input_digest = _input_digest(inputs)
        workflow_snapshot = copy.deepcopy(dict(revision.snapshot))
        snapshot_workflow_id = workflow_snapshot.get("id")
        metadata = workflow_snapshot.get("metadata")
        if not snapshot_workflow_id and isinstance(metadata, Mapping):
            snapshot_workflow_id = metadata.get("id")
        if snapshot_workflow_id != workflow_id:
            raise WorkflowRevisionUnavailable("The stored snapshot does not match its workflow identity.")
        if not isinstance(workflow_snapshot.get("name"), str) or not workflow_snapshot["name"].strip():
            raise WorkflowRevisionUnavailable("The stored snapshot has no valid workflow name.")
        nodes = workflow_snapshot.get("nodes")
        edges = workflow_snapshot.get("edges")
        if not isinstance(nodes, list) or not nodes or not isinstance(edges, list):
            raise WorkflowRevisionUnavailable("The stored snapshot has no valid workflow graph.")
        node_ids = []
        for node in nodes:
            if not isinstance(node, Mapping):
                raise WorkflowRevisionUnavailable("The stored snapshot contains an invalid node.")
            try:
                validated_node = WorkflowNodeSchema.model_validate(node)
            except ValidationError:
                raise WorkflowRevisionUnavailable("The stored snapshot contains an invalid node.") from None
            node_ids.append(validated_node.id)
        if (
            any(not self._valid_identifier(node_id) for node_id in node_ids)
            or len(set(node_ids)) != len(node_ids)
        ):
            raise WorkflowRevisionUnavailable("The stored snapshot contains invalid node identities.")
        edge_ids: set[str] = set()
        for edge in edges:
            if not isinstance(edge, Mapping):
                raise WorkflowRevisionUnavailable("The stored snapshot contains an invalid edge.")
            try:
                validated_edge = WorkflowEdgeSchema.model_validate(edge)
            except ValidationError:
                raise WorkflowRevisionUnavailable("The stored snapshot contains an invalid edge.") from None
            edge_id, source, target = validated_edge.id, validated_edge.source, validated_edge.target
            if (
                not self._valid_identifier(edge_id)
                or edge_id in edge_ids
                or source not in node_ids
                or target not in node_ids
            ):
                raise WorkflowRevisionUnavailable("The stored snapshot contains invalid edge identities.")
            edge_ids.add(edge_id)
        for key in ("revision_id", "workflow_revision_id"):
            stored_revision_id = workflow_snapshot.get(key)
            if stored_revision_id is not None and stored_revision_id != workflow_revision_id:
                raise WorkflowRevisionUnavailable("The stored snapshot revision identity does not match.")

        claim = self._receipts.claim(
            owner_id=subject_id,
            workflow_id=workflow_id,
            workflow_revision_id=workflow_revision_id,
            idempotency_key=idempotency_key,
            input_digest=input_digest,
        )
        self._validate_claim(
            claim,
            owner_id=subject_id,
            workflow_id=workflow_id,
            workflow_revision_id=workflow_revision_id,
            idempotency_key=idempotency_key,
            input_digest=input_digest,
        )
        if claim.state is ClaimState.CONFLICT:
            raise IdempotencyConflict("The idempotency key is already bound to a different request.")
        if claim.state is ClaimState.IN_PROGRESS:
            return AuthorizedExecution(claim.execution_id, "RUNNING", None)
        if claim.state is ClaimState.COMPLETED:
            receipt = self._read_receipt(principal, claim)
            return AuthorizedExecution(claim.execution_id, _status_value(receipt.status), receipt)
        if claim.state is not ClaimState.CLAIMED:
            raise ReceiptIntegrityError("The durable execution claim returned an unsupported state.")

        report = await self._runner.execute(
            workflow_snapshot,
            copy.deepcopy(dict(inputs)),
            claim.execution_id,
            workflow_revision_id,
        )
        self._validate_report(
            report,
            execution_id=claim.execution_id,
            workflow_id=workflow_id,
            workflow_revision_id=workflow_revision_id,
        )
        self._receipts.persist_terminal(claim, report)
        receipt = self._read_receipt(principal, claim, expected_report=report)
        return AuthorizedExecution(claim.execution_id, _status_value(receipt.status), receipt)

    def _read_receipt(
        self,
        principal: HostPrincipal,
        claim: ExecutionClaim,
        expected_report: RunnerReport | None = None,
    ) -> PersistedExecutionReceipt:
        receipt = self.get_receipt(principal=principal, execution_id=claim.execution_id)
        fields = (
            ("execution_id", claim.execution_id),
            ("owner_id", claim.owner_id),
            ("workflow_id", claim.workflow_id),
            ("workflow_revision_id", claim.workflow_revision_id),
            ("idempotency_key", claim.idempotency_key),
            ("input_digest", claim.input_digest),
        )
        if any(getattr(receipt, name, None) != expected for name, expected in fields):
            raise ReceiptIntegrityError("The persisted receipt does not match the authorized execution claim.")
        if expected_report is not None:
            expected_evidence = {
                "status": _status_value(expected_report.status),
                "output_result": expected_report.result,
                "error_message": expected_report.error_message,
                "error_code": expected_report.error_code,
                "failed_node_id": expected_report.failed_node_id,
                "node_logs": expected_report.node_logs,
                "metrics": expected_report.metrics,
            }
            if any(
                _evidence_value(getattr(receipt, name, None)) != _evidence_value(expected)
                for name, expected in expected_evidence.items()
            ):
                raise ReceiptIntegrityError("The stored receipt did not preserve the actual runner evidence.")
        return receipt

    def get_receipt(
        self,
        *,
        principal: HostPrincipal,
        execution_id: str,
    ) -> PersistedExecutionReceipt:
        """Read a terminal receipt through the store's owner-authorized lookup."""
        return self.read_terminal_receipt(self._receipts, principal=principal, execution_id=execution_id)

    @staticmethod
    def read_terminal_receipt(
        reader: AuthorizedReceiptReader,
        *,
        principal: HostPrincipal,
        execution_id: str,
    ) -> PersistedExecutionReceipt:
        """Apply the same receipt checks for read-only reliability consumers."""
        Member4AuthorizedExecutionAdapter._subject_id(principal)
        if not Member4AuthorizedExecutionAdapter._valid_identifier(execution_id):
            raise ReceiptUnavailable("The requested execution receipt is unavailable.")
        receipt = reader.get_authorized_receipt(principal, execution_id)
        if receipt is None:
            raise ReceiptUnavailable("The requested execution receipt is unavailable.")
        # Trust gate: a receipt explicitly marked untrusted (is_trusted is
        # present and not exactly True) is never valid terminal evidence,
        # regardless of status. Receipts from readers predating trust
        # metadata carry no attribute and remain accepted here; fail-closed
        # rejection of missing metadata is enforced at the persistence
        # binding layer once Member 1's is_trusted column is accepted.
        _trust = getattr(receipt, "is_trusted", _MISSING_TRUST)
        if _trust is not _MISSING_TRUST and _trust is not True:
            raise ReceiptIntegrityError(
                "The authorized receipt is not trusted terminal evidence."
            )
        if (
            receipt.execution_id != execution_id
            or receipt.owner_id != principal.principal_id
            or not Member4AuthorizedExecutionAdapter._valid_identifier(receipt.workflow_id)
            or not Member4AuthorizedExecutionAdapter._valid_identifier(receipt.workflow_revision_id)
            or not Member4AuthorizedExecutionAdapter._valid_identifier(receipt.idempotency_key)
            or len(receipt.idempotency_key) > 100
            or not Member4AuthorizedExecutionAdapter._valid_digest(receipt.input_digest)
        ):
            raise ReceiptIntegrityError("The authorized receipt has invalid identity or scope.")
        if _status_value(receipt.status) not in _TERMINAL_STATUSES:
            raise ReceiptIntegrityError("Only a terminal execution receipt can be returned.")
        if receipt.output_result is None and receipt.node_logs is None:
            raise ReceiptIntegrityError("The persisted receipt contains no execution evidence.")
        if receipt.metrics is None:
            raise ReceiptIntegrityError("The persisted receipt is missing execution metrics.")
        return receipt

    @staticmethod
    def _subject_id(principal: HostPrincipal) -> str:
        subject_id = getattr(principal, "principal_id", None)
        if (
            getattr(principal, "is_authenticated", False) is not True
            or not isinstance(subject_id, str)
            or not subject_id
            or subject_id != subject_id.strip()
        ):
            raise PermissionError("A verified host principal is required.")
        return subject_id

    @staticmethod
    def _validate_claim(
        claim: ExecutionClaim,
        *,
        owner_id: str,
        workflow_id: str,
        workflow_revision_id: str,
        idempotency_key: str,
        input_digest: str,
    ) -> None:
        if not isinstance(claim, ExecutionClaim):
            raise ReceiptIntegrityError("The durable execution store returned an invalid claim.")
        if claim.state is ClaimState.CONFLICT:
            return
        fields = (
            ("owner_id", owner_id),
            ("workflow_id", workflow_id),
            ("workflow_revision_id", workflow_revision_id),
            ("idempotency_key", idempotency_key),
            ("input_digest", input_digest),
        )
        if any(getattr(claim, name) != expected for name, expected in fields):
            raise ReceiptIntegrityError("The durable execution claim is bound to different request data.")
        if not Member4AuthorizedExecutionAdapter._valid_identifier(claim.execution_id):
            raise ReceiptIntegrityError("The durable execution claim has no server-issued run ID.")

    @staticmethod
    def _validate_report(
        report: RunnerReport,
        *,
        execution_id: str,
        workflow_id: str,
        workflow_revision_id: str,
    ) -> None:
        if (
            report.execution_id != execution_id
            or report.workflow_id != workflow_id
            or report.workflow_revision_id != workflow_revision_id
        ):
            raise ReceiptIntegrityError("The runner result does not match the claimed workflow, revision, and run.")
        if _status_value(report.status) not in _TERMINAL_STATUSES:
            raise ReceiptIntegrityError("The runner did not return a terminal execution result.")
        logs = _evidence_value(report.node_logs)
        metrics = _evidence_value(report.metrics)
        if not isinstance(logs, list) or any(not isinstance(log, Mapping) for log in logs):
            raise ReceiptIntegrityError("The runner result contains malformed node logs.")
        if not isinstance(metrics, Mapping):
            raise ReceiptIntegrityError("The runner result contains malformed execution metrics.")
        for field in ("error_message", "error_code", "failed_node_id"):
            value = getattr(report, field, None)
            if value is not None and not isinstance(value, str):
                raise ReceiptIntegrityError(f"The runner result contains an invalid {field}.")

    @staticmethod
    def _valid_identifier(value: Any) -> bool:
        return (
            isinstance(value, str)
            and bool(value)
            and len(value) <= 128
            and value == value.strip()
        )

    @staticmethod
    def _valid_digest(value: Any) -> bool:
        return (
            isinstance(value, str)
            and len(value) == 64
            and all(character in "0123456789abcdef" for character in value)
        )

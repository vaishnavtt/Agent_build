"""M4 orchestration boundary for host-authorized immutable workflow execution."""

from __future__ import annotations

import copy
import hashlib
import json
import math
from dataclasses import dataclass, field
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


class CaseBindingError(ExecutionIntegrationError):
    """A registered-case claim/receipt binding is missing, partial or inconsistent."""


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
    """Result of the durable, atomic idempotency operation.

    ``case_id``/``definition_revision_id``/``definition_digest`` are set only
    by an atomic registered-case claim (Member 1 persistence). Ordinary claims
    must leave all three unset.
    """

    state: ClaimState
    execution_id: str
    owner_id: str
    workflow_id: str
    workflow_revision_id: str
    idempotency_key: str
    input_digest: str
    case_id: str | None = None
    definition_revision_id: str | None = None
    definition_digest: str | None = None


@dataclass(frozen=True)
class RegisteredCaseBinding:
    """The immutable registered-case identity an execution is bound to.

    ``definition_revision_id`` names the authoritative immutable definition
    revision. It is distinct from ``definition_digest``, which identifies the
    canonical definition content. Neither field may substitute for the other.
    """

    case_id: str
    definition_revision_id: str
    definition_digest: str

    def __post_init__(self) -> None:
        if not _is_valid_identifier(self.case_id):
            raise CaseBindingError("A valid registered case ID is required.")
        if not _is_valid_definition_revision_id(self.definition_revision_id):
            raise CaseBindingError(
                "A valid registered definition revision ID is required."
            )
        if not _is_valid_digest(self.definition_digest):
            raise CaseBindingError("A valid registered definition digest is required.")


def registered_case_claim_key(
    workflow_id: str, workflow_revision_id: str, execution_id: str, case_id: str
) -> str:
    """Canonical protected-claim key for one registered case run.

    Material is the original recovery identity plus the case ID - deliberately
    not the definition or input digest, so a changed definition or input under
    the same case/run surfaces as a durable claim conflict instead of a second
    execution.
    """
    material = "\x1f".join((workflow_id, workflow_revision_id, execution_id, case_id))
    return "m4case:" + hashlib.sha256(material.encode("utf-8")).hexdigest()


def _is_valid_identifier(value: Any) -> bool:
    return (
        isinstance(value, str)
        and bool(value)
        and len(value) <= 128
        and value == value.strip()
    )


def _is_valid_definition_revision_id(value: Any) -> bool:
    """Validate an authoritative definition revision identity.

    Uses the existing identifier contract. No value is inferred, derived or
    normalized: whitespace-padded, empty or overlong values are rejected.
    """
    return _is_valid_identifier(value)


def _is_valid_digest(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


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
    case_id: str | None
    definition_revision_id: str | None
    definition_digest: str | None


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


class RegisteredCaseClaimProvider(Protocol):
    """Member 1 extension required for registered-case execution.

    The *same* execution ledger/store must implement this: a second ledger or
    receipt store is not permitted. ``claim_registered_case`` must be atomic
    across workers, write ``case_id``/``definition_revision_id``/
    ``definition_digest`` once at insert time, and classify an existing
    ``(workflow_id, idempotency_key)`` row as IN_PROGRESS/COMPLETED only when
    case, definition revision, definition digest, input, workflow and revision
    identity all match — otherwise CONFLICT. Terminal persistence and
    authorized readback reuse ``ExecutionReceiptStore``/``AuthorizedReceiptReader``.
    """

    def claim_registered_case(
        self,
        *,
        owner_id: str,
        workflow_id: str,
        workflow_revision_id: str,
        idempotency_key: str,
        input_digest: str,
        case_id: str,
        definition_revision_id: str,
        definition_digest: str,
    ) -> ExecutionClaim: ...


@dataclass(frozen=True)
class RegisteredClaimProvenance:
    """Immutable provenance of a protected registered-case execution claim.

    Only the authoritative execution provider (the same ledger that performed
    the atomic registered-case claim) may supply this. A receipt's own
    ``case_id``/``definition_revision_id``/``definition_digest`` fields are
    *not* provenance: an ordinary execution row could be written with those
    labels. The claim identity ties the receipt to the protected claim that
    created it.
    """

    claim_id: str
    execution_id: str
    owner_id: str
    workflow_id: str
    workflow_revision_id: str
    baseline_id: str
    baseline_digest: str
    case_id: str
    definition_revision_id: str
    definition_digest: str
    input_digest: str
    idempotency_key: str


class RegisteredCaseProvenanceReader(Protocol):
    """Optional provider surface required only for registered-case evidence.

    The ordinary ``get_authorized_receipt`` surface stays unchanged: this
    method is additive and must be implemented by the protected claim store.
    """

    def get_registered_case_provenance(
        self,
        principal: HostPrincipal,
        execution_id: str,
    ) -> RegisteredClaimProvenance | None: ...


class RegisteredCasePersistenceProvider(
    ExecutionReceiptStore, RegisteredCaseClaimProvider, RegisteredCaseProvenanceReader, Protocol
):
    """M4 adapter-facing contract for the proposed M1 registered-case ledger.

    This is the explicit provider boundary the M4 adapter and binding layer
    depend on. The method names here are M4 adapter operations, not a claim
    about M1's unpublished callable names. A thin adapter may connect M1's
    actual implementation later without changing M4 receipt validation.

    The provider must use the same execution ledger and receipt store as
    ordinary execution, atomically bind ``case_id``, ``definition_revision_id``
    and ``definition_digest`` at claim time, preserve that binding durably, and
    enforce principal and workflow scope on authorized readback and protected
    provenance reads.
    """

    def claim_registered_case(
        self,
        *,
        owner_id: str,
        workflow_id: str,
        workflow_revision_id: str,
        idempotency_key: str,
        input_digest: str,
        case_id: str,
        definition_revision_id: str,
        definition_digest: str,
    ) -> ExecutionClaim: ...


@dataclass(frozen=True)
class AuthorizedExecution:
    execution_id: str
    status: str
    receipt: PersistedExecutionReceipt | None
    case_id: str | None = None
    definition_revision_id: str | None = None
    definition_digest: str | None = None


class RegisteredCaseReceiptReader:
    """Authorized receipt reader that requires an exact registered-case binding.

    Compose this over the host's existing authorized reader for M5 assertion
    evaluation / M6 verification of registered-case runs. An unbound, partial
    or differently bound receipt is refused, so fixture or ordinary receipts
    cannot stand in for registered-case evidence.
    """

    def __init__(
        self,
        receipts: AuthorizedReceiptReader,
        *,
        case_id: str,
        definition_revision_id: str,
        definition_digest: str,
    ) -> None:
        if not callable(getattr(receipts, "get_authorized_receipt", None)):
            raise TypeError("An authorized receipt reader is required.")
        self._binding = RegisteredCaseBinding(
            case_id=case_id,
            definition_revision_id=definition_revision_id,
            definition_digest=definition_digest,
        )
        self._receipts = receipts

    @property
    def binding(self) -> RegisteredCaseBinding:
        return self._binding

    def get_authorized_receipt(self, principal: HostPrincipal, execution_id: str):
        receipt = self._receipts.get_authorized_receipt(principal, execution_id)
        if receipt is None:
            return None
        if _receipt_case_binding(receipt) != (
            self._binding.case_id,
            self._binding.definition_revision_id,
            self._binding.definition_digest,
        ):
            raise CaseBindingError(
                "The authorized receipt is not bound to the requested registered case."
            )
        return receipt

    def get_registered_case_provenance(self, principal: HostPrincipal, execution_id: str):
        """Forward protected provenance without fabricating it from the receipt."""
        reader = getattr(self._receipts, "get_registered_case_provenance", None)
        if not callable(reader):
            raise CaseBindingError(
                "The authorized store cannot establish protected registered-case "
                "claim provenance."
            )
        return reader(principal, execution_id)

    def read_verified_receipt(
        self,
        principal: HostPrincipal,
        execution_id: str,
        *,
        definition_revision_id: str | None = None,
    ) -> "VerifiedReceiptEvidence":
        """Return one immutable verified receipt snapshot for this reader's binding."""
        if definition_revision_id is not None:
            if not _is_valid_definition_revision_id(definition_revision_id):
                raise CaseBindingError(
                    "A valid registered definition revision ID is required."
                )
            if definition_revision_id != self._binding.definition_revision_id:
                raise CaseBindingError(
                    "Protected definition revision does not match the reader's "
                    "registered definition."
                )
        return Member4AuthorizedExecutionAdapter.read_registered_case_evidence(
            self,
            principal=principal,
            execution_id=execution_id,
            case_id=self._binding.case_id,
            definition_revision_id=self._binding.definition_revision_id,
            definition_digest=self._binding.definition_digest,
        )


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
    if not isinstance(inputs, Mapping):
        raise InvalidExecutionInput("Execution inputs must be a JSON object.")
    try:
        normalized = dict(inputs)
        _validate_json_value(normalized)
        canonical = json.dumps(
            normalized,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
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


def _receipt_case_binding(
    receipt: Any,
) -> tuple[str | None, str | None, str | None]:
    """Return the receipt's registered-case binding, enforcing all-or-neither.

    A receipt that is unbound is valid for ordinary execution. A receipt with
    only some fields, or with malformed values, can never be terminal evidence.
    """
    case_id = getattr(receipt, "case_id", None)
    definition_revision_id = getattr(receipt, "definition_revision_id", None)
    definition_digest = getattr(receipt, "definition_digest", None)
    values = (case_id, definition_revision_id, definition_digest)
    if any(value is None for value in values) and not all(
        value is None for value in values
    ):
        raise CaseBindingError(
            "The authorized receipt has an incomplete registered-case binding."
        )
    if case_id is not None and (
        not _is_valid_identifier(case_id)
        or not _is_valid_definition_revision_id(definition_revision_id)
        or not _is_valid_digest(definition_digest)
    ):
        raise CaseBindingError(
            "The authorized receipt has an invalid registered-case binding."
        )
    return values


def _require_valid_structural_failure(receipt: Any) -> None:
    """Validate optional persisted structural evidence against its receipt.

    Structural evidence is authoritative only when the engine supplied a typed
    validator record, the graph fingerprint was computed from the executed
    snapshot, and the evidence is bound to this exact terminal FAILED receipt.
    A malformed or mismatched record fails closed.

    Persistence is provisional: evidence currently lives in generic ``metrics``
    JSON without a Member 1 typed trusted-only read/write contract, so it does
    not authorize automatic repair.
    """
    metrics = getattr(receipt, "metrics", None)
    if not isinstance(metrics, Mapping):
        return
    structural = metrics.get("structural_failure")
    if structural is None:
        return
    from app.engine.structural_evidence import (
        structural_failure_failed_node_ids,
        validate_persisted_structural_failure,
    )

    if not validate_persisted_structural_failure(structural, receipt):
        raise ReceiptIntegrityError(
            "The authorized receipt contains invalid structural failure evidence."
        )
    if (
        _status_value(receipt.status) != "FAILED"
        or getattr(receipt, "error_code", None) != structural["original_error_code"]
        or getattr(receipt, "failed_node_id", None)
        not in structural_failure_failed_node_ids(structural)
    ):
        raise ReceiptIntegrityError(
            "Structural failure evidence does not match the terminal receipt."
        )


_RECEIPT_EVIDENCE_FIELDS = (
    "execution_id",
    "owner_id",
    "workflow_id",
    "workflow_revision_id",
    "idempotency_key",
    "input_digest",
    "status",
    "is_trusted",
    "output_result",
    "error_message",
    "error_code",
    "failed_node_id",
    "node_logs",
    "metrics",
)
_OPTIONAL_RECEIPT_EVIDENCE_FIELDS = frozenset({"error_message", "error_code", "failed_node_id"})
_PROVENANCE_EVIDENCE_FIELDS = (
    "claim_id",
    "execution_id",
    "owner_id",
    "workflow_id",
    "workflow_revision_id",
    "baseline_id",
    "baseline_digest",
    "case_id",
    "definition_revision_id",
    "definition_digest",
    "input_digest",
    "idempotency_key",
)


def _verified_receipt_evidence_payload(
    principal_id: str,
    receipt: PersistedExecutionReceipt,
    binding: RegisteredCaseBinding | None,
    provenance: RegisteredClaimProvenance | None,
) -> dict[str, Any]:
    receipt_payload: dict[str, Any] = {}
    for name in _RECEIPT_EVIDENCE_FIELDS:
        if name == "status":
            receipt_payload[name] = _status_value(receipt.status)
            continue
        value = getattr(receipt, name, _MISSING_TRUST)
        if value is _MISSING_TRUST:
            if name in _OPTIONAL_RECEIPT_EVIDENCE_FIELDS:
                value = None
            else:
                raise ReceiptIntegrityError(
                    "The authorized receipt evidence is incomplete."
                )
        receipt_payload[name] = _evidence_value(value)
    provenance_payload = None
    if provenance is not None:
        provenance_payload = {}
        for name in _PROVENANCE_EVIDENCE_FIELDS:
            value = getattr(provenance, name, _MISSING_TRUST)
            if value is _MISSING_TRUST:
                raise CaseBindingError(
                    "Protected registered-case claim provenance is incomplete."
                )
            provenance_payload[name] = _evidence_value(value)
    return {
        "principal_id": principal_id,
        "receipt": receipt_payload,
        "case_binding": None
        if binding is None
        else {
            "case_id": binding.case_id,
            "definition_revision_id": binding.definition_revision_id,
            "definition_digest": binding.definition_digest,
        },
        "provenance": provenance_payload,
    }


def _verified_receipt_evidence_digest(
    principal_id: str,
    receipt: PersistedExecutionReceipt,
    binding: RegisteredCaseBinding | None,
    provenance: RegisteredClaimProvenance | None,
) -> str:
    payload = _verified_receipt_evidence_payload(
        principal_id, receipt, binding, provenance
    )
    try:
        encoded = json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError):
        raise ReceiptIntegrityError(
            "The authorized receipt evidence cannot be canonically fingerprinted."
        ) from None
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


_VERIFIED_EVIDENCE_ISSUER = object()


@dataclass(frozen=True)
class VerifiedReceiptEvidence:
    """One immutable, isolated, canonically fingerprinted terminal receipt.

    Candidate status validation and assertion evaluation must consume the same
    object. The public fields are validated against the isolated receipt, the
    receipt itself is only exposed through :meth:`receipt_snapshot`, and the
    digest pins the receipt, case binding, provenance and principal together.
    Instances are issued only by the Member 4 adapter read paths.
    """

    principal_id: str
    execution_id: str
    owner_id: str
    workflow_id: str
    workflow_revision_id: str
    idempotency_key: str
    input_digest: str
    terminal_status: str
    evidence_digest: str
    binding: RegisteredCaseBinding | None
    _receipt: PersistedExecutionReceipt = field(repr=False, compare=False)
    _provenance: RegisteredClaimProvenance | None = field(
        default=None, repr=False, compare=False
    )
    _issuer: object = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._issuer is not _VERIFIED_EVIDENCE_ISSUER:
            raise TypeError(
                "Verified receipt evidence must be issued by the Member 4 adapter."
            )
        try:
            receipt = copy.deepcopy(self._receipt)
            provenance = copy.deepcopy(self._provenance)
        except Exception:
            raise ReceiptIntegrityError(
                "The authorized receipt evidence cannot be isolated."
            ) from None
        object.__setattr__(self, "_receipt", receipt)
        object.__setattr__(self, "_provenance", provenance)

        status = _status_value(receipt.status)
        if status not in _TERMINAL_STATUSES:
            raise ReceiptIntegrityError(
                "Only a trusted terminal receipt can be verified evidence."
            )
        if getattr(receipt, "is_trusted", _MISSING_TRUST) is not True:
            raise ReceiptIntegrityError(
                "The authorized receipt is not trusted terminal evidence."
            )
        if (
            self.principal_id != receipt.owner_id
            or self.owner_id != receipt.owner_id
            or self.execution_id != receipt.execution_id
            or self.workflow_id != receipt.workflow_id
            or self.workflow_revision_id != receipt.workflow_revision_id
            or self.idempotency_key != receipt.idempotency_key
            or self.input_digest != receipt.input_digest
            or self.terminal_status != status
        ):
            raise ReceiptIntegrityError(
                "Verified receipt evidence fields do not match the receipt snapshot."
            )
        receipt_binding = _receipt_case_binding(receipt)
        actual_binding = (
            (None, None, None)
            if self.binding is None
            else (
                self.binding.case_id,
                self.binding.definition_revision_id,
                self.binding.definition_digest,
            )
        )
        if actual_binding != receipt_binding:
            raise CaseBindingError(
                "Verified receipt evidence binding does not match the receipt."
            )
        if (self.binding is None) != (provenance is None):
            raise CaseBindingError(
                "Verified receipt evidence provenance does not match its case binding."
            )
        if provenance is not None:
            if (
                getattr(provenance, "execution_id", None) != receipt.execution_id
                or getattr(provenance, "owner_id", None) != receipt.owner_id
                or getattr(provenance, "workflow_id", None) != receipt.workflow_id
                or getattr(provenance, "workflow_revision_id", None)
                != receipt.workflow_revision_id
                or getattr(provenance, "input_digest", None) != receipt.input_digest
                or getattr(provenance, "idempotency_key", None)
                != receipt.idempotency_key
                or getattr(provenance, "case_id", None) != self.binding.case_id
                or getattr(provenance, "definition_revision_id", None)
                != self.binding.definition_revision_id
                or getattr(provenance, "definition_digest", None)
                != self.binding.definition_digest
                or not _is_valid_definition_revision_id(
                    getattr(provenance, "definition_revision_id", None)
                )
            ):
                raise CaseBindingError(
                    "Protected claim provenance does not match the verified receipt."
                )
        expected_digest = _verified_receipt_evidence_digest(
            self.principal_id, receipt, self.binding, provenance
        )
        if self.evidence_digest != expected_digest:
            raise ReceiptIntegrityError(
                "Verified receipt evidence fingerprint does not match its contents."
            )

    @property
    def status(self) -> str:
        return self.terminal_status

    @property
    def case_id(self) -> str | None:
        return None if self.binding is None else self.binding.case_id

    @property
    def definition_revision_id(self) -> str | None:
        """The verified registered definition revision, never a caller value."""
        return (
            None
            if self.binding is None
            else self.binding.definition_revision_id
        )

    @property
    def definition_digest(self) -> str | None:
        return None if self.binding is None else self.binding.definition_digest

    @property
    def provenance(self) -> RegisteredClaimProvenance | None:
        if not self.is_intact():
            raise ReceiptIntegrityError(
                "Verified receipt evidence failed its integrity check."
            )
        return copy.deepcopy(self._provenance)

    @property
    def receipt(self) -> PersistedExecutionReceipt:
        return self.receipt_snapshot()

    def is_intact(self) -> bool:
        try:
            if self._issuer is not _VERIFIED_EVIDENCE_ISSUER:
                return False
            receipt = self._receipt
            if (
                self.principal_id != receipt.owner_id
                or self.owner_id != receipt.owner_id
                or self.execution_id != receipt.execution_id
                or self.workflow_id != receipt.workflow_id
                or self.workflow_revision_id != receipt.workflow_revision_id
                or self.idempotency_key != receipt.idempotency_key
                or self.input_digest != receipt.input_digest
                or self.terminal_status != _status_value(receipt.status)
            ):
                return False
            actual_binding = (
                (None, None, None)
                if self.binding is None
                else (
                    self.binding.case_id,
                    self.binding.definition_revision_id,
                    self.binding.definition_digest,
                )
            )
            if actual_binding != _receipt_case_binding(receipt):
                return False
            return self.evidence_digest == _verified_receipt_evidence_digest(
                self.principal_id, receipt, self.binding, self._provenance
            )
        except Exception:
            return False

    def receipt_snapshot(self) -> PersistedExecutionReceipt:
        if not self.is_intact():
            raise ReceiptIntegrityError(
                "Verified receipt evidence failed its integrity check."
            )
        try:
            return copy.deepcopy(self._receipt)
        except Exception:
            raise ReceiptIntegrityError(
                "The authorized receipt evidence cannot be isolated."
            ) from None


def _build_verified_receipt_evidence(
    *,
    principal_id: str,
    receipt: PersistedExecutionReceipt,
    binding: RegisteredCaseBinding | None,
    provenance: RegisteredClaimProvenance | None,
) -> VerifiedReceiptEvidence:
    receipt_copy = copy.deepcopy(receipt)
    digest = _verified_receipt_evidence_digest(
        principal_id, receipt_copy, binding, provenance
    )
    return VerifiedReceiptEvidence(
        principal_id=principal_id,
        execution_id=receipt_copy.execution_id,
        owner_id=receipt_copy.owner_id,
        workflow_id=receipt_copy.workflow_id,
        workflow_revision_id=receipt_copy.workflow_revision_id,
        idempotency_key=receipt_copy.idempotency_key,
        input_digest=receipt_copy.input_digest,
        terminal_status=_status_value(receipt_copy.status),
        evidence_digest=digest,
        binding=binding,
        _receipt=receipt_copy,
        _provenance=provenance,
        _issuer=_VERIFIED_EVIDENCE_ISSUER,
    )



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
        registered_case: RegisteredCaseBinding | None = None,
    ) -> AuthorizedExecution:
        subject_id = self._subject_id(principal)
        if registered_case is not None and not isinstance(registered_case, RegisteredCaseBinding):
            raise CaseBindingError("A registered-case execution requires an explicit case binding.")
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

        claim = self._claim(
            registered_case=registered_case,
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
            registered_case=registered_case,
        )
        if claim.state is ClaimState.CONFLICT:
            raise IdempotencyConflict("The idempotency key is already bound to a different request.")
        if claim.state is ClaimState.IN_PROGRESS:
            return self._result(claim, "RUNNING", None, registered_case)
        if claim.state is ClaimState.COMPLETED:
            # Exact replay: read back the existing receipt, never redispatch.
            receipt = self._read_receipt(principal, claim, registered_case=registered_case)
            return self._result(claim, _status_value(receipt.status), receipt, registered_case)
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
        receipt = self._read_receipt(
            principal, claim, expected_report=report, registered_case=registered_case
        )
        return self._result(claim, _status_value(receipt.status), receipt, registered_case)

    def _claim(
        self,
        *,
        registered_case: RegisteredCaseBinding | None,
        owner_id: str,
        workflow_id: str,
        workflow_revision_id: str,
        idempotency_key: str,
        input_digest: str,
    ) -> ExecutionClaim:
        if registered_case is None:
            return self._receipts.claim(
                owner_id=owner_id,
                workflow_id=workflow_id,
                workflow_revision_id=workflow_revision_id,
                idempotency_key=idempotency_key,
                input_digest=input_digest,
            )
        claim_registered_case = getattr(self._receipts, "claim_registered_case", None)
        if not callable(claim_registered_case):
            # Fail closed: case binding must be atomic in the durable ledger.
            raise CaseBindingError(
                "The execution store cannot bind a registered case at claim time "
                "(case_id/definition_digest persistence is unavailable)."
            )
        if not callable(getattr(self._receipts, "get_registered_case_provenance", None)):
            # Fail closed before claim/dispatch: a claim without authoritative
            # claim-to-receipt provenance cannot support registered evidence.
            raise CaseBindingError(
                "The execution store cannot establish protected registered-case "
                "claim provenance; refusing to claim or dispatch."
            )
        return claim_registered_case(
            owner_id=owner_id,
            workflow_id=workflow_id,
            workflow_revision_id=workflow_revision_id,
            idempotency_key=idempotency_key,
            input_digest=input_digest,
            case_id=registered_case.case_id,
            definition_revision_id=registered_case.definition_revision_id,
            definition_digest=registered_case.definition_digest,
        )

    @staticmethod
    def _result(
        claim: ExecutionClaim,
        status: str,
        receipt: PersistedExecutionReceipt | None,
        registered_case: RegisteredCaseBinding | None,
    ) -> AuthorizedExecution:
        if registered_case is None:
            return AuthorizedExecution(claim.execution_id, status, receipt)
        return AuthorizedExecution(
            claim.execution_id,
            status,
            receipt,
            case_id=registered_case.case_id,
            definition_revision_id=registered_case.definition_revision_id,
            definition_digest=registered_case.definition_digest,
        )

    def _read_receipt(
        self,
        principal: HostPrincipal,
        claim: ExecutionClaim,
        expected_report: RunnerReport | None = None,
        registered_case: RegisteredCaseBinding | None = None,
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
        if registered_case is not None:
            # Binding must survive the round trip unchanged; a receipt that
            # lost or altered its binding cannot complete a case execution.
            if _receipt_case_binding(receipt) != (
                registered_case.case_id,
                registered_case.definition_revision_id,
                registered_case.definition_digest,
            ):
                raise CaseBindingError(
                    "The persisted receipt is not bound to the authorized registered case."
                )
        elif _receipt_case_binding(receipt) != (None, None, None):
            # Ordinary execution must leave all binding fields absent.
            raise CaseBindingError(
                "An ordinary execution receipt cannot carry registered-case binding."
            )
        if registered_case is not None:
            self._require_protected_provenance(
                self._receipts, principal, receipt, registered_case
            )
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
        # Trust gate (strict, migration 006 in accepted foundation): only a
        # receipt explicitly marked trusted (is_trusted is True) is valid
        # terminal evidence. Missing, null, False, or invalid fails closed.
        if getattr(receipt, "is_trusted", _MISSING_TRUST) is not True:
            raise ReceiptIntegrityError(
                "The authorized receipt is not trusted terminal evidence."
            )
        # Registered-case binding must be complete or absent. M5 assertion
        # evaluation and M6 evidence preparation both read through here, so
        # an unbound/partial case receipt can never be consumed as evidence.
        _receipt_case_binding(receipt)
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
        _require_valid_structural_failure(receipt)
        try:
            # Return an isolated snapshot so downstream consumers cannot mutate
            # provider-owned evidence after verification.
            return copy.deepcopy(receipt)
        except Exception:
            raise ReceiptIntegrityError(
                "The authorized receipt evidence cannot be isolated."
            ) from None

    @classmethod
    def read_terminal_evidence(
        cls,
        reader: AuthorizedReceiptReader,
        *,
        principal: HostPrincipal,
        execution_id: str,
    ) -> VerifiedReceiptEvidence:
        """Read one verified terminal evidence snapshot.

        Ordinary unbound receipts remain supported for historical compatibility.
        A case-bound receipt must also have protected registered-case claim
        provenance, so a relabelled ordinary row cannot become registered evidence.
        """
        receipt = cls.read_terminal_receipt(
            reader, principal=principal, execution_id=execution_id
        )
        case_id, definition_revision_id, definition_digest = _receipt_case_binding(
            receipt
        )
        if case_id is None:
            return _build_verified_receipt_evidence(
                principal_id=principal.principal_id,
                receipt=receipt,
                binding=None,
                provenance=None,
            )
        binding = RegisteredCaseBinding(
            case_id=case_id,
            definition_revision_id=definition_revision_id,
            definition_digest=definition_digest,
        )
        provenance = cls._require_protected_provenance(
            reader, principal, receipt, binding
        )
        return _build_verified_receipt_evidence(
            principal_id=principal.principal_id,
            receipt=receipt,
            binding=binding,
            provenance=provenance,
        )

    @classmethod
    def read_registered_case_evidence(
        cls,
        reader: AuthorizedReceiptReader,
        *,
        principal: HostPrincipal,
        execution_id: str,
        case_id: str,
        definition_revision_id: str,
        definition_digest: str,
    ) -> VerifiedReceiptEvidence:
        """Read one verified registered-case receipt evidence snapshot."""
        expected = RegisteredCaseBinding(
            case_id=case_id,
            definition_revision_id=definition_revision_id,
            definition_digest=definition_digest,
        )
        evidence = cls.read_terminal_evidence(
            reader, principal=principal, execution_id=execution_id
        )
        if evidence.binding != expected:
            raise CaseBindingError(
                "The authorized receipt is not bound to the requested registered case."
            )
        provenance = evidence.provenance
        if provenance is None:
            raise CaseBindingError(
                "Protected registered-case claim provenance is unavailable."
            )
        if provenance.definition_revision_id != definition_revision_id:
            raise CaseBindingError(
                "Protected definition revision does not match the requested definition."
            )
        return evidence

    @classmethod
    def read_registered_case_receipt(
        cls,
        reader: AuthorizedReceiptReader,
        *,
        principal: HostPrincipal,
        execution_id: str,
        case_id: str,
        definition_revision_id: str,
        definition_digest: str,
    ) -> PersistedExecutionReceipt:
        """Authorized readback that requires protected registered-case provenance.

        Matching ``case_id``/``definition_digest`` fields are not proof: an
        ordinary trusted execution row can be labelled with them. The
        authoritative store must also return the immutable provenance of the
        protected claim that produced this exact execution row. A store that
        cannot establish that provenance fails closed. Restart-safe: the
        binding and provenance are re-read from durable state; no write occurs.
        """
        evidence = cls.read_registered_case_evidence(
            reader,
            principal=principal,
            execution_id=execution_id,
            case_id=case_id,
            definition_revision_id=definition_revision_id,
            definition_digest=definition_digest,
        )
        return evidence.receipt_snapshot()

    @staticmethod
    def _require_protected_provenance(
        reader: AuthorizedReceiptReader,
        principal: HostPrincipal,
        receipt: PersistedExecutionReceipt,
        expected: RegisteredCaseBinding,
    ) -> RegisteredClaimProvenance:
        provenance_reader = getattr(reader, "get_registered_case_provenance", None)
        if not callable(provenance_reader):
            raise CaseBindingError(
                "The authorized store cannot establish protected registered-case "
                "claim provenance; refusing registered-case evidence."
            )
        provenance = provenance_reader(principal, receipt.execution_id)
        if provenance is None:
            raise CaseBindingError(
                "Protected registered-case claim provenance is unavailable."
            )

        def field(name: str):
            value = getattr(provenance, name, _MISSING_TRUST)
            if value is _MISSING_TRUST:
                raise CaseBindingError(
                    "Protected registered-case claim provenance is incomplete."
                )
            return value

        if (
            field("execution_id") != receipt.execution_id
            or field("owner_id") != receipt.owner_id
            or field("workflow_id") != receipt.workflow_id
            or field("workflow_revision_id") != receipt.workflow_revision_id
            or field("input_digest") != receipt.input_digest
            or field("idempotency_key") != receipt.idempotency_key
            or field("case_id") != expected.case_id
            or field("definition_revision_id") != expected.definition_revision_id
            or field("definition_digest") != expected.definition_digest
        ):
            raise CaseBindingError(
                "Protected claim provenance does not match the registered receipt."
            )
        if not _is_valid_identifier(field("claim_id")):
            raise CaseBindingError("Protected claim identity is invalid.")
        if not _is_valid_identifier(field("baseline_id")):
            raise CaseBindingError("Protected baseline identity is invalid.")
        if not _is_valid_definition_revision_id(field("definition_revision_id")):
            raise CaseBindingError("Protected definition revision is invalid.")
        if not _is_valid_digest(field("baseline_digest")):
            raise CaseBindingError("Protected canonical baseline digest is invalid.")
        return provenance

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
        registered_case: RegisteredCaseBinding | None = None,
    ) -> None:
        if not isinstance(claim, ExecutionClaim):
            raise ReceiptIntegrityError("The durable execution store returned an invalid claim.")
        if claim.state is ClaimState.CONFLICT:
            return
        # A case binding must never appear on an ordinary claim, and a
        # registered-case claim must carry exactly the authorized binding.
        claim_case = getattr(claim, "case_id", None)
        claim_revision = getattr(claim, "definition_revision_id", None)
        claim_definition = getattr(claim, "definition_digest", None)
        if registered_case is None:
            if (
                claim_case is not None
                or claim_revision is not None
                or claim_definition is not None
            ):
                raise CaseBindingError(
                    "An ordinary execution claim cannot carry registered-case binding."
                )
        elif (claim_case, claim_revision, claim_definition) != (
            registered_case.case_id,
            registered_case.definition_revision_id,
            registered_case.definition_digest,
        ):
            raise CaseBindingError(
                "The durable execution claim is bound to a different registered case."
            )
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
        return _is_valid_identifier(value)

    @staticmethod
    def _valid_definition_revision_id(value: Any) -> bool:
        return _is_valid_definition_revision_id(value)

    @staticmethod
    def _valid_digest(value: Any) -> bool:
        return _is_valid_digest(value)

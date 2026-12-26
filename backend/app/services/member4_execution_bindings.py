"""Member 4 binding layer over Member 1's authoritative execution services.

This module is the *only* integration glue between
``Member4AuthorizedExecutionAdapter`` and Member 1's persistence/auth layer.
It introduces no second identity system, workflow store, revision store, or
execution ledger: authentication, ownership authorization, immutable
revisions, atomic idempotency claims, and durable execution rows all remain
owned by Member 1 (``app.core.security`` / ``app.services.workflow_service`` /
``app.models.workflow``). Member 4 owns only the runner dispatch and the
translation between the adapter's protocol shapes and M1's service shapes.

Security boundary: ``persist_terminal`` is a trusted in-process writer. It
must never be exposed as an HTTP operation to ordinary workflow owners.
"""

from __future__ import annotations

import copy
import hashlib
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Mapping, Optional, Protocol

from fastapi import HTTPException

from app.schemas.workflow import (
    ExecutionClaimOutcome,
    ExecutionClaimRequest,
    WorkflowExecutionUpdate,
)
from app.services.member4_execution_adapter import (
    AuthorizedExecution,
    AuthorizedRevisionReader,
    ClaimState,
    ExecutionClaim,
    ExecutionRunner,
    Member4AuthorizedExecutionAdapter,
    ReceiptIntegrityError,
    RegisteredCaseBinding,
    RegisteredCasePersistenceProvider,
    RegisteredClaimProvenance,
    WorkflowRevisionUnavailable,
    _input_digest,
    registered_case_claim_key,
)
from app.engine.structural_evidence import (
    build_authoritative_structural_failure,
    structural_failure_edge_id,
)
from app.services.repair.graph_policy import fingerprint as canonical_graph_digest
from app.services.repair.recovery_contracts import RecoveryScope
from app.services.member4_candidate_execution import (
    CandidateExecutionPolicy,
    assert_candidate_side_effect_safe,
    enforce_candidate_graph_policy,
)
from app.services.workflow_service import WorkflowService

_TERMINAL_OK = frozenset({"SUCCESS", "FAILED", "REJECTED", "CANCELLED"})


_OUTCOME_TO_CLAIM_STATE = {
    ExecutionClaimOutcome.NEWLY_CLAIMED: ClaimState.CLAIMED,
    ExecutionClaimOutcome.IN_PROGRESS: ClaimState.IN_PROGRESS,
    ExecutionClaimOutcome.COMPLETED: ClaimState.COMPLETED,
    ExecutionClaimOutcome.CONFLICT: ClaimState.CONFLICT,
}


def jsonable(value: Any) -> Any:
    """Convert pydantic models/enums/collections to plain JSON-safe data."""
    if isinstance(value, Enum):
        return value.value
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        return jsonable(model_dump(mode="json"))
    if isinstance(value, Mapping):
        return {key: jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(item) for item in value]
    return value


def _status_str(value: Any) -> str:
    if isinstance(value, Enum):
        return str(value.value)
    return str(value)


def _registered_graph_digest(revision: Any) -> Optional[str]:
    """Expected digest from an independently registered source, if any.

    The only accepted source is the M1 immutable-revision ``graph_digest``
    column, which is written independently of the snapshot being checked.
    A digest embedded in the snapshot (including ``metadata.graph_digest``) is
    content-derived and is therefore never used as its own expected value.
    """
    return getattr(revision, "graph_digest", None)


def _canonical_digest(value: Any, message: str) -> str:
    """Accept only a canonical lowercase SHA-256 hex digest; never repair."""
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ReceiptIntegrityError(message)
    return value


def _authoritative_graph_digest(revision: Any) -> str:
    """Verify the snapshot against the independently registered digest."""
    expected = _registered_graph_digest(revision)
    if not Member4AuthorizedExecutionAdapter._valid_digest(expected):
        raise WorkflowRevisionUnavailable(
            "The authorized immutable workflow revision is unavailable."
        )
    try:
        actual = canonical_graph_digest(revision.snapshot)
    except (TypeError, ValueError):
        raise WorkflowRevisionUnavailable(
            "The authorized immutable workflow revision is unavailable."
        ) from None
    if actual != expected:
        raise WorkflowRevisionUnavailable(
            "The authorized immutable workflow revision is unavailable."
        )
    return expected


def _canonical_baseline_reference(revision: Any) -> tuple[str, str]:
    """Return the authoritative baseline association of an immutable revision.

    Requires both the stored baseline column and the snapshot metadata to agree
    on the exact canonical reference. A revision without a registered baseline
    cannot host a registered case.
    """
    snapshot = getattr(revision, "snapshot", None)
    if not isinstance(snapshot, Mapping) or "requirements_baseline" in snapshot:
        raise WorkflowRevisionUnavailable(
            "The authorized baseline association is unavailable."
        )
    metadata = snapshot.get("metadata")
    reference = metadata.get("requirements_baseline") if isinstance(metadata, Mapping) else None
    if not isinstance(reference, Mapping) or set(reference) != {
        "baseline_id",
        "baseline_digest",
    }:
        raise WorkflowRevisionUnavailable(
            "The authorized baseline association is unavailable."
        )
    baseline_id = reference["baseline_id"]
    baseline_digest = reference["baseline_digest"]
    if (
        not Member4AuthorizedExecutionAdapter._valid_identifier(baseline_id)
        or not Member4AuthorizedExecutionAdapter._valid_digest(baseline_digest)
    ):
        raise WorkflowRevisionUnavailable(
            "The authorized baseline association is invalid."
        )
    expected = {"baseline_id": baseline_id, "baseline_digest": baseline_digest}
    stored = getattr(revision, "requirements_baseline", None)
    if not isinstance(stored, Mapping) or dict(stored) != expected:
        raise WorkflowRevisionUnavailable(
            "The authorized baseline association is inconsistent."
        )
    return baseline_id, baseline_digest


class _PinnedRevisionReader:
    """Return exactly the revision that was validated, never a re-read row.

    Removes the validate-then-resolve window so the adapter can only dispatch
    the graph whose digest and baseline association were just verified.
    """

    def __init__(self, revision: Any) -> None:
        self._revision = revision

    def get_authorized_revision(self, principal, workflow_id: str, revision_id: str):
        revision = self._revision
        if (getattr(revision, "workflow_id", None), getattr(revision, "id", None)) != (
            workflow_id,
            revision_id,
        ):
            return None
        return revision


class M1AuthorizedRevisionReader:
    """Resolve the exact immutable revision after M1 ownership authorization.

    Normalization fills top-level ``id``/``name`` from the *stored* snapshot
    only. (M1's ``get_authorized_revision`` currently normalizes with the
    current workflow name, which would leak mutable state into an immutable
    revision — flagged for Alan; the binding deliberately avoids that path.)
    """

    def __init__(
        self,
        service: WorkflowService,
        *,
        require_registered_graph_digest: bool = False,
        allow_candidate: bool = False,
    ) -> None:
        self._service = service
        # Production readers exclude candidate revisions by default; the
        # durable candidate path opts in explicitly with strict digest
        # verification (registered graph_digest required).
        self._require_registered_graph_digest = require_registered_graph_digest
        self._allow_candidate = allow_candidate

    def _verify_registered_graph_digest(self, revision: Any) -> None:
        expected = _registered_graph_digest(revision)
        if expected is None:
            if self._require_registered_graph_digest:
                raise WorkflowRevisionUnavailable(
                    "The authorized immutable workflow revision is unavailable."
                )
            return
        _authoritative_graph_digest(revision)

    def get_authorized_revision(self, principal, workflow_id: str, revision_id: str):
        from types import SimpleNamespace

        from app.models.workflow import normalize_workflow_snapshot

        try:
            workflow = self._service.authorize_workflow(
                workflow_id=workflow_id,
                principal=principal,
                include_inactive=True,
            )
        except HTTPException as exc:
            if exc.status_code == 404:
                return None
            if exc.status_code == 403:
                raise PermissionError("Workflow access denied.") from exc
            raise
        revision = self._service.get_revision(workflow.id, revision_id)
        if revision is None or (
            getattr(revision, "is_candidate", False) and not self._allow_candidate
        ):
            return None
        # Verified against the independently registered digest (when one is
        # registered) BEFORE the adapter can claim or dispatch.
        self._verify_registered_graph_digest(revision)
        snapshot = normalize_workflow_snapshot(
            copy.deepcopy(revision.snapshot), workflow_id=revision.workflow_id
        )
        return SimpleNamespace(
            id=revision.id,
            workflow_id=revision.workflow_id,
            snapshot=snapshot,
            is_candidate=bool(getattr(revision, "is_candidate", False)),
            is_active=bool(getattr(revision, "is_active", False)),
            is_verified=bool(getattr(revision, "is_verified", False)),
            graph_digest=getattr(revision, "graph_digest", None),
            requirements_baseline=getattr(revision, "requirements_baseline", None),
            source_revision_id=getattr(revision, "source_revision_id", None),
        )


@dataclass(frozen=True)
class M1PersistedReceipt:
    """Receipt shape required by the M4 adapter, mapped from an M1 row.

    ``case_id``/``definition_revision_id``/``definition_digest`` are read from
    the M1 row only when the durable columns exist (they are optional interface
    fields pending the Member 1 migration). They are never fabricated here.
    """

    execution_id: str
    owner_id: str
    workflow_id: str
    workflow_revision_id: str
    idempotency_key: str
    input_digest: str
    status: Any
    output_result: Any
    error_message: Optional[str]
    error_code: Optional[str]
    failed_node_id: Optional[str]
    node_logs: Any
    metrics: Any
    is_trusted: bool
    case_id: Optional[str] = None
    definition_revision_id: Optional[str] = None
    definition_digest: Optional[str] = None


class M1ExecutionReceiptStore:
    """Adapt M1's authoritative services to the ordinary and registered M4 protocols.

    ``claim`` and ``claim_registered_case`` both delegate to the same M1
    execution ledger and persist the actual inputs, because M1's atomic claim
    computes and stores its own input digest. The store is constructed
    per-request with inputs already validated by the adapter; both claim
    methods verify they hash to the adapter-supplied digest before delegating.

    Registered-case methods require M1's durable binding columns (migration
    010) and protected provenance readback. A provider that cannot supply or
    preserve those associations fails closed before dispatch; this adapter
    never synthesizes case, revision, baseline, or provenance fields.
    """

    def __init__(self, service: WorkflowService, *, inputs: Mapping[str, Any]) -> None:
        self._service = service
        self._inputs = copy.deepcopy(dict(inputs))

    def claim(
        self,
        *,
        owner_id: str,
        workflow_id: str,
        workflow_revision_id: str,
        idempotency_key: str,
        input_digest: str,
    ) -> ExecutionClaim:
        # Owner binding: the adapter's owner must be the workflow owner.
        # (The authorized-revision reader already enforced this for the
        # requesting principal; this guards direct store use.)
        workflow = self._service.get_workflow(
            workflow_id=workflow_id,
            include_inactive=True,
        )
        if workflow is None:
            raise WorkflowRevisionUnavailable(
                "The authorized immutable workflow revision is unavailable."
            )
        if workflow.owner_id != owner_id:
            raise PermissionError("Workflow access denied.")

        if _input_digest(self._inputs) != input_digest:
            raise ReceiptIntegrityError(
                "Claim inputs do not match the adapter input digest."
            )

        try:
            # Exact M1 public signature:
            # claim_execution(workflow_id, claim_in, *, case_id=None, ...).
            response = self._service.claim_execution(
                workflow_id,
                ExecutionClaimRequest(
                    idempotency_key=idempotency_key,
                    revision_id=workflow_revision_id,
                    input_payload=copy.deepcopy(self._inputs),
                    initial_status="running",
                ),
            )
        except HTTPException as exc:
            if exc.status_code == 404:
                raise WorkflowRevisionUnavailable(
                    "The authorized immutable workflow revision is unavailable."
                ) from exc
            if exc.status_code == 403:
                raise PermissionError("Workflow access denied.") from exc
            raise

        # Fail-closed stored-digest verification BEFORE the adapter can
        # dispatch: the digest M1 actually stored for this claim must equal
        # M1's canonical digest of the actual request inputs. (On CONFLICT
        # M1 reports the request digest at top level and the differing
        # stored digest inside ``execution``; a conflict is expected there
        # and the adapter turns it into IdempotencyConflict without
        # dispatching. Every non-conflict outcome must match exactly.)
        if response.execution is not None and response.execution.input_digest:
            stored_digest = response.execution.input_digest
        else:
            stored_digest = response.input_digest
        if response.outcome is not ExecutionClaimOutcome.CONFLICT:
            if stored_digest != input_digest:
                raise ReceiptIntegrityError(
                    "Stored input digest does not match the canonical request digest."
                )

        state = _OUTCOME_TO_CLAIM_STATE[response.outcome]
        return ExecutionClaim(
            state=state,
            execution_id=response.execution_id or "",
            owner_id=owner_id,
            workflow_id=workflow_id,
            workflow_revision_id=workflow_revision_id,
            idempotency_key=idempotency_key,
            input_digest=input_digest,
        )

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
    ) -> ExecutionClaim:
        """Atomically claim a registered case through M1's single ledger.

        Delegates to M1's exact public signature
        ``claim_execution(workflow_id, claim_in, *, case_id=...,
        definition_digest=..., claim_id=..., baseline_id=...,
        baseline_digest=..., definition_revision_id=...)``. Baseline identity
        comes only from the authorized immutable workflow revision. The claim
        response is verified against the durably persisted M1 execution row
        before returning, so dispatch can happen only after M1 has stored the
        exact case/revision/digest/baseline association.
        """
        for name, value in (
            ("owner_id", owner_id),
            ("workflow_id", workflow_id),
            ("workflow_revision_id", workflow_revision_id),
            ("idempotency_key", idempotency_key),
            ("case_id", case_id),
        ):
            if not Member4AuthorizedExecutionAdapter._valid_identifier(value):
                raise ReceiptIntegrityError(f"A valid {name} is required.")
        if len(idempotency_key) > 100:
            raise ReceiptIntegrityError("The idempotency key is too long.")
        definition_revision_id = _require_definition_revision_id(definition_revision_id)
        definition_digest = _canonical_digest(
            definition_digest, "A canonical definition digest is required."
        )
        input_digest = _canonical_digest(
            input_digest, "A canonical input digest is required."
        )
        if _input_digest(self._inputs) != input_digest:
            raise ReceiptIntegrityError(
                "Claim inputs do not match the adapter input digest."
            )

        claim_execution = getattr(self._service, "claim_execution", None)
        get_execution = getattr(self._service, "get_execution", None)
        get_revision = getattr(self._service, "get_revision", None)
        if (
            not callable(claim_execution)
            or not callable(get_execution)
            or not callable(get_revision)
        ):
            raise ReceiptIntegrityError(
                "The Member 1 service does not provide authoritative registered-case persistence."
            )

        workflow = self._service.get_workflow(
            workflow_id,
            include_inactive=True,
        )
        if workflow is None:
            raise WorkflowRevisionUnavailable(
                "The authorized immutable workflow revision is unavailable."
            )
        if workflow.owner_id != owner_id:
            raise PermissionError("Workflow access denied.")

        revision = get_revision(workflow_id, workflow_revision_id)
        if (
            revision is None
            or getattr(revision, "id", None) != workflow_revision_id
            or getattr(revision, "workflow_id", None) != workflow_id
        ):
            raise WorkflowRevisionUnavailable(
                "The authorized immutable workflow revision is unavailable."
            )
        # Verify the revision snapshot against M1's independently registered
        # graph digest before deriving baseline or making any claim.
        _authoritative_graph_digest(revision)
        baseline_id, baseline_digest = _canonical_baseline_reference(revision)
        stored_baseline_id = getattr(revision, "baseline_id", None)
        stored_baseline_digest = getattr(revision, "baseline_digest", None)
        if (
            (stored_baseline_id is not None and stored_baseline_id != baseline_id)
            or (
                stored_baseline_digest is not None
                and stored_baseline_digest != baseline_digest
            )
        ):
            raise ReceiptIntegrityError(
                "The authorized baseline association is inconsistent."
            )

        # M1 35b7a1f does not reject explicitly contradictory baseline_id /
        # baseline_digest values. M4 passes only the authorized revision pair
        # and verifies the persisted row before returning; a minimal M1
        # transactional rejection was requested for direct callers.

        try:
            response = claim_execution(
                workflow_id,
                ExecutionClaimRequest(
                    idempotency_key=idempotency_key,
                    revision_id=workflow_revision_id,
                    input_payload=copy.deepcopy(self._inputs),
                    initial_status="running",
                ),
                case_id=case_id,
                definition_digest=definition_digest,
                claim_id=idempotency_key,
                baseline_id=baseline_id,
                baseline_digest=baseline_digest,
                definition_revision_id=definition_revision_id,
            )
        except HTTPException as exc:
            if exc.status_code == 404:
                raise WorkflowRevisionUnavailable(
                    "The authorized immutable workflow revision is unavailable."
                ) from exc
            if exc.status_code == 403:
                raise PermissionError("Workflow access denied.") from exc
            if exc.status_code in (400, 409, 422):
                raise ReceiptIntegrityError(
                    "The authoritative persistence provider rejected the registered-case claim."
                ) from exc
            raise
        except TypeError as exc:
            raise ReceiptIntegrityError(
                "The Member 1 service does not support authoritative registered-case claims."
            ) from exc

        state = _OUTCOME_TO_CLAIM_STATE.get(getattr(response, "outcome", None))
        execution_id = getattr(response, "execution_id", None) or ""
        if state is None:
            raise ReceiptIntegrityError(
                "The authoritative persistence provider returned an invalid claim result."
            )
        if state is ClaimState.CONFLICT:
            return ExecutionClaim(
                state=state,
                execution_id=execution_id,
                owner_id=owner_id,
                workflow_id=workflow_id,
                workflow_revision_id=workflow_revision_id,
                idempotency_key=idempotency_key,
                input_digest=input_digest,
            )

        execution = getattr(response, "execution", None)
        stored_digest = getattr(execution, "input_digest", None) or getattr(
            response, "input_digest", None
        )
        if stored_digest != input_digest:
            raise ReceiptIntegrityError(
                "Stored input digest does not match the canonical request digest."
            )
        if not Member4AuthorizedExecutionAdapter._valid_identifier(execution_id):
            raise ReceiptIntegrityError(
                "The durable execution claim has no server-issued run ID."
            )

        record = get_execution(execution_id)
        if record is None:
            raise ReceiptIntegrityError("The claimed execution row is unavailable.")
        expected_fields = {
            "workflow_id": workflow_id,
            "revision_id": workflow_revision_id,
            "idempotency_key": idempotency_key,
            "input_digest": input_digest,
            "case_id": case_id,
            "definition_revision_id": definition_revision_id,
            "definition_digest": definition_digest,
            "baseline_id": baseline_id,
            "baseline_digest": baseline_digest,
            "claim_id": idempotency_key,
        }
        for field_name, expected_value in expected_fields.items():
            if getattr(record, field_name, None) != expected_value:
                raise ReceiptIntegrityError(
                    "The durable execution row does not preserve the authorized "
                    "registered-case association."
                )

        return ExecutionClaim(
            state=state,
            execution_id=execution_id,
            owner_id=owner_id,
            workflow_id=workflow_id,
            workflow_revision_id=workflow_revision_id,
            idempotency_key=idempotency_key,
            input_digest=input_digest,
            case_id=case_id,
            definition_revision_id=definition_revision_id,
            definition_digest=definition_digest,
        )

    def get_registered_case_provenance(
        self,
        principal,
        execution_id: str,
    ) -> Optional[RegisteredClaimProvenance]:
        """Read protected provenance from M1 using M1's exact argument order.

        M4's adapter surface is ``(principal, execution_id)``. M1's public
        signature is ``get_registered_case_provenance(execution_id,
        principal)``; this binding translates the order explicitly.
        """
        provenance_reader = getattr(
            self._service, "get_registered_case_provenance", None
        )
        if not callable(provenance_reader):
            raise ReceiptIntegrityError(
                "The Member 1 service does not provide protected registered-case provenance."
            )
        try:
            provenance = provenance_reader(execution_id, principal)
        except HTTPException as exc:
            if exc.status_code == 404:
                return None
            if exc.status_code == 403:
                raise PermissionError("Execution receipt access denied.") from exc
            raise
        if provenance is None:
            return None
        if not isinstance(provenance, RegisteredClaimProvenance):
            raise ReceiptIntegrityError(
                "The Member 1 service returned malformed protected provenance."
            )
        if provenance.execution_id != execution_id:
            raise ReceiptIntegrityError(
                "Protected provenance belongs to a different execution."
            )
        return provenance

    def persist_terminal(self, claim: ExecutionClaim, report) -> None:
        """Trusted in-process terminal write via M1's execution service.

        This is the sole terminal-evidence writer for authorized execution.
        It is server-side code only and is never routed to ordinary owners.
        """
        status = _status_str(report.status)
        if status not in _TERMINAL_OK:
            raise ReceiptIntegrityError("The runner did not return a terminal status.")

        metrics = jsonable(report.metrics)
        duration_seconds: Optional[float] = None
        if isinstance(metrics, Mapping):
            total_ms = metrics.get("total_duration_ms")
            if isinstance(total_ms, (int, float)):
                duration_seconds = float(total_ms) / 1000.0
        if duration_seconds is None:
            total_ms = getattr(report, "total_duration_ms", None)
            if isinstance(total_ms, (int, float)):
                duration_seconds = float(total_ms) / 1000.0

        result = jsonable(report.result)
        if result is not None and not isinstance(result, Mapping):
            raise ReceiptIntegrityError("The runner result is not a JSON object.")

        token_usage = None
        if isinstance(metrics, Mapping):
            candidate = metrics.get("total_token_usage")
            if isinstance(candidate, Mapping):
                token_usage = dict(candidate)

        update = WorkflowExecutionUpdate(
            status=status,
            output_result=dict(result) if isinstance(result, Mapping) else None,
            error_message=report.error_message,
            error_code=_status_str(report.error_code) if report.error_code is not None else None,
            failed_node_id=report.failed_node_id,
            execution_duration=duration_seconds,
            node_logs=jsonable(report.node_logs),
            metrics=dict(metrics) if isinstance(metrics, Mapping) else None,
            token_usage=token_usage,
        )
        # Exact M1 public signature:
        # update_execution(execution_id, execution_in, *, principal=None,
        #                  trusted_runner=None).
        updated = self._service.update_execution(
            claim.execution_id,
            update,
            trusted_runner=True,
        )
        if updated is None:
            raise ReceiptIntegrityError("The claimed execution row is unavailable.")

    def get_authorized_receipt(self, principal, execution_id: str) -> Optional[M1PersistedReceipt]:
        try:
            # Exact M1 public signature:
            # get_authorized_execution_receipt(execution_id, principal).
            record = self._service.get_authorized_execution_receipt(
                execution_id, principal
            )
        except HTTPException as exc:
            if exc.status_code == 404:
                return None
            if exc.status_code == 403:
                raise PermissionError("Execution receipt access denied.") from exc
            raise

        workflow = record.workflow
        if workflow is None:
            return None
        if getattr(record, "is_trusted", None) is not True:
            raise ReceiptIntegrityError("Persisted receipt is not trusted terminal evidence.")
        stored_digest = record.input_digest
        if not stored_digest:
            raise ReceiptIntegrityError("Persisted receipt has no input digest.")
        if _input_digest(record.input_data or {}) != stored_digest:
            raise ReceiptIntegrityError(
                "Persisted input digest does not match the persisted input payload."
            )
        persisted = M1PersistedReceipt(
            execution_id=record.id,
            owner_id=workflow.owner_id,
            workflow_id=record.workflow_id,
            workflow_revision_id=record.revision_id or "",
            idempotency_key=record.idempotency_key or "",
            input_digest=stored_digest,
            is_trusted=True,
            status=record.status,
            output_result=record.output_data,
            error_message=record.error_message,
            error_code=record.error_code,
            failed_node_id=record.failed_node_id,
            node_logs=record.node_logs,
            metrics=record.metrics,
            # Present only once Member 1 lands the durable case binding
            # columns; absent columns therefore read as unbound (fail closed).
            case_id=getattr(record, "case_id", None),
            definition_revision_id=getattr(record, "definition_revision_id", None),
            definition_digest=getattr(record, "definition_digest", None),
        )
        metrics = persisted.metrics
        if isinstance(metrics, Mapping) and metrics.get("structural_failure") is not None:
            # Structural failure evidence is stored in generic ``metrics`` JSON
            # and is provisional: it is not an approved M1 typed trusted-only
            # persistence contract and cannot authorize automatic repair.
            from app.engine.structural_evidence import (
                verify_structural_failure_against_snapshot,
            )

            revision = (
                self._service.get_revision(record.workflow_id, record.revision_id)
                if record.revision_id
                else None
            )
            if revision is None or not verify_structural_failure_against_snapshot(
                metrics["structural_failure"], revision.snapshot
            ):
                raise ReceiptIntegrityError(
                    "Persisted structural failure evidence does not match the authorized revision graph."
                )
        return persisted


class M4EngineRunner:
    """Dispatch the existing M4 engine, stamping the authorized revision id."""

    def __init__(self, engine=None) -> None:
        if engine is None:
            from app.engine.runner import execution_engine

            engine = execution_engine
        self._engine = engine
        self.dispatch_count = 0

    async def execute(
        self,
        workflow: dict[str, Any],
        inputs: dict[str, Any],
        execution_id: str,
        workflow_revision_id: str,
    ):
        self.dispatch_count += 1
        started = time.perf_counter()
        try:
            report = await self._engine.execute(
                workflow=workflow,
                inputs=inputs,
                execution_id=execution_id,
            )
        except Exception as exc:  # engine-level failures become FAILED evidence
            from app.engine.types import ExecutionEngineError
            from app.schemas.execution import (
                ExecutionMetrics,
                ExecutionReportResponse,
                ExecutionStatus,
            )

            if not isinstance(exc, ExecutionEngineError):
                raise
            workflow_id = workflow.get("id") or workflow.get("metadata", {}).get("id")
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            now = datetime.now(timezone.utc).isoformat()
            structural_failure = build_authoritative_structural_failure(
                workflow,
                exc,
                workflow_id=workflow_id,
                workflow_revision_id=workflow_revision_id,
                execution_id=execution_id,
            )
            failed_edge_id = structural_failure_edge_id(structural_failure)
            return ExecutionReportResponse(
                execution_id=execution_id,
                workflow_id=workflow_id,
                workflow_revision_id=workflow_revision_id,
                status=ExecutionStatus.FAILED,
                start_time=now,
                end_time=now,
                total_duration_ms=elapsed_ms,
                result=None,
                error_message=exc.message,
                error_code=exc.error_code.value
                if isinstance(getattr(exc, "error_code", None), Enum)
                else str(getattr(exc, "error_code", "UNKNOWN_ERROR")),
                failed_node_id=exc.node_id,
                failed_edge_id=failed_edge_id,
                node_logs=[],
                metrics=ExecutionMetrics(
                    execution_id=execution_id,
                    workflow_id=workflow_id,
                    total_duration_ms=elapsed_ms,
                    failed_node_id=exc.node_id,
                    failed_edge_id=failed_edge_id,
                    structural_failure=structural_failure,
                ),
            )
        from app.engine.structural_evidence import strip_untrusted_report_structural_failure

        strip_untrusted_report_structural_failure(report)
        report.workflow_revision_id = workflow_revision_id
        return report


# Isolated candidate execution lives in app.services.member4_candidate_execution
# (imported/re-exported above) so it can run without Member 1 imports.


class _CandidatePolicyRunner:
    """Runner wrapper enforcing candidate policy around the M4 engine runner."""

    def __init__(self, engine=None, policy: Optional[CandidateExecutionPolicy] = None) -> None:
        self._inner = M4EngineRunner(engine)
        self._policy = policy or CandidateExecutionPolicy()

    @property
    def dispatch_count(self) -> int:
        return self._inner.dispatch_count

    def _failed_report(self, workflow, execution_id, workflow_revision_id, message, code):
        from app.schemas.execution import (
            ExecutionMetrics,
            ExecutionReportResponse,
            ExecutionStatus,
        )

        workflow_id = workflow.get("id") or workflow.get("metadata", {}).get("id")
        now = datetime.now(timezone.utc).isoformat()
        return ExecutionReportResponse(
            execution_id=execution_id,
            workflow_id=workflow_id,
            workflow_revision_id=workflow_revision_id,
            status=ExecutionStatus.FAILED,
            start_time=now,
            end_time=now,
            total_duration_ms=0.0,
            result=None,
            error_message=message,
            error_code=code,
            failed_node_id=None,
            node_logs=[],
            metrics=ExecutionMetrics(execution_id=execution_id, workflow_id=workflow_id),
        )

    async def execute(self, workflow, inputs, execution_id, workflow_revision_id):
        assert_candidate_side_effect_safe(workflow)
        import asyncio as _asyncio
        import json as _json

        try:
            report = await _asyncio.wait_for(
                self._inner.execute(workflow, inputs, execution_id, workflow_revision_id),
                timeout=self._policy.timeout_seconds,
            )
        except _asyncio.TimeoutError:
            return self._failed_report(
                workflow,
                execution_id,
                workflow_revision_id,
                "Candidate execution timed out.",
                "EXECUTION_TIMEOUT",
            )
        output_size = len(
            _json.dumps(jsonable(report.result), ensure_ascii=False, allow_nan=False).encode("utf-8")
        )
        if output_size > self._policy.max_output_bytes:
            failed = self._failed_report(
                workflow,
                execution_id,
                workflow_revision_id,
                "Candidate execution output exceeds the maximum size.",
                "OUTPUT_LIMIT_EXCEEDED",
            )
            failed.node_logs = report.node_logs
            failed.metrics = report.metrics
            failed.total_duration_ms = report.total_duration_ms
            return failed
        return report


async def execute_registered_candidate_durable(
    db,
    *,
    principal,
    workflow_id: str,
    candidate_revision_id: str,
    idempotency_key: str,
    inputs: Mapping[str, Any],
    engine=None,
    policy: Optional[CandidateExecutionPolicy] = None,
) -> AuthorizedExecution:
    """Execute a durably registered candidate revision through M1 claim+persist.

    Gates before dispatch: owner authorization + exact immutable revision
    (candidate-aware reader), persisted registered graph-digest verification
    (strict), candidate identity and eligibility, exact candidate-to-source
    revision association, authoritative baseline association, and bounded
    candidate policy (safe nodes, counts, sizes; timeout/output limits in the
    runner wrapper). Execution flows through the production adapter (M1 atomic
    claim, engine, trusted terminal persistence, authorized readback). Active
    production revision and baseline are never modified; the candidate is
    never promoted.
    """
    effective_policy = policy or CandidateExecutionPolicy()
    service = WorkflowService(db)
    reader = M1AuthorizedRevisionReader(
        service, require_registered_graph_digest=True, allow_candidate=True
    )
    revision = reader.get_authorized_revision(
        principal, workflow_id, candidate_revision_id
    )
    if revision is None:
        raise WorkflowRevisionUnavailable(
            "The authorized immutable workflow revision is unavailable."
        )
    if not revision.is_candidate:
        raise PermissionError("Revision is not a registered candidate revision.")
    if revision.is_active or revision.is_verified:
        raise PermissionError(
            "An active or verified revision is not an executable candidate."
        )
    source_revision_id = getattr(revision, "source_revision_id", None)
    if not Member4AuthorizedExecutionAdapter._valid_identifier(source_revision_id):
        raise WorkflowRevisionUnavailable(
            "The authorized candidate source revision is unavailable."
        )
    source = reader.get_authorized_revision(principal, workflow_id, source_revision_id)
    if (
        source is None
        or source.id != source_revision_id
        or source.workflow_id != workflow_id
        or source.is_candidate
    ):
        raise WorkflowRevisionUnavailable(
            "The authorized candidate source revision is unavailable."
        )
    # The expected digest for both revisions comes from M1's independent
    # graph_digest column (the reader ran with require_registered_graph_digest).
    _authoritative_graph_digest(revision)
    _authoritative_graph_digest(source)
    if _canonical_baseline_reference(revision) != _canonical_baseline_reference(source):
        raise WorkflowRevisionUnavailable(
            "The candidate does not preserve the authorized requirements baseline."
        )
    enforce_candidate_graph_policy(revision.snapshot, inputs, effective_policy)
    adapter = Member4AuthorizedExecutionAdapter(
        revisions=_PinnedRevisionReader(revision),
        receipts=M1ExecutionReceiptStore(service, inputs=inputs),
        runner=_CandidatePolicyRunner(engine, effective_policy),
    )
    return await adapter.execute(
        principal=principal,
        workflow_id=workflow_id,
        workflow_revision_id=candidate_revision_id,
        idempotency_key=idempotency_key,
        inputs=inputs,
    )


def registered_candidate_case_idempotency_key(
    scope: RecoveryScope, candidate_revision_id: str, case_id: str
) -> str:
    """Deterministic server-derived claim key for one registered case on a candidate.

    Includes the original recovery scope, the authorized candidate revision and
    the case ID. Therefore the candidate claim can never collide with the
    original registered-case row for the same case/run, and a changed
    candidate/input/definition under the same key surfaces as a durable claim
    CONFLICT instead of a second execution.
    """
    if not Member4AuthorizedExecutionAdapter._valid_identifier(case_id):
        raise ReceiptIntegrityError("A valid registered case ID is required.")
    if not Member4AuthorizedExecutionAdapter._valid_identifier(candidate_revision_id):
        raise ReceiptIntegrityError("A valid candidate revision ID is required.")
    material = "\x1f".join(
        (
            scope.workflow_id,
            scope.workflow_revision_id,
            scope.execution_run_id,
            candidate_revision_id,
            case_id,
        )
    )
    return "m4candcase:" + hashlib.sha256(material.encode("utf-8")).hexdigest()


async def execute_registered_candidate_case_durable(
    db,
    *,
    lookup: Optional[RegisteredCaseLookup],
    principal,
    scope: RecoveryScope,
    baseline_id: str,
    baseline_digest: str,
    case_id: str,
    definition_digest: str,
    candidate_revision_id: str,
    engine=None,
    policy: Optional[CandidateExecutionPolicy] = None,
) -> AuthorizedExecution:
    """Execute one registered case on an authorized candidate revision.

    This is a distinct, explicit M4-owned entry point. The ordinary
    ``execute_registered_case`` keeps rejecting candidate revisions. This path
    combines the existing candidate authorization gates with the existing
    protected registered-case binding over the single M1 ledger:

    * the registered case is resolved only through the trusted M5 lookup and
      matched against the original scope and original baseline identity;
    * the candidate revision is authorized with the candidate-aware reader,
      must be a distinct non-active, non-verified registered candidate, and
      its immutable source revision must be the authorized original failed
      revision named by ``scope.workflow_revision_id``. Both immutable
      revisions are authorized and their registered graph digests verified.
      The candidate must preserve the exact baseline of the original failed
      revision and the registered case baseline, and must pass the candidate
      graph policy;
    * the registry-returned input payload is the only input and its digest is
      recomputed independently;
    * the claim is atomically bound to case_id, definition_revision_id and
      definition_digest in the same M1 execution ledger, with protected claim
      provenance and durable authorized readback.

    No Member 1 schema or contract change is used.
    """
    context = resolve_registered_case_for_execution(
        lookup=lookup,
        principal=principal,
        scope=scope,
        baseline_id=baseline_id,
        baseline_digest=baseline_digest,
        case_id=case_id,
        definition_digest=definition_digest,
    )
    effective_policy = policy or CandidateExecutionPolicy()
    service = WorkflowService(db)
    reader = M1AuthorizedRevisionReader(
        service, require_registered_graph_digest=True, allow_candidate=True
    )
    original_revision_id = getattr(scope, "workflow_revision_id", None)
    if not Member4AuthorizedExecutionAdapter._valid_identifier(original_revision_id):
        raise WorkflowRevisionUnavailable(
            "The authorized original failed revision is unavailable."
        )
    if not Member4AuthorizedExecutionAdapter._valid_identifier(candidate_revision_id):
        raise WorkflowRevisionUnavailable(
            "The authorized immutable workflow revision is unavailable."
        )
    revision = reader.get_authorized_revision(
        principal, scope.workflow_id, candidate_revision_id
    )
    if (
        revision is None
        or revision.id != candidate_revision_id
        or revision.workflow_id != scope.workflow_id
    ):
        raise WorkflowRevisionUnavailable(
            "The authorized immutable workflow revision is unavailable."
        )
    if not revision.is_candidate:
        raise PermissionError("Revision is not a registered candidate revision.")
    if revision.is_active or revision.is_verified:
        raise PermissionError(
            "An active or verified revision is not an executable candidate."
        )
    if candidate_revision_id == original_revision_id:
        raise WorkflowRevisionUnavailable(
            "The candidate revision must be distinct from the original failed revision."
        )
    source_revision_id = getattr(revision, "source_revision_id", None)
    if not Member4AuthorizedExecutionAdapter._valid_identifier(source_revision_id):
        raise WorkflowRevisionUnavailable(
            "The authorized candidate source revision is unavailable."
        )
    # The candidate source must be the exact authorized original failed
    # revision. A candidate sourced from any other revision (including a
    # different current active revision) is rejected before claim/dispatch.
    if source_revision_id != original_revision_id:
        raise WorkflowRevisionUnavailable(
            "The candidate source revision does not match the original failed revision."
        )
    original = reader.get_authorized_revision(
        principal, scope.workflow_id, original_revision_id
    )
    if (
        original is None
        or original.id != original_revision_id
        or original.workflow_id != scope.workflow_id
        or original.is_candidate
    ):
        raise WorkflowRevisionUnavailable(
            "The authorized original failed revision is unavailable."
        )
    _authoritative_graph_digest(revision)
    _authoritative_graph_digest(original)
    if _canonical_baseline_reference(revision) != _canonical_baseline_reference(
        original
    ):
        raise WorkflowRevisionUnavailable(
            "The candidate does not preserve the authorized requirements baseline."
        )
    if _canonical_baseline_reference(revision) != (baseline_id, baseline_digest):
        raise WorkflowRevisionUnavailable(
            "The candidate does not preserve the registered case baseline."
        )

    binding = RegisteredCaseBinding(
        case_id=_context_field(context, "case_id"),
        definition_revision_id=_require_definition_revision_id(
            _context_field(context, "definition_revision_id")
        ),
        definition_digest=_context_field(context, "definition_digest"),
    )
    if (context.workflow_id, context.workflow_revision_id) != (
        scope.workflow_id,
        scope.workflow_revision_id,
    ):
        raise ReceiptIntegrityError(
            "Registered case context does not match the authorized scope."
        )
    if (context.baseline_id, context.baseline_digest) != (baseline_id, baseline_digest):
        raise ReceiptIntegrityError(
            "Registered case context does not match the authorized baseline."
        )
    payload = copy.deepcopy(dict(_context_field(context, "input_payload")))
    if _input_digest(payload) != _context_field(context, "input_digest"):
        raise ReceiptIntegrityError("Registered case input digest does not match its payload.")

    enforce_candidate_graph_policy(revision.snapshot, payload, effective_policy)
    adapter = Member4AuthorizedExecutionAdapter(
        revisions=_PinnedRevisionReader(revision),
        receipts=M1ExecutionReceiptStore(service, inputs=payload),
        runner=_CandidatePolicyRunner(engine, effective_policy),
    )
    return await adapter.execute(
        principal=principal,
        workflow_id=scope.workflow_id,
        workflow_revision_id=candidate_revision_id,
        idempotency_key=registered_candidate_case_idempotency_key(
            scope, candidate_revision_id, binding.case_id
        ),
        inputs=payload,
        registered_case=binding,
    )


class RegisteredCaseLookup(Protocol):
    """Structural view of Member 5's trusted registry lookup.

    The real implementation is ``RegisteredTestCaseLookup``
    (``app.services.testing.registered_case_registry``, Member 5). M4 does
    not import or duplicate it; any object with this method satisfies the
    protocol. The returned context is duck-typed with fields: ``case_id``,
    ``definition_revision_id`` (authoritative immutable revision identity),
    ``workflow_id``, ``workflow_revision_id``, ``baseline_id``,
    ``baseline_digest``, ``definition_digest``, ``input_digest``,
    ``input_payload``, ``typed_assertions``.
    """

    def resolve_registered_case(
        self,
        principal,
        scope: RecoveryScope,
        *,
        baseline_id: str,
        baseline_digest: str,
        case_id: str,
        definition_digest: str,
    ): ...


_MISSING_CONTEXT_FIELD = object()


def _context_field(context: Any, name: str) -> Any:
    value = getattr(context, name, _MISSING_CONTEXT_FIELD)
    if value is _MISSING_CONTEXT_FIELD or value is None:
        raise ReceiptIntegrityError("Registered case context is incomplete.")
    return value


def _require_definition_revision_id(value: Any) -> str:
    """Require the exact authoritative definition revision identity.

    The value comes from the authoritative Member 5 context and is never
    derived from the case ID or definition digest.
    """
    if not Member4AuthorizedExecutionAdapter._valid_definition_revision_id(value):
        raise ReceiptIntegrityError(
            "A valid registered definition revision ID is required."
        )
    return value


def resolve_registered_case_for_execution(
    *,
    lookup: Optional[RegisteredCaseLookup],
    principal,
    scope: RecoveryScope,
    baseline_id: str,
    baseline_digest: str,
    case_id: str,
    definition_digest: str,
) -> Any:
    """Resolve and independently validate a trusted registered case.

    Fail-closed preflight only: authenticates the principal, requires a
    lookup, rejects a missing context, validates every identity/baseline/
    case/digest field against the requested scope, and recomputes the
    canonical input digest from the returned payload. No claim is made and
    nothing is dispatched by this function. Client-supplied payloads and
    digests play no part — the registry-returned payload is the only
    candidate input, digest-verified here.
    """
    subject_id = Member4AuthorizedExecutionAdapter._subject_id(principal)
    _canonical_digest(
        baseline_digest, "A canonical SHA-256 baseline digest is required."
    )
    _canonical_digest(
        definition_digest, "A canonical SHA-256 definition digest is required."
    )
    if lookup is None or not callable(getattr(lookup, "resolve_registered_case", None)):
        raise PermissionError("Registered case lookup is unavailable.")
    context = lookup.resolve_registered_case(
        principal,
        scope,
        baseline_id=baseline_id,
        baseline_digest=baseline_digest,
        case_id=case_id,
        definition_digest=definition_digest,
    )
    if context is None:
        raise PermissionError("Registered case unavailable for this scope.")

    expected = {
        "workflow_id": scope.workflow_id,
        "workflow_revision_id": scope.workflow_revision_id,
        "baseline_id": baseline_id,
        "baseline_digest": baseline_digest,
        "case_id": case_id,
        "definition_digest": definition_digest,
    }
    for field_name, expected_value in expected.items():
        actual = _context_field(context, field_name)
        if actual != expected_value:
            raise ReceiptIntegrityError(
                "Registered case context does not match the authorized scope."
            )
        if field_name in ("baseline_digest", "definition_digest"):
            # A provider echoing a malformed value must still be rejected;
            # matching malformed caller and provider values are not canonical.
            _canonical_digest(
                actual, "A canonical SHA-256 registered-case digest is required."
            )
    # Authoritative immutable definition revision identity from the M5 context.
    # Missing, empty or malformed values fail closed before any claim/dispatch.
    _require_definition_revision_id(_context_field(context, "definition_revision_id"))
    payload = _context_field(context, "input_payload")
    if not isinstance(payload, Mapping):
        raise ReceiptIntegrityError("Registered case payload is not a JSON object.")
    context_digest = _context_field(context, "input_digest")
    if (
        not isinstance(context_digest, str)
        or len(context_digest) != 64
        or any(c not in "0123456789abcdef" for c in context_digest)
        or _input_digest(copy.deepcopy(dict(payload))) != context_digest
    ):
        raise ReceiptIntegrityError(
            "Registered case input digest does not match its payload."
        )
    _context_field(context, "typed_assertions")
    _ = subject_id  # authenticated subject validated via _subject_id above
    return context


def registered_case_idempotency_key(scope: RecoveryScope, case_id: str) -> str:
    """Deterministic server-derived claim key for one registered case run.

    Material is the original recovery scope plus the case ID — deliberately
    *not* the definition digest or input digest, so a changed definition or
    input under the same case/run surfaces as a durable claim CONFLICT instead
    of silently creating a second execution. Exact replay reuses the row.
    """
    if not Member4AuthorizedExecutionAdapter._valid_identifier(case_id):
        raise ReceiptIntegrityError("A valid registered case ID is required.")
    return registered_case_claim_key(
        scope.workflow_id, scope.workflow_revision_id, scope.execution_run_id, case_id
    )


def _registered_case_revision(
    revisions: AuthorizedRevisionReader,
    *,
    principal,
    workflow_id: str,
    workflow_revision_id: str,
    baseline_id: str,
    baseline_digest: str,
) -> Any:
    """Authorize and pin the exact immutable revision for a registered case.

    Requires an independently registered graph digest (never one derived from
    the snapshot), an exact canonical baseline association, and an authorized
    original (non-candidate) revision. No claim or dispatch happens here.
    """
    revision = revisions.get_authorized_revision(
        principal, workflow_id, workflow_revision_id
    )
    if (
        revision is None
        or getattr(revision, "id", None) != workflow_revision_id
        or getattr(revision, "workflow_id", None) != workflow_id
        or not isinstance(getattr(revision, "snapshot", None), Mapping)
        or not revision.snapshot
    ):
        raise WorkflowRevisionUnavailable(
            "The authorized immutable workflow revision is unavailable."
        )
    if bool(getattr(revision, "is_candidate", False)):
        raise WorkflowRevisionUnavailable(
            "A registered case requires an authorized original revision."
        )
    _authoritative_graph_digest(revision)
    if _canonical_baseline_reference(revision) != (baseline_id, baseline_digest):
        raise WorkflowRevisionUnavailable(
            "The authorized baseline association does not match the registered case."
        )
    return revision


async def execute_registered_case(
    *,
    lookup: Optional[RegisteredCaseLookup],
    principal,
    scope: RecoveryScope,
    baseline_id: str,
    baseline_digest: str,
    case_id: str,
    definition_digest: str,
    receipts: Optional[RegisteredCasePersistenceProvider] = None,
    revisions: Optional[AuthorizedRevisionReader] = None,
    runner: Optional[ExecutionRunner] = None,
) -> AuthorizedExecution:
    """Case-bound execution boundary over the single M1 ledger.

    Resolution and validation always run first (trusted registry context only;
    no caller-supplied payload or digest is accepted). Execution proceeds only
    when the injected store actually implements atomic claim-time case binding;
    otherwise this refuses to claim or dispatch.

    ``receipts`` must be the same execution receipt store used for ordinary
    execution — this function never creates a second ledger. ``revisions`` is
    the authorized immutable-revision reader and ``runner`` the M4 engine
    runner; production wiring composes them, no HTTP route installs them.
    """
    context = resolve_registered_case_for_execution(
        lookup=lookup,
        principal=principal,
        scope=scope,
        baseline_id=baseline_id,
        baseline_digest=baseline_digest,
        case_id=case_id,
        definition_digest=definition_digest,
    )
    if receipts is None or not callable(getattr(receipts, "claim_registered_case", None)):
        raise ReceiptIntegrityError(
            "Case-bound execution requires approved durable receipt binding "
            "(case_id/definition_revision_id/definition_digest persistence); "
            "refusing to dispatch."
        )
    if not callable(getattr(receipts, "get_registered_case_provenance", None)):
        raise ReceiptIntegrityError(
            "Case-bound execution requires protected registered-case claim provenance; "
            "refusing to dispatch."
        )
    if revisions is None or not callable(
        getattr(revisions, "get_authorized_revision", None)
    ):
        raise ReceiptIntegrityError(
            "Case-bound execution requires an authorized immutable revision reader; "
            "refusing to dispatch."
        )

    # Correction 2: establish the authoritative graph and baseline association
    # before any claim. The pinned reader guarantees the adapter dispatches the
    # exact revision whose digest and baseline were verified here.
    revision = _registered_case_revision(
        revisions,
        principal=principal,
        workflow_id=scope.workflow_id,
        workflow_revision_id=scope.workflow_revision_id,
        baseline_id=baseline_id,
        baseline_digest=baseline_digest,
    )

    binding = RegisteredCaseBinding(
        case_id=_context_field(context, "case_id"),
        definition_revision_id=_require_definition_revision_id(
            _context_field(context, "definition_revision_id")
        ),
        definition_digest=_context_field(context, "definition_digest"),
    )
    if (context.workflow_id, context.workflow_revision_id) != (
        scope.workflow_id,
        scope.workflow_revision_id,
    ):
        raise ReceiptIntegrityError(
            "Registered case context does not match the authorized scope."
        )
    if (context.baseline_id, context.baseline_digest) != (baseline_id, baseline_digest):
        raise ReceiptIntegrityError(
            "Registered case context does not match the authorized baseline."
        )
    payload = copy.deepcopy(dict(_context_field(context, "input_payload")))
    # Independent recomputation: the registry payload must hash to the digest
    # the registry and claim will both be bound to.
    if _input_digest(payload) != _context_field(context, "input_digest"):
        raise ReceiptIntegrityError("Registered case input digest does not match its payload.")

    adapter = Member4AuthorizedExecutionAdapter(
        revisions=_PinnedRevisionReader(revision),
        receipts=receipts,
        runner=runner if runner is not None else M4EngineRunner(),
    )
    return await adapter.execute(
        principal=principal,
        workflow_id=scope.workflow_id,
        workflow_revision_id=scope.workflow_revision_id,
        idempotency_key=registered_case_idempotency_key(scope, binding.case_id),
        inputs=payload,
        registered_case=binding,
    )


def build_authorized_execution_adapter(
    db,
    *,
    inputs: Mapping[str, Any],
    engine=None,
    require_registered_graph_digest: bool = False,
) -> Member4AuthorizedExecutionAdapter:
    """Compose the adapter over M1 services for one authorized request."""
    service = WorkflowService(db)
    return Member4AuthorizedExecutionAdapter(
        revisions=M1AuthorizedRevisionReader(
            service,
            require_registered_graph_digest=require_registered_graph_digest,
        ),
        receipts=M1ExecutionReceiptStore(service, inputs=inputs),
        runner=M4EngineRunner(engine),
    )

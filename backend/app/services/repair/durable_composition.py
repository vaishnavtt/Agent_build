"""Request-scoped adapters over host-owned durable recovery services."""

from collections.abc import Callable
from dataclasses import dataclass
from inspect import getattr_static
from typing import Protocol

from fastapi import Request

from app.core.security import VerifiedPrincipal
from app.schemas.repair import MAX_AUTOMATIC_REPAIR_ATTEMPTS, VerificationResult, VerificationStatus
from app.schemas.workflow import WorkflowCandidateRevisionCreate
from app.services.member4_candidate_execution import assert_candidate_side_effect_safe
from app.services.repair.consumer_adapter import _baseline
from app.services.repair.graph_policy import canonical, fingerprint, read_graph
from app.services.repair.history import HistoryPage, HistorySource
from app.services.repair.recovery_contracts import (
    AttemptReservation, AttemptStatus, BaselineTest, CandidateEvidence, DurableAttempts, RecoveryAttempt,
    RecoveryRecorder, RecoveryResult, RecoveryScope, RecoveryStatus, RecoveryVerification, RevisionLifecycle,
    RevisionReference, RevisionUpdate, VerificationBaseline, match_verification,
)
from app.services.repair.revision_policies import BaselineBindingReader
from app.services.repair.service import WorkflowSnapshot
from app.services.repair.structural import Member5StructuralValidation
from app.services.workflow_service import WorkflowService


def _require_methods(provider: object, *names: str) -> None:
    if any(not callable(getattr_static(provider, name, None)) for name in names):
        raise ValueError("A durable provider is missing required callable methods.")


class RecoveryWriteScope(Protocol):
    def __call__(self, scope: RecoveryScope, *, require_active: bool) -> bool: ...


class ScopedRecoveryLedger:
    """Guard writes to the existing ledger for one recovery invocation."""

    def __init__(
        self, scope: RecoveryScope, authorize: RecoveryWriteScope, attempts: DurableAttempts, recorder: RecoveryRecorder,
        *, verify_attempt: Callable[[str, VerificationResult], bool] | None = None,
    ) -> None:
        self.scope = scope
        self._authorize = authorize
        if not callable(authorize):
            raise ValueError("Durable writes require a scoped authorizer.")
        _require_methods(attempts, "begin", "reserve", "finish")
        _require_methods(recorder, "record_attempt", "record_outcome")
        self._attempts = attempts
        self._recorder = recorder
        self._verify_attempt = verify_attempt
        self._claimed = False
        # These are receipts for this invocation's provider calls. The provider
        # owns attempt counts, replay decisions and concurrent reservation.
        self._reserved: set[int] = set()
        self._closed = False

    @property
    def last_reservation(self) -> int | None:
        return max(self._reserved, default=None) if self._claimed and not self._closed else None

    def begin(self, scope: RecoveryScope) -> AttemptReservation:
        if self._claimed or self._closed:
            return AttemptReservation.CONFLICT
        if not self._allows(scope, require_active=True):
            return AttemptReservation.UNAVAILABLE
        result = self._attempts.begin(scope)
        self._claimed = result is AttemptReservation.RESERVED
        return result

    def reserve(self, scope: RecoveryScope, number: int, *, limit: int) -> AttemptReservation:
        if type(number) is not int or type(limit) is not int or limit != MAX_AUTOMATIC_REPAIR_ATTEMPTS:
            return AttemptReservation.UNAVAILABLE
        if not 1 <= number <= limit:
            return AttemptReservation.LIMIT_REACHED
        if not self._allows(scope, require_active=True):
            return AttemptReservation.UNAVAILABLE
        if not self._claimed or self._closed or number != (self.last_reservation or 0) + 1:
            return AttemptReservation.CONFLICT
        result = self._attempts.reserve(scope, number, limit=limit)
        if result is AttemptReservation.RESERVED:
            self._reserved.add(number)
        return result

    def finish(self, scope: RecoveryScope, result: RecoveryResult) -> None:
        if scope != self.scope:
            raise PermissionError("The terminal outcome is outside this recovery.")
        self._validate_outcome(result)
        self._attempts.finish(scope, result)
        self._closed = True

    def record_attempt(self, original: RevisionReference, execution_run_id: str, attempt: RecoveryAttempt) -> None:
        self._require_claim(original, execution_run_id)
        if attempt.number not in self._reserved:
            raise PermissionError("No confirmed reservation for this attempt.")
        self._require_attempt_proof(attempt)
        self._recorder.record_attempt(original, execution_run_id, attempt)

    def record_outcome(self, result: RecoveryResult) -> None:
        self._validate_outcome(result)
        self._recorder.record_outcome(result)

    def _validate_outcome(self, result: RecoveryResult) -> None:
        self._require_claim(result.original_revision, result.execution_run_id)
        if tuple(attempt.number for attempt in result.attempts) != tuple(sorted(self._reserved)):
            raise PermissionError("The terminal outcome does not match confirmed reservations.")

        for attempt in result.attempts:
            self._require_attempt_proof(attempt)
        if (
            (result.status is RecoveryStatus.PROMOTED or result.promotion is RevisionUpdate.CONFIRMED)
            and not any(attempt.status is AttemptStatus.VERIFIED for attempt in result.attempts)
        ):
            raise PermissionError("A promotion requires a durably verified attempt.")

    def _require_attempt_proof(self, attempt: RecoveryAttempt) -> None:
        verification = attempt.verification
        if attempt.status is AttemptStatus.VERIFIED or (
            verification is not None and verification.status is VerificationStatus.PASSED
        ):
            if (
                attempt.status is not AttemptStatus.VERIFIED or attempt.candidate is None or verification is None
                or self._verify_attempt is None
                or self._verify_attempt(attempt.candidate.revision_id, verification) is not True
            ):
                raise PermissionError("A passing recovery attempt requires durable assertion proof.")

    def _require_claim(self, original: RevisionReference, execution_run_id: str) -> None:
        if (
            (original.workflow_id, original.revision_id, execution_run_id)
            != (self.scope.workflow_id, self.scope.workflow_revision_id, self.scope.execution_run_id)
            or not self._claimed or self._closed or not self._allows(self.scope, require_active=False)
        ):
            raise PermissionError("No authorized recovery claim for this write.")

    def _allows(self, scope: RecoveryScope, *, require_active: bool) -> bool:
        return scope == self.scope and self._authorize(scope, require_active=require_active) is True


class ScopedCandidateRegistrar:
    """Register exactly one detached candidate per confirmed attempt with M1."""

    def __init__(
        self,
        workflows: WorkflowService,
        principal: VerifiedPrincipal,
        ledger: ScopedRecoveryLedger,
        authorize: RecoveryWriteScope,
        structural: Member5StructuralValidation,
        *,
        read_baseline_binding: BaselineBindingReader,
    ) -> None:
        if not callable(authorize) or not callable(read_baseline_binding):
            raise ValueError("Candidate registration requires scope and baseline authorities.")
        _require_methods(workflows, "get_authorized_revision", "register_candidate_revision")
        _require_methods(structural, "check", "inspect_candidate")
        self._workflows = workflows
        self._principal = principal
        self.ledger = ledger
        self._authorize = authorize
        self._structural = structural
        self._read_baseline_binding = read_baseline_binding
        self._last_registration: int | None = None

    def register(self, candidate: WorkflowSnapshot) -> WorkflowSnapshot | None:
        scope = self.ledger.scope
        attempt = self.ledger.last_reservation
        if (
            candidate.workflow_id != scope.workflow_id or attempt is None or attempt == self._last_registration
            or self._authorize(scope, require_active=True) is not True
        ):
            return None
        principal = self._principal
        source = self._workflows.get_authorized_revision(
            scope.workflow_id, scope.workflow_revision_id, principal, require_graph_digest=True,
        )
        graph = read_graph(candidate)
        pair = _baseline(source.snapshot)
        if (
            source.is_candidate or fingerprint(source.snapshot) != source.graph_digest
            or pair is None or _baseline(graph) != pair
            or source.requirements_baseline != dict(zip(("baseline_id", "baseline_digest"), pair))
            or self._read_baseline_binding(principal, scope.workflow_id, source.id) != pair
            or fingerprint(graph) == source.graph_digest
        ):
            return None
        assert_candidate_side_effect_safe(graph)
        if self._structural.check(candidate) is not VerificationStatus.PASSED:
            return None
        expected_digest = fingerprint(graph)
        # An ambiguous host write must not be replayed as a second registration.
        self._last_registration = attempt
        registered = self._workflows.register_candidate_revision(
            scope.workflow_id,
            WorkflowCandidateRevisionCreate(
                snapshot=graph,
                source_revision_id=source.id,
                expected_graph_digest=expected_digest,
                requirements_baseline=source.requirements_baseline,
            ),
            principal=principal,
        )
        if (
            registered.workflow_id != scope.workflow_id or registered.id == source.id
            or registered.is_candidate is not True or registered.is_active or registered.is_verified
            or registered.source_revision_id != source.id or registered.graph_digest != expected_digest
            or fingerprint(registered.snapshot) != expected_digest
            or registered.requirements_baseline != source.requirements_baseline
            or self._read_baseline_binding(principal, scope.workflow_id, registered.id) != pair
            or self._authorize(scope, require_active=True) is not True
        ):
            return None
        return WorkflowSnapshot(scope.workflow_id, registered.id, canonical(registered.snapshot))


@dataclass(frozen=True)
class DurableCandidateProof:
    """An authorized readback of committed verification for one exact candidate."""

    scope: RecoveryScope
    candidate_graph_digest: str
    evidence: CandidateEvidence
    assertion_records: tuple[tuple[BaselineTest, str], ...]


class ScopedDurableVerifier:
    """Require the host's protected assertion readback before crediting a pass."""

    def __init__(
        self,
        scope: RecoveryScope,
        verifier: RecoveryVerification,
        read_proof: Callable[[RecoveryScope, str], DurableCandidateProof | None],
    ) -> None:
        self.scope = scope
        if not callable(read_proof):
            raise ValueError("A protected durable verification reader is required.")
        _require_methods(verifier, "get_baseline", "verify")
        self._verifier = verifier
        self._read_proof = read_proof
        self._verified: tuple[WorkflowSnapshot, DurableCandidateProof] | None = None
        self._baseline: VerificationBaseline | None = None

    def get_baseline(self, workflow_id: str, revision_id: str, execution_run_id: str) -> VerificationBaseline | None:
        if (workflow_id, revision_id, execution_run_id) != (
            self.scope.workflow_id, self.scope.workflow_revision_id, self.scope.execution_run_id,
        ):
            return None
        baseline = self._verifier.get_baseline(workflow_id, revision_id, execution_run_id)
        if baseline is None or (
            baseline.workflow_id, baseline.workflow_revision_id, baseline.execution_run_id
        ) != (workflow_id, revision_id, execution_run_id):
            return None
        if self._baseline is not None and baseline != self._baseline:
            return None
        self._baseline = baseline
        return baseline

    def verify(self, candidate: WorkflowSnapshot, baseline: VerificationBaseline) -> CandidateEvidence | None:
        self._verified = None
        scope = self.scope
        if candidate.workflow_id != scope.workflow_id or candidate.revision_id == scope.workflow_revision_id:
            return None
        if baseline != self.get_baseline(scope.workflow_id, scope.workflow_revision_id, scope.execution_run_id):
            return None
        evidence = self._verifier.verify(candidate, baseline)
        if evidence is None or evidence.candidate_workflow_id != scope.workflow_id or evidence.baseline != baseline:
            return None
        result = match_verification(evidence.result, candidate.revision_id, baseline)
        if result is None:
            return None
        if result.status is not VerificationStatus.PASSED:
            return evidence
        proof = self._read_proof(scope, candidate.revision_id)
        if (
            not isinstance(proof, DurableCandidateProof) or proof.scope != scope
            or proof.candidate_graph_digest != fingerprint(read_graph(candidate))
            or proof.evidence != evidence
        ):
            return None
        if not self._complete_records(proof):
            return None
        self._verified = candidate, proof
        return evidence

    def confirm(self, candidate: WorkflowSnapshot) -> bool:
        if self._verified is None or self._verified[0] != candidate:
            return False
        proof = self._read_proof(self.scope, candidate.revision_id)
        return isinstance(proof, DurableCandidateProof) and proof == self._verified[1]


    def confirm_stored(self, candidate_revision_id: str, result: VerificationResult) -> bool:
        """Confirm history against durable proof, never a reconstructed pass summary."""
        scope = self.scope
        baseline = self.get_baseline(scope.workflow_id, scope.workflow_revision_id, scope.execution_run_id)
        proof = self._read_proof(scope, candidate_revision_id)
        if baseline is None or not isinstance(proof, DurableCandidateProof) or proof.scope != scope:
            return False
        return (
            proof.evidence.candidate_workflow_id == scope.workflow_id
            and proof.evidence.baseline == baseline
            and match_verification(proof.evidence.result, candidate_revision_id, baseline) == result
            and result.status is VerificationStatus.PASSED
            and self._complete_records(proof)
        )

    @staticmethod
    def _complete_records(proof: DurableCandidateProof) -> bool:
        baseline = proof.evidence.baseline
        expected_cases = set(baseline.failed_tests + baseline.regression_tests)
        records = proof.assertion_records
        identifiers = {
            record_id for _, record_id in records
            if isinstance(record_id, str) and record_id and record_id == record_id.strip()
        }
        return (
            bool(baseline.failed_tests)
            and {test for test, _ in records} == expected_cases
            and len(identifiers) == len(records) == len(expected_cases)
        )


class ScopedRecoveryHistory:
    """Keep unproven positive results out of authorized history."""

    def __init__(self, source: HistorySource, verifier: ScopedDurableVerifier) -> None:
        _require_methods(source, "read")
        self._source = source
        self.verifier = verifier

    def read(self, request: Request, scope: RecoveryScope, offset: int, limit: int) -> HistoryPage | None:
        if scope != self.verifier.scope:
            raise PermissionError("Recovery history is outside the authorized scope.")
        page = self._source.read(request, scope, offset, limit)
        if page is None:
            return None
        for record in page.records:
            for attempt in record.result.attempts:
                if attempt.status is AttemptStatus.VERIFIED or (
                    attempt.verification is not None and attempt.verification.status is VerificationStatus.PASSED
                ):
                    if (
                        attempt.candidate is None or attempt.verification is None
                        or not self.verifier.confirm_stored(attempt.candidate.revision_id, attempt.verification)
                    ):
                        raise ValueError("Verified recovery history has no durable assertion proof.")
        return page

class ScopedRevisionLifecycle:
    """Guard the host's atomic promote/restore operations."""

    def __init__(
        self,
        verifier: ScopedDurableVerifier,
        authorize: RecoveryWriteScope,
        lifecycle: RevisionLifecycle,
        *,
        authorize_restore: Callable[[RecoveryScope, WorkflowSnapshot], bool],
    ) -> None:
        self.verifier = verifier
        self._authorize = authorize
        if not callable(authorize) or not callable(authorize_restore):
            raise ValueError("Revision lifecycle requires scope and restore authorities.")
        _require_methods(lifecycle, "promote_candidate", "find_last_working_snapshot", "restore_snapshot")
        self._lifecycle = lifecycle
        self._authorize_restore = authorize_restore

    def promote_candidate(self, candidate: WorkflowSnapshot, *, expected_revision_id: str) -> RevisionUpdate:
        scope = self.verifier.scope
        if not self._in_scope(candidate, expected_revision_id) or not self.verifier.confirm(candidate):
            return RevisionUpdate.FAILED
        if self._authorize(scope, require_active=True) is not True:
            return RevisionUpdate.CONFLICT
        return self._lifecycle.promote_candidate(candidate, expected_revision_id=expected_revision_id)

    def find_last_working_snapshot(self, workflow_id: str) -> WorkflowSnapshot | None:
        scope = self.verifier.scope
        if workflow_id != scope.workflow_id or self._authorize(scope, require_active=True) is not True:
            return None
        snapshot = self._lifecycle.find_last_working_snapshot(workflow_id)
        if (
            snapshot is None or not self._in_scope(snapshot, scope.workflow_revision_id)
            or self._authorize_restore(scope, snapshot) is not True
        ):
            return None
        return snapshot

    def restore_snapshot(self, snapshot: WorkflowSnapshot, *, expected_revision_id: str) -> RevisionUpdate:
        if not self._in_scope(snapshot, expected_revision_id):
            return RevisionUpdate.FAILED
        if self.find_last_working_snapshot(snapshot.workflow_id) != snapshot:
            return RevisionUpdate.FAILED
        return self._lifecycle.restore_snapshot(snapshot, expected_revision_id=expected_revision_id)

    def _in_scope(self, snapshot: WorkflowSnapshot, expected_revision_id: str) -> bool:
        scope = self.verifier.scope
        return (
            snapshot.workflow_id == scope.workflow_id
            and expected_revision_id == scope.workflow_revision_id
            and snapshot.revision_id != expected_revision_id
        )

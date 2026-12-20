"""Provider-backed Reliability Lab orchestration; production composition stays fail-closed."""
from dataclasses import dataclass
from typing import Protocol

from app.services.member4_execution_adapter import ExecutionIntegrationError, HostPrincipal
from app.services.repair.receipt_verification import VerificationEvidenceSource
from app.services.repair.receipt_verification import TerminalReceiptAssertions
from app.services.repair.recovery_contracts import RecoveryScope
from app.services.testing.registered_case_registry import RegisteredTestCaseLookup, RegisteredTestCaseContext


@dataclass(frozen=True)
class AssertionPersistenceAcknowledgment:
    principal_id: str
    workflow_id: str
    workflow_revision_id: str
    baseline_id: str
    baseline_digest: str
    case_id: str
    definition_digest: str
    input_digest: str
    execution_id: str
    outcomes: tuple[tuple[str, bool], ...]
    accepted: bool


class AssertionResultStore(Protocol):
    """M1-owned durable store boundary; implementations must be conflict-safe."""
    def persist(self, principal: HostPrincipal, context: RegisteredTestCaseContext,
                execution_id: str, outcomes: tuple[tuple[str, bool], ...]) -> AssertionPersistenceAcknowledgment | None: ...


@dataclass(frozen=True)
class RegisteredScenario:
    case_id: str
    definition_digest: str
    input_digest: str
    input_payload: dict
    typed_assertions: tuple
    category: str
    baseline_id: str
    baseline_digest: str
    status: str = "NOT_RUN"


class ReliabilityOrchestrator:
    def __init__(self, source: VerificationEvidenceSource, *, assertions: TerminalReceiptAssertions | None = None,
                 store: AssertionResultStore | None = None) -> None:
        self._source = source
        self._lookup = RegisteredTestCaseLookup(source)
        self._assertions = assertions
        self._store = store

    def scenarios(self, principal: HostPrincipal, scope: RecoveryScope) -> tuple[RegisteredScenario, ...] | None:
        baseline = self._source.get_baseline(principal, scope)
        if (getattr(principal, "is_authenticated", False) is not True or baseline is None
                or baseline.subject_id != principal.principal_id
                or baseline.baseline.workflow_id != scope.workflow_id
                or baseline.baseline.workflow_revision_id != scope.workflow_revision_id):
            return None
        result = []
        for definition in baseline.definitions:
            context = self._lookup.resolve_registered_case(
                principal, scope, baseline_id=baseline.requirements_reference[0],
                baseline_digest=baseline.requirements_reference[1], case_id=definition.case.test_case_id,
                definition_digest=definition.digest,
            )
            if context is None:
                return None
            result.append(RegisteredScenario(context.case_id, context.definition_digest, context.input_digest,
                                             context.input_payload, context.typed_assertions, definition.case.category,
                                             context.baseline_id, context.baseline_digest))
        return tuple(result)

    def evaluate_case(self, principal: HostPrincipal, scope: RecoveryScope, *, baseline_id: str,
                      baseline_digest: str, case_id: str, definition_digest: str,
                      execution_id: str) -> tuple[tuple[str, bool], ...] | None:
        """Evaluate one registered definition only against an authorized terminal receipt."""
        if self._assertions is None or execution_id != scope.execution_run_id:
            return None
        baseline = self._source.get_baseline(principal, scope)
        if (getattr(principal, "is_authenticated", False) is not True or baseline is None
                or baseline.subject_id != principal.principal_id
                or baseline.baseline.workflow_id != scope.workflow_id
                or baseline.baseline.workflow_revision_id != scope.workflow_revision_id
                or baseline.baseline.execution_run_id != scope.execution_run_id
                or baseline.requirements_reference != (baseline_id, baseline_digest)):
            return None
        definition = next((item for item in baseline.definitions if item.case.test_case_id == case_id), None)
        context = self._lookup.resolve_registered_case(principal, scope, baseline_id=baseline_id,
            baseline_digest=baseline_digest, case_id=case_id, definition_digest=definition_digest)
        if definition is None or context is None:
            return None
        reference = getattr(definition, "reference", None)
        if (getattr(reference, "test_id", None) != context.case_id
                or getattr(reference, "definition_revision_id", None) != context.definition_revision_id):
            return None
        try:
            verified = self._assertions.read_registered_evidence(principal, scope, definition)
            provenance = verified.provenance
            if (verified.input_digest != context.input_digest or provenance is None
                    or provenance.baseline_id != context.baseline_id
                    or provenance.baseline_digest != context.baseline_digest):
                return None
            evidence = self._assertions.evaluate_registered_evidence(principal, scope, definition, verified)
        except (ExecutionIntegrationError, ValueError, TypeError, AttributeError):
            return None
        if evidence is None or evidence.definition_digest != context.definition_digest:
            return None
        if evidence.test != definition.reference:
            return None
        if evidence.execution_id != scope.execution_run_id or execution_id != evidence.execution_id:
            return None
        outcomes = evidence.assertions
        if self._store is not None:
            expected = AssertionPersistenceAcknowledgment(
                principal.principal_id, context.workflow_id, context.workflow_revision_id,
                context.baseline_id, context.baseline_digest, context.case_id,
                context.definition_digest, context.input_digest, evidence.execution_id, outcomes, True,
            )
            acknowledgment = self._store.persist(principal, context, evidence.execution_id, outcomes)
            if (type(acknowledgment) is not AssertionPersistenceAcknowledgment
                    or acknowledgment.accepted is not True
                    or type(acknowledgment.outcomes) is not tuple
                    or any(type(pair) is not tuple or len(pair) != 2 or type(pair[0]) is not str
                           or type(pair[1]) is not bool for pair in acknowledgment.outcomes)
                    or acknowledgment != expected):
                return None
        return outcomes

    def durable_evaluate_case(self, principal: HostPrincipal, scope: RecoveryScope, **kwargs):
        """Return evaluator outcomes only after the configured durable store accepts them."""
        if self._store is None:
            return None
        try:
            return self.evaluate_case(principal, scope, **kwargs)
        except Exception:
            # Persistence failures must never become readiness evidence.
            return None

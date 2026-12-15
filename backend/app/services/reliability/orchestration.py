"""Provider-backed Reliability Lab orchestration; production composition stays fail-closed."""
from dataclasses import dataclass
from typing import Protocol

from app.services.member4_execution_adapter import HostPrincipal
from app.services.repair.receipt_verification import VerificationEvidenceSource
from app.services.repair.receipt_verification import TerminalReceiptAssertions
from app.services.repair.recovery_contracts import RecoveryScope
from app.services.testing.registered_case_registry import RegisteredTestCaseLookup, RegisteredTestCaseContext


class AssertionResultStore(Protocol):
    """M1-owned durable store boundary; implementations must be conflict-safe."""
    def persist(self, principal: HostPrincipal, context: RegisteredTestCaseContext,
                execution_id: str, outcomes: tuple[tuple[str, bool], ...]) -> bool: ...


@dataclass(frozen=True)
class RegisteredScenario:
    case_id: str
    definition_digest: str
    input_digest: str
    input_payload: dict
    typed_assertions: tuple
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
        if baseline is None or baseline.subject_id != principal.principal_id:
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
                                             context.input_payload, context.typed_assertions))
        return tuple(result)

    def evaluate_case(self, principal: HostPrincipal, scope: RecoveryScope, *, baseline_id: str,
                      baseline_digest: str, case_id: str, definition_digest: str,
                      execution_id: str) -> tuple[tuple[str, bool], ...] | None:
        """Evaluate one registered definition only against an authorized terminal receipt."""
        if self._assertions is None:
            return None
        baseline = self._source.get_baseline(principal, scope)
        if baseline is None or baseline.subject_id != principal.principal_id or baseline.requirements_reference != (baseline_id, baseline_digest):
            return None
        definition = next((item for item in baseline.definitions if item.case.test_case_id == case_id), None)
        context = self._lookup.resolve_registered_case(principal, scope, baseline_id=baseline_id,
            baseline_digest=baseline_digest, case_id=case_id, definition_digest=definition_digest)
        if definition is None or context is None:
            return None
        evidence = self._assertions.evaluate(principal, scope, definition)
        if evidence is None or evidence.definition_digest != context.definition_digest:
            return None
        # The receipt evaluator binds the receipt selected by its authorized source;
        # callers cannot inject outcomes or a receipt object.
        outcomes = evidence.assertions
        if self._store is not None:
            if self._store.persist(principal, context, execution_id, outcomes) is not True:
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


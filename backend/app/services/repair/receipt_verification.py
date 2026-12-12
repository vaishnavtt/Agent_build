"""Join authorized M4 terminal receipts, published M5 assertions and M6 verification."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal, Protocol

from app.schemas.repair import VerificationResult, VerificationStatus
from app.schemas.testing import TestCaseSchema
from app.services.member4_execution_adapter import (
    AuthorizedReceiptReader,
    ExecutionIntegrationError,
    HostPrincipal,
    Member4AuthorizedExecutionAdapter,
    PersistedExecutionReceipt,
    _input_digest,
    _status_value,
)
from app.services.reliability.assertion_evaluator import AssertionEvaluator
from app.services.reliability.execution_adapter import (
    ExecutionEvidenceExpectation,
    ExecutionResult,
    validate_execution_evidence,
)
from app.services.repair.consumer_adapter import (
    RegisteredAssertionRun,
    RegisteredCandidateRun,
    check_registered_candidate_run,
    check_registered_verification,
)
from app.services.repair.recovery_contracts import (
    BaselineTest,
    CandidateEvidence,
    RecoveryScope,
    VerificationBaseline,
)
from app.services.repair.service import WorkflowSnapshot
from app.services.repair.structural import Member5StructuralValidation
from app.services.testing.definition_digest import compute_test_definition_digest
from app.services.validation import WorkflowValidator


EvidenceSource = Literal["member4_engine", "injected_fixture"]
_EVIDENCE_ERRORS = (AttributeError, KeyError, TypeError, ValueError, PermissionError, ExecutionIntegrationError)
_SUPPORTED_TERMINAL_STATES = {"SUCCESS": "COMPLETED", "FAILED": "FAILED"}


@dataclass(frozen=True)
class ImmutableTestDefinition:
    reference: BaselineTest
    digest: str
    case: TestCaseSchema = field(repr=False)


@dataclass(frozen=True)
class TerminalAssertionEvidence:
    scope: RecoveryScope
    test: BaselineTest
    definition_digest: str
    execution_status: str
    evidence_source: EvidenceSource
    assertions: tuple[tuple[str, bool], ...]

    @property
    def passed(self) -> bool:
        return bool(self.assertions) and all(passed for _, passed in self.assertions)


class TerminalReceiptAssertions:
    """Evaluate a trusted definition against an existing authorized run."""

    def __init__(
        self,
        receipts: AuthorizedReceiptReader,
        *,
        evidence_source: EvidenceSource,
    ) -> None:
        if evidence_source not in ("member4_engine", "injected_fixture"):
            raise ValueError("An explicit execution evidence source is required.")
        self._receipts = receipts
        self._source = evidence_source
        self._evaluator = AssertionEvaluator()

    def _read(self, principal: HostPrincipal, scope: RecoveryScope) -> PersistedExecutionReceipt:
        receipt = Member4AuthorizedExecutionAdapter.read_terminal_receipt(
            self._receipts, principal=principal, execution_id=scope.execution_run_id,
        )
        if (receipt.workflow_id, receipt.workflow_revision_id) != (scope.workflow_id, scope.workflow_revision_id):
            raise ValueError("Execution receipt is outside the requested workflow revision.")
        return receipt

    def evaluate(
        self,
        principal: HostPrincipal,
        scope: RecoveryScope,
        definition: ImmutableTestDefinition,
    ) -> TerminalAssertionEvidence | None:
        try:
            return self._evaluate(scope, definition, self._read(principal, scope))
        except _EVIDENCE_ERRORS:
            return None

    def _evaluate(
        self,
        scope: RecoveryScope,
        definition: ImmutableTestDefinition,
        receipt: PersistedExecutionReceipt,
    ) -> TerminalAssertionEvidence | None:
        case = TestCaseSchema.model_validate(definition.case.model_dump())
        digest = compute_test_definition_digest(case)
        if (case.test_case_id != definition.reference.test_id or digest != definition.digest
                or not case.deterministic_verifiable or not case.typed_assertions
                or receipt.input_digest != _input_digest(case.sample_input)):
            return None

        terminal = _status_value(receipt.status)
        status = _SUPPORTED_TERMINAL_STATES.get(terminal)
        metrics = receipt.metrics
        duration = (metrics.get("total_duration_ms") if isinstance(metrics, Mapping)
                    else getattr(metrics, "total_duration_ms", None))
        if status is None or type(duration) not in (int, float):
            return None

        evidence = ExecutionResult(
            status=status,
            output_data=receipt.output_result,
            error=receipt.error_message,
            error_code=receipt.error_code,
            execution_id=receipt.execution_id,
            snapshot_id=scope.workflow_revision_id,
            duration_ms=duration,
            case_id=case.test_case_id,
            definition_digest=digest,
            evidence_source=self._source,
        )
        expectation = ExecutionEvidenceExpectation(
            case.test_case_id, digest, scope.workflow_revision_id, case.typed_assertions,
        )
        if validate_execution_evidence(evidence, expectation) is not None:
            return None

        # M5 assertions have no separate ID. Position is stable within the digest-bound definition.
        outcomes = tuple(
            (f"assertion-{index}", self._evaluator.evaluate(assertion, evidence).passed)
            for index, assertion in enumerate(case.typed_assertions, start=1)
        )
        return TerminalAssertionEvidence(scope, definition.reference, digest, terminal, self._source, outcomes)


@dataclass(frozen=True)
class RegisteredVerificationBaseline:
    subject_id: str
    baseline: VerificationBaseline
    requirements_reference: tuple[str, str]
    definitions: tuple[ImmutableTestDefinition, ...]


class VerificationEvidenceSource(Protocol):
    """Host-owned authorized reads of immutable definitions and candidate registration."""

    def get_baseline(
        self, principal: HostPrincipal, scope: RecoveryScope,
    ) -> RegisteredVerificationBaseline | None: ...

    def get_candidate_run(
        self, principal: HostPrincipal, scope: RecoveryScope, candidate_revision_id: str,
    ) -> RegisteredCandidateRun | None: ...


class ReceiptBackedRecoveryVerification:
    """Request-scoped M6 verification over already registered executions."""

    def __init__(
        self,
        principal: HostPrincipal,
        source: VerificationEvidenceSource,
        assertions: TerminalReceiptAssertions,
    ) -> None:
        self._principal = principal
        self._source = source
        self._assertions = assertions
        self._structural_validation = Member5StructuralValidation(WorkflowValidator())

    def _read_baseline(self, scope: RecoveryScope) -> RegisteredVerificationBaseline | None:
        subject = self._principal.principal_id
        if self._principal.is_authenticated is not True or not subject or subject != subject.strip():
            return None
        registered = self._source.get_baseline(self._principal, scope)
        if (registered is None or registered.subject_id != subject
                or any(getattr(registered.baseline, key) != value for key, value in scope.model_dump().items())):
            return None
        return registered

    def get_baseline(
        self, workflow_id: str, revision_id: str, execution_run_id: str,
    ) -> VerificationBaseline | None:
        try:
            scope = RecoveryScope(
                workflow_id=workflow_id, workflow_revision_id=revision_id, execution_run_id=execution_run_id,
            )
            registered = self._read_baseline(scope)
            return registered.baseline if registered else None
        except _EVIDENCE_ERRORS:
            return None

    def verify(
        self, candidate: WorkflowSnapshot, baseline: VerificationBaseline,
    ) -> CandidateEvidence | None:
        try:
            scope = RecoveryScope(
                workflow_id=baseline.workflow_id,
                workflow_revision_id=baseline.workflow_revision_id,
                execution_run_id=baseline.execution_run_id,
            )
            registered = self._read_baseline(scope)
            if registered is None or registered.baseline != baseline:
                return None
            result = self._verify(candidate, registered, scope)
            return CandidateEvidence(candidate.workflow_id, baseline, result) if result is not None else None
        except _EVIDENCE_ERRORS:
            return None

    def _verify(
        self, candidate: WorkflowSnapshot, registered: RegisteredVerificationBaseline, scope: RecoveryScope,
    ) -> VerificationResult | None:
        baseline = registered.baseline
        subject = self._principal.principal_id
        record = self._source.get_candidate_run(self._principal, scope, candidate.revision_id)
        if record is None:
            return None
        execution = check_registered_candidate_run(
            scope, record.original, candidate, subject_id=subject, lookup=lambda *_: record,
        )
        if execution is None:
            return None

        structure = self._structural_validation.inspect_candidate(candidate, expected=record.candidate)
        if structure is None:
            return None
        candidate_scope = RecoveryScope(
            workflow_id=candidate.workflow_id,
            workflow_revision_id=candidate.revision_id,
            execution_run_id=execution.run_id,
        )
        original_receipt = self._assertions._read(self._principal, scope)
        candidate_receipt = self._assertions._read(self._principal, candidate_scope)
        actual_status = _status_value(candidate_receipt.status)
        if actual_status not in _SUPPORTED_TERMINAL_STATES:
            return None
        receipt_status = VerificationStatus.PASSED if actual_status == "SUCCESS" else VerificationStatus.FAILED
        if receipt_status != execution.status:
            return None

        failed = set(baseline.failed_tests)
        regression = set(baseline.regression_tests)
        expected = failed | regression
        definitions = {definition.reference: definition for definition in registered.definitions}
        if (not failed or failed & regression or len(definitions) != len(registered.definitions)
                or set(definitions) != expected):
            return None

        assertion_receipts = []
        expected_assertions = {}
        for definition in registered.definitions:
            original = self._assertions._evaluate(scope, definition, original_receipt)
            rerun = self._assertions._evaluate(candidate_scope, definition, candidate_receipt)
            if original is None or rerun is None or original.passed != (definition.reference in regression):
                return None
            outcomes = dict(rerun.assertions)
            expected_assertions[rerun.test.test_id] = (rerun.definition_digest, frozenset(outcomes))
            assertion_receipts.append(RegisteredAssertionRun(
                subject_id=subject,
                original_scope=scope,
                candidate=record.candidate,
                baseline_reference=registered.requirements_reference,
                candidate_run_id=candidate_scope.execution_run_id,
                test_id=rerun.test.test_id,
                definition_revision_id=rerun.test.definition_revision_id,
                definition_digest=rerun.definition_digest,
                assertions=outcomes,
            ))

        return check_registered_verification(
            record, record.original, candidate, baseline, structure,
            subject_id=subject,
            baseline_reference=registered.requirements_reference,
            definitions=expected_assertions,
            receipts=tuple(assertion_receipts),
        )

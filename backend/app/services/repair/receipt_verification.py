"""Join authorized M4 terminal receipts, published M5 assertions and M6 verification."""

import copy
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
    RegisteredCaseBinding,
    RegisteredCaseReceiptReader,
    VerifiedReceiptEvidence,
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
from app.services.repair.graph_policy import fingerprint, read_graph
from app.services.repair.service import WorkflowSnapshot
from app.services.repair.structural import Member5StructuralValidation
from app.services.testing.definition_digest import compute_test_definition_digest
from app.services.validation import WorkflowValidator


EvidenceSource = Literal["member4_engine", "injected_fixture"]
_EVIDENCE_ERRORS = (
    AttributeError, copy.Error, KeyError, TypeError, ValueError, PermissionError,
    ExecutionIntegrationError,
)
_SUPPORTED_TERMINAL_STATES = {"SUCCESS": "COMPLETED", "FAILED": "FAILED"}


def _same_evidence_value(left, right) -> bool:
    """Compare nested evidence without bool/int or int/float coercion."""
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        if len(left) != len(right):
            return False
        return all(
            key in right and _same_evidence_value(value, right[key])
            for key, value in left.items()
        )
    if isinstance(left, (list, tuple)):
        return len(left) == len(right) and all(
            _same_evidence_value(a, b) for a, b in zip(left, right)
        )
    if callable(getattr(left, "model_dump", None)):
        try:
            return _same_evidence_value(
                left.model_dump(mode="python"), right.model_dump(mode="python")
            )
        except Exception:
            return False
    if hasattr(left, "__dict__"):
        return _same_evidence_value(vars(left), vars(right))
    return left == right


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
    execution_id: str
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
            receipt = self._read(principal, scope)
            scope_snapshot = copy.deepcopy(scope)
            definition_snapshot = copy.deepcopy(definition)
            receipt_snapshot = copy.deepcopy(receipt)
            evidence = self._evaluate(scope, definition, receipt)
            if evidence is None or not (
                _same_evidence_value(scope, scope_snapshot)
                and _same_evidence_value(definition, definition_snapshot)
                and _same_evidence_value(receipt, receipt_snapshot)
            ):
                return None
            return evidence
        except _EVIDENCE_ERRORS:
            return None

    def read_terminal_evidence(
        self, principal: HostPrincipal, scope: RecoveryScope,
    ) -> VerifiedReceiptEvidence:
        """Read one verified terminal evidence snapshot for this scope."""
        evidence = Member4AuthorizedExecutionAdapter.read_terminal_evidence(
            self._receipts, principal=principal, execution_id=scope.execution_run_id,
        )
        if (evidence.workflow_id, evidence.workflow_revision_id) != (
            scope.workflow_id, scope.workflow_revision_id,
        ):
            raise ValueError("Execution receipt is outside the requested workflow revision.")
        return evidence

    def read_registered_evidence(
        self,
        principal: HostPrincipal,
        scope: RecoveryScope,
        definition: ImmutableTestDefinition,
    ) -> VerifiedReceiptEvidence:
        """Compose the existing ``RegisteredCaseReceiptReader`` for M5 evidence."""
        reader = RegisteredCaseReceiptReader(
            self._receipts,
            case_id=definition.case.test_case_id,
            definition_revision_id=definition.reference.definition_revision_id,
            definition_digest=definition.digest,
        )
        evidence = reader.read_verified_receipt(
            principal,
            scope.execution_run_id,
            definition_revision_id=definition.reference.definition_revision_id,
        )
        if (evidence.workflow_id, evidence.workflow_revision_id) != (
            scope.workflow_id, scope.workflow_revision_id,
        ):
            raise ValueError("Execution receipt is outside the requested workflow revision.")
        return evidence

    @staticmethod
    def _evidence_matches_scope(
        principal: HostPrincipal,
        scope: RecoveryScope,
        evidence: VerifiedReceiptEvidence,
    ) -> bool:
        if not isinstance(evidence, VerifiedReceiptEvidence) or not evidence.is_intact():
            return False
        if getattr(principal, "is_authenticated", False) is not True:
            return False
        if getattr(principal, "principal_id", None) != evidence.principal_id:
            return False
        return (
            evidence.execution_id == scope.execution_run_id
            and evidence.owner_id == evidence.principal_id
            and evidence.workflow_id == scope.workflow_id
            and evidence.workflow_revision_id == scope.workflow_revision_id
        )

    def _evaluate_checked(
        self,
        scope: RecoveryScope,
        definition: ImmutableTestDefinition,
        receipt: PersistedExecutionReceipt,
        *,
        case_binding: str,
    ) -> TerminalAssertionEvidence | None:
        scope_snapshot = copy.deepcopy(scope)
        definition_snapshot = copy.deepcopy(definition)
        receipt_snapshot = copy.deepcopy(receipt)
        evidence = self._evaluate(scope, definition, receipt, case_binding=case_binding)
        if evidence is None or not (
            _same_evidence_value(scope, scope_snapshot)
            and _same_evidence_value(definition, definition_snapshot)
            and _same_evidence_value(receipt, receipt_snapshot)
        ):
            return None
        return evidence

    def evaluate_registered(
        self, principal: HostPrincipal, scope: RecoveryScope, definition: ImmutableTestDefinition,
    ) -> TerminalAssertionEvidence | None:
        """Evaluate only a receipt that passed the Member 4 registered-case gate.

        Reads through ``RegisteredCaseReceiptReader`` composition so the exact
        case and definition binding, protected provenance and one immutable
        evidence snapshot are enforced by Member 4 itself, regardless of which
        authorized reader the host configured. A general authorized reader
        alone therefore cannot satisfy this path, and an ordinary/unbound,
        partial or differently bound receipt is refused.
        """
        try:
            evidence = self.read_registered_evidence(principal, scope, definition)
            return self.evaluate_registered_evidence(principal, scope, definition, evidence)
        except _EVIDENCE_ERRORS:
            return None

    def evaluate_registered_evidence(
        self,
        principal: HostPrincipal,
        scope: RecoveryScope,
        definition: ImmutableTestDefinition,
        evidence: VerifiedReceiptEvidence,
    ) -> TerminalAssertionEvidence | None:
        """Evaluate registered assertions against one already verified evidence object."""
        try:
            if not self._evidence_matches_scope(principal, scope, evidence):
                return None
            expected = RegisteredCaseBinding(
                case_id=definition.case.test_case_id,
                definition_revision_id=definition.reference.definition_revision_id,
                definition_digest=definition.digest,
            )
            if evidence.binding != expected:
                return None
            provenance = evidence.provenance
            if (
                provenance is None
                or provenance.definition_revision_id
                != definition.reference.definition_revision_id
                or provenance.case_id != expected.case_id
                or provenance.definition_digest != expected.definition_digest
            ):
                return None
            receipt = evidence.receipt_snapshot()
            return self._evaluate_checked(
                scope, definition, receipt, case_binding="required"
            )
        except _EVIDENCE_ERRORS:
            return None

    def evaluate_evidence(
        self,
        principal: HostPrincipal,
        scope: RecoveryScope,
        definition: ImmutableTestDefinition,
        evidence: VerifiedReceiptEvidence,
        *,
        case_binding: str = "match_if_present",
    ) -> TerminalAssertionEvidence | None:
        """Evaluate against the exact verified evidence snapshot used for status validation."""
        try:
            if case_binding not in ("match_if_present", "required"):
                raise ValueError("Unknown registered-case binding policy.")
            if not self._evidence_matches_scope(principal, scope, evidence):
                return None
            expected = RegisteredCaseBinding(
                case_id=definition.case.test_case_id,
                definition_revision_id=definition.reference.definition_revision_id,
                definition_digest=definition.digest,
            )
            if evidence.binding is not None:
                if evidence.binding != expected:
                    return None
                provenance = evidence.provenance
                if (
                    provenance is None
                    or provenance.definition_revision_id
                    != definition.reference.definition_revision_id
                    or provenance.case_id != expected.case_id
                    or provenance.definition_digest != expected.definition_digest
                ):
                    return None
            elif case_binding == "required":
                return None
            receipt = evidence.receipt_snapshot()
            return self._evaluate_checked(
                scope, definition, receipt, case_binding=case_binding
            )
        except _EVIDENCE_ERRORS:
            return None

    def _evaluate(
        self,
        scope: RecoveryScope,
        definition: ImmutableTestDefinition,
        receipt: PersistedExecutionReceipt,
        *,
        case_binding: str = "ignore",
    ) -> TerminalAssertionEvidence | None:
        if case_binding not in ("ignore", "match_if_present", "required"):
            raise ValueError("Unknown registered-case binding policy.")
        scope_snapshot = copy.deepcopy(scope)
        definition_snapshot = copy.deepcopy(definition)
        receipt_snapshot = copy.deepcopy(receipt)
        case = TestCaseSchema.model_validate(definition.case.model_dump())
        digest = compute_test_definition_digest(case)
        # Ordinary evaluation ignores case binding for compatibility. Registered
        # recovery rejects a receipt bound to a different case/definition while
        # still accepting historical unbound receipts. Registered evaluation
        # requires the exact binding outright.
        binding = (
            getattr(receipt, "case_id", None),
            getattr(receipt, "definition_revision_id", None),
            getattr(receipt, "definition_digest", None),
        )
        expected_binding = (
            case.test_case_id,
            definition.reference.definition_revision_id,
            digest,
        )
        if case_binding == "required" and binding != expected_binding:
            return None
        if case_binding == "match_if_present" and binding not in (
            (None, None, None),
            expected_binding,
        ):
            return None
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
            output_data=copy.deepcopy(receipt.output_result),
            error=copy.deepcopy(receipt.error_message),
            error_code=copy.deepcopy(receipt.error_code),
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
        # Reject evidence that changed while assertions were evaluating. Return
        # isolated copies so downstream consumers cannot mutate authority data.
        if not (
            _same_evidence_value(scope, scope_snapshot)
            and _same_evidence_value(definition, definition_snapshot)
            and _same_evidence_value(receipt, receipt_snapshot)
            and _same_evidence_value(evidence.output_data, receipt.output_result)
        ):
            return None
        return TerminalAssertionEvidence(
            copy.deepcopy(scope), copy.deepcopy(definition.reference), digest, terminal,
            receipt.execution_id, self._source, outcomes,
        )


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


@dataclass(frozen=True)
class RegisteredCaseExecution:
    recovery_scope: RecoveryScope
    test: BaselineTest
    definition_digest: str
    requirements_reference: tuple[str, str]
    original_graph_digest: str
    run: RegisteredCandidateRun


class CaseExecutionEvidenceSource(Protocol):
    """Authorized immutable reads keyed by the original recovery and candidate run."""

    def get_case_runs(
        self, principal: HostPrincipal, scope: RecoveryScope, candidate: RegisteredCandidateRun,
    ) -> Mapping[BaselineTest, RegisteredCaseExecution] | None: ...


class ReceiptBackedRecoveryVerification:
    """Request-scoped M6 verification over already registered executions."""

    def __init__(
        self,
        principal: HostPrincipal,
        source: VerificationEvidenceSource,
        assertions: TerminalReceiptAssertions,
        *,
        case_runs: CaseExecutionEvidenceSource | None = None,
    ) -> None:
        self._principal = principal
        self._source = source
        self._assertions = assertions
        self._case_runs = case_runs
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

        evidence_cache: dict[tuple[str, str, str], VerifiedReceiptEvidence] = {}

        def read_evidence(evidence_scope: RecoveryScope) -> VerifiedReceiptEvidence:
            key = (
                evidence_scope.workflow_id,
                evidence_scope.workflow_revision_id,
                evidence_scope.execution_run_id,
            )
            cached = evidence_cache.get(key)
            if cached is not None:
                if (cached.workflow_id, cached.workflow_revision_id, cached.execution_id) != key:
                    raise ValueError("Cached receipt evidence is outside the requested scope.")
                return cached
            evidence = self._assertions.read_terminal_evidence(self._principal, evidence_scope)
            evidence_cache[key] = evidence
            return evidence

        try:
            original_top_evidence = read_evidence(scope)
            candidate_evidence = read_evidence(candidate_scope)
        except _EVIDENCE_ERRORS:
            return None
        actual_status = candidate_evidence.terminal_status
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

        # M5 requires authoritative per-case associations for every failed and
        # regression case. Without them, fail closed instead of reusing top-level runs.
        if self._case_runs is None:
            return None
        original_graph_digest = fingerprint(read_graph(record.original))
        case_runs = self._case_runs.get_case_runs(self._principal, scope, record)
        if case_runs is None or set(case_runs) != expected:
            return None

        case_run_ids = {}
        assertion_receipts = []
        expected_assertions = {}
        for definition in registered.definitions:
            original_scope = scope
            rerun_scope = candidate_scope
            original_evidence = original_top_evidence
            rerun_evidence = candidate_evidence
            case_record = case_runs[definition.reference]
            if (case_record.recovery_scope != scope or case_record.test != definition.reference
                    or case_record.definition_digest != definition.digest
                    or case_record.requirements_reference != registered.requirements_reference
                    or case_record.original_graph_digest != original_graph_digest):
                return None
            case_run = case_record.run
            original_scope = case_run.original_scope
            if (original_scope.workflow_id != scope.workflow_id
                    or original_scope.workflow_revision_id != scope.workflow_revision_id
                    or case_run.candidate != record.candidate):
                return None
            verified_run = check_registered_candidate_run(
                original_scope, record.original, candidate,
                subject_id=subject, lookup=lambda *_: case_run,
            )
            if verified_run is None or verified_run.run_id == scope.execution_run_id:
                return None
            rerun_scope = candidate_scope.model_copy(update={"execution_run_id": verified_run.run_id})
            try:
                original_evidence = read_evidence(original_scope)
                rerun_evidence = read_evidence(rerun_scope)
            except _EVIDENCE_ERRORS:
                return None
            actual = rerun_evidence.terminal_status
            expected_status = "SUCCESS" if verified_run.status == VerificationStatus.PASSED else "FAILED"
            if actual != expected_status:
                return None
            case_run_ids[definition.reference.test_id] = verified_run.run_id
            original = self._assertions.evaluate_evidence(
                self._principal, original_scope, definition, original_evidence,
                case_binding="match_if_present",
            )
            rerun = self._assertions.evaluate_evidence(
                self._principal, rerun_scope, definition, rerun_evidence,
                case_binding="match_if_present",
            )
            if original is None or rerun is None or original.passed != (definition.reference in regression):
                return None
            outcomes = {
                key: passed and rerun.execution_status == "SUCCESS"
                for key, passed in rerun.assertions
            }
            expected_assertions[rerun.test.test_id] = (rerun.definition_digest, frozenset(outcomes))
            assertion_receipts.append(RegisteredAssertionRun(
                subject_id=subject,
                original_scope=scope,
                candidate=record.candidate,
                baseline_reference=registered.requirements_reference,
                candidate_run_id=rerun_scope.execution_run_id,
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
            case_run_ids=case_run_ids,
        )

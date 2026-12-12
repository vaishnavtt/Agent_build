"""Unregistered validation helpers for trusted recovery service adapters."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, fields, replace
from typing import Annotated

from pydantic import StringConstraints, TypeAdapter, ValidationError

from app.schemas.repair import (
    CandidateExecution, ConfigurationField, FailureInformation, TestVerification,
    VerificationResult, VerificationStatus,
)
from app.services.repair.diagnosis import ConfigurationEvidence, DiagnosisContext, DiagnosticNode
from app.services.repair.graph_policy import fingerprint, read_graph
from app.services.repair.recovery_contracts import RecoveryScope, VerificationBaseline, context_issue
from app.services.repair.service import WorkflowSnapshot
from app.services.repair.structural import StructuralCandidateIdentity, StructuralEvidence

_CONTEXT = TypeAdapter(DiagnosisContext)
_FIELD = TypeAdapter(ConfigurationField)
_DIGEST = TypeAdapter(Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")])
_M4_CODES = frozenset({
    "CONFIG_ERROR", "INPUT_VALIDATION_ERROR", "CREDENTIAL_ERROR", "MAPPING_ERROR",
    "UNSUPPORTED_TOOL", "PROVIDER_FAILURE", "DOCUMENT_READ_ERROR", "OUTPUT_FORMAT_ERROR",
    "EXECUTION_TIMEOUT", "UNKNOWN_ERROR",
})
_NODE_TYPES = frozenset({"Input", "Output", "LLM", "Document Reader", "Tool", "Condition", "Human Approval"})
_PUBLIC_FAILURE = "The recorded execution failed. Review the scoped execution record."


def _object(value, allowed: set[str]) -> dict:
    if not isinstance(value, dict) or value.keys() - allowed:
        raise ValueError("Invalid failure evidence shape.")
    return value


def parse_member4_failure(
    payload: dict, *, scope: RecoveryScope
) -> tuple[FailureInformation, DiagnosisContext]:
    """Read a diagnostic projection without granting repair authority."""
    outer = _object(payload, {"failure_information", "diagnosis_context"})
    try:
        failure = FailureInformation.model_validate(outer.get("failure_information"))
    except ValidationError:
        raise ValueError("Invalid failure information.") from None
    context_data = _object(
        outer.get("diagnosis_context"), {f.name for f in fields(DiagnosisContext)} - {"external_evidence"}
    )
    nodes = context_data.get("nodes")
    if not isinstance(nodes, (list, tuple)):
        raise ValueError("Invalid diagnostic nodes.")
    for node in nodes:
        _object(node, {f.name for f in fields(DiagnosticNode)})
    evidence = context_data.get("configuration_evidence")
    if evidence is not None:
        _object(evidence, {f.name for f in fields(ConfigurationEvidence)})
        if evidence.get("has_trusted_replacement", False) is not False:
            raise ValueError("Replacement authority is separate from execution evidence.")
    try:
        if evidence is not None:
            _FIELD.validate_python(evidence.get("field_name"), strict=True)
        context = _CONTEXT.validate_python(context_data, strict=False)
    except ValidationError:
        raise ValueError("Invalid diagnosis context.") from None
    if any(getattr(failure, key) != value for key, value in scope.model_dump().items()) or context_issue(failure, context):
        raise ValueError("Failure evidence does not match the authorized scope.")
    if any(node.node_type not in _NODE_TYPES for node in context.nodes):
        raise ValueError("Unsupported diagnostic node type.")
    # The producer's text, config values, field/edge claims and test IDs are not
    # independent diagnostic evidence. Retain only scope and coarse typed facts.
    failure = failure.model_copy(update={
        "error_code": failure.error_code if failure.error_code in _M4_CODES else "UNKNOWN_ERROR",
        "error_message": _PUBLIC_FAILURE,
        "safe_diagnostic_evidence": (),
        "failed_test_ids": (),
    })
    return failure, replace(
        context, nodes=tuple(replace(node, configuration={}) for node in context.nodes),
        configuration_evidence=None, affected_connection_id=None,
    )


@dataclass(frozen=True)
class RegisteredFailure:
    """Terminal receipt read from the authorized execution registry."""

    scope: RecoveryScope
    subject_id: str
    failed_node_id: str | None
    error_code: str
    status: str


def check_registered_failure(
    payload: dict, *, scope: RecoveryScope, subject_id: str,
    receipt: RegisteredFailure | None,
) -> tuple[FailureInformation, DiagnosisContext] | None:
    if (
        not subject_id or not isinstance(receipt, RegisteredFailure)
        or receipt.scope != scope or receipt.subject_id != subject_id or receipt.status != "FAILED"
    ):
        return None
    try:
        failure, context = parse_member4_failure(payload, scope=scope)
    except ValueError:
        return None
    claim = payload["failure_information"].get("error_code")
    if claim not in _M4_CODES or (failure.failed_node_id, failure.error_code) != (receipt.failed_node_id, receipt.error_code):
        return None
    return failure, context


@dataclass(frozen=True)
class RegisteredCandidateRun:
    """A candidate execution receipt returned by an authorized server lookup."""

    original_scope: RecoveryScope
    original: WorkflowSnapshot
    candidate: StructuralCandidateIdentity
    execution: CandidateExecution
    subject_id: str
    side_effect_safe: bool


CandidateRunLookup = Callable[[RecoveryScope, str], RegisteredCandidateRun | None]


def _baseline(graph: dict) -> tuple[str, str] | None:
    metadata = graph.get("metadata")
    reference = metadata.get("requirements_baseline") if isinstance(metadata, dict) else None
    if "requirements_baseline" in graph or not isinstance(reference, dict):
        return None
    if set(reference) != {"baseline_id", "baseline_digest"}:
        return None
    baseline_id = reference["baseline_id"]
    if not isinstance(baseline_id, str) or not baseline_id or baseline_id != baseline_id.strip():
        return None
    return baseline_id, _DIGEST.validate_python(reference["baseline_digest"], strict=True)


def check_registered_candidate_run(
    scope: RecoveryScope,
    original: WorkflowSnapshot,
    candidate: WorkflowSnapshot,
    *,
    subject_id: str,
    lookup: CandidateRunLookup | None = None,
) -> CandidateExecution | None:
    if not subject_id or lookup is None or (original.workflow_id, original.revision_id) != (scope.workflow_id, scope.workflow_revision_id):
        return None
    if candidate.workflow_id != scope.workflow_id or not candidate.revision_id or candidate.revision_id == original.revision_id:
        return None
    try:
        record = lookup(scope, candidate.revision_id)
        if (
            not isinstance(record, RegisteredCandidateRun) or record.original_scope != scope
            or record.original != original or record.subject_id != subject_id or record.side_effect_safe is not True
        ):
            return None
        graph = read_graph(candidate)
        expected = StructuralCandidateIdentity(candidate.workflow_id, candidate.revision_id, fingerprint(graph))
        baseline = _baseline(read_graph(original))
        if record.candidate != expected or baseline is None or baseline != _baseline(graph):
            return None
        execution = CandidateExecution.model_validate(record.execution.model_dump())
        if execution.run_id == scope.execution_run_id or execution.status == VerificationStatus.NOT_RUN:
            return None
        return execution
    except Exception:
        return None


@dataclass(frozen=True)
class RegisteredAssertionRun:
    """One Member 5 test receipt from a trusted server reader."""

    subject_id: str
    original_scope: RecoveryScope
    candidate: StructuralCandidateIdentity
    baseline_reference: tuple[str, str]
    candidate_run_id: str
    test_id: str
    definition_revision_id: str
    definition_digest: str
    assertions: Mapping[str, bool]


def check_registered_verification(
    record: RegisteredCandidateRun,
    original: WorkflowSnapshot,
    candidate: WorkflowSnapshot,
    baseline: VerificationBaseline,
    structure: StructuralEvidence,
    *,
    subject_id: str,
    baseline_reference: tuple[str, str],
    definitions: Mapping[str, tuple[str, frozenset[str]]],
    receipts: tuple[RegisteredAssertionRun, ...],
    case_run_ids: Mapping[str, str] | None = None,
) -> VerificationResult | None:
    """Join trusted receipts. Incomplete or untrusted evidence cannot yield PASSED.

    Definitions and receipts must come from authorized immutable readers. This
    helper does not execute tests or assert storage or runner authority itself.
    """
    scope = record.original_scope
    execution = check_registered_candidate_run(scope, original, candidate,
                                               subject_id=subject_id, lookup=lambda *_: record)
    if execution is None or structure.candidate != record.candidate:
        return None
    if any(getattr(baseline, key) != value for key, value in scope.model_dump().items()):
        return None
    tests = baseline.failed_tests + baseline.regression_tests
    by_id = {test.test_id: test for test in tests}
    if not baseline.failed_tests or len(by_id) != len(tests) or set(definitions) != set(by_id):
        return None
    if case_run_ids is not None and set(case_run_ids) != set(by_id):
        return None
    graph = read_graph(candidate)
    reference = _baseline(graph)
    if reference != baseline_reference:
        return None
    if (structure.node_count, structure.connection_count) != (len(graph["nodes"]), len(graph["edges"])):
        return None
    if structure.status not in (VerificationStatus.PASSED, VerificationStatus.FAILED):
        return None
    if (structure.status == VerificationStatus.PASSED) == bool(structure.error_codes):
        return None
    reruns: dict[str, TestVerification] = {}
    try:
        for receipt in receipts:
            test = by_id.get(receipt.test_id)
            if (
                test is None or receipt.test_id in reruns or receipt.subject_id != subject_id
                or receipt.original_scope != scope or receipt.candidate != record.candidate
                or receipt.baseline_reference != reference
                or receipt.candidate_run_id != (
                    execution.run_id if case_run_ids is None else case_run_ids[receipt.test_id]
                )
                or receipt.definition_revision_id != test.definition_revision_id
            ):
                return None
            expected_digest, expected_assertions = definitions[test.test_id]
            if (receipt.definition_digest != _DIGEST.validate_python(expected_digest, strict=True)
                or not expected_assertions or set(receipt.assertions) != expected_assertions
                or any(type(passed) is not bool for passed in receipt.assertions.values())):
                return None
            status = VerificationStatus.PASSED if all(receipt.assertions.values()) else VerificationStatus.FAILED
            reruns[test.test_id] = TestVerification(test_id=test.test_id, status=status)

        failed = tuple(test.test_id for test in baseline.failed_tests)
        regression = tuple(test.test_id for test in baseline.regression_tests)
        return VerificationResult(
            candidate_revision_id=candidate.revision_id,
            structural_validation=VerificationStatus(structure.status),
            execution=execution,
            required_failed_test_ids=failed,
            required_regression_test_ids=regression,
            failed_test_reruns=tuple(reruns[test_id] for test_id in failed if test_id in reruns),
            regression_test_reruns=tuple(reruns[test_id] for test_id in regression if test_id in reruns),
        )
    except (AttributeError, TypeError, ValueError):
        return None

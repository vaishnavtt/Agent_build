"""M5 trusted test-case lookup for M4 execution-time binding.

This is a provider-backed boundary: callers supply no definition payload; the
registered immutable baseline is the sole source of inputs and assertions.
"""
from copy import deepcopy
from dataclasses import dataclass

from pydantic import TypeAdapter, ValidationError

from app.schemas.repair import Identifier
from app.schemas.testing import TestCaseSchema, TypedOutputAssertion
from app.services.member4_execution_adapter import HostPrincipal, Member4AuthorizedExecutionAdapter, _input_digest
from app.services.repair.receipt_verification import ImmutableTestDefinition, VerificationEvidenceSource
from app.services.repair.recovery_contracts import BaselineTest, RecoveryScope, VerificationBaseline
from app.services.testing.definition_digest import DefinitionDigestError, compute_test_definition_digest

_IDENTIFIER = TypeAdapter(Identifier)


def _valid_identifier(value: object) -> bool:
    """Use the shared identifier contract without normalizing supplied identity."""
    if not isinstance(value, str):
        return False
    try:
        return _IDENTIFIER.validate_python(value, strict=True) == value
    except ValidationError:
        return False


def _valid_inventory(baseline: object, definitions: object, *, require_failed: bool = True) -> bool:
    """Validate complete coverage; recovery also requires a failed case."""
    if not isinstance(baseline, VerificationBaseline) or type(definitions) is not tuple:
        return False
    failed = getattr(baseline, "failed_tests", None)
    regression = getattr(baseline, "regression_tests", None)
    if type(failed) is not tuple or type(regression) is not tuple or (require_failed and not failed):
        return False
    refs = failed + regression
    if any(not isinstance(ref, BaselineTest)
           or not _valid_identifier(getattr(ref, "test_id", None))
           or not _valid_identifier(getattr(ref, "definition_revision_id", None)) for ref in refs):
        return False
    if len({ref.test_id for ref in refs}) != len(refs) or len(definitions) != len(refs):
        return False
    expected = {(ref.test_id, ref.definition_revision_id) for ref in refs}
    actual = set()
    for definition in definitions:
        if not isinstance(definition, ImmutableTestDefinition):
            return False
        ref, case = definition.reference, definition.case
        if (not isinstance(ref, BaselineTest)
                or not _valid_identifier(getattr(ref, "test_id", None))
                or not _valid_identifier(getattr(ref, "definition_revision_id", None))
                or not isinstance(case, TestCaseSchema)
                or any(not hasattr(case, field) for field in TestCaseSchema.model_fields)
                or not isinstance(case.sample_input, dict)
                or not isinstance(case.typed_assertions, list)
                or any(not isinstance(assertion, TypedOutputAssertion)
                       for assertion in case.typed_assertions)
                or case.test_case_id != ref.test_id
                or not Member4AuthorizedExecutionAdapter._valid_digest(definition.digest)):
            return False
        key = (ref.test_id, ref.definition_revision_id)
        if key in actual:
            return False
        try:
            digest = compute_test_definition_digest(case)
        except (DefinitionDigestError, TypeError, ValueError):
            return False
        if digest != definition.digest:
            return False
        actual.add(key)
    return actual == expected


@dataclass(frozen=True)
class RegisteredTestCaseContext:
    case_id: str
    workflow_id: str
    workflow_revision_id: str
    baseline_id: str
    baseline_digest: str
    definition_revision_id: str
    definition_digest: str
    input_digest: str
    input_payload: dict
    typed_assertions: tuple


class RegisteredTestCaseLookup:
    """Resolve one immutable registered case through the host-authorized source."""

    def __init__(self, source: VerificationEvidenceSource) -> None:
        self._source = source

    def get_registered_case(
        self, principal: HostPrincipal, scope: RecoveryScope, *, baseline_id: str,
        baseline_digest: str, case_id: str, definition_digest: str, input_digest: str,
    ) -> RegisteredTestCaseContext | None:
        if not Member4AuthorizedExecutionAdapter._valid_digest(input_digest):
            return None
        context = self.resolve_registered_case(
            principal, scope, baseline_id=baseline_id, baseline_digest=baseline_digest,
            case_id=case_id, definition_digest=definition_digest,
        )
        if context is None or input_digest != context.input_digest:
            return None
        return context

    def resolve_registered_case(
        self, principal: HostPrincipal, scope: RecoveryScope, *, baseline_id: str,
        baseline_digest: str, case_id: str, definition_digest: str,
    ) -> RegisteredTestCaseContext | None:
        """Return only server-registered input and its canonical digest for M4.

        M4 recomputes ``input_digest`` from the returned defensive input copy
        before execution; no caller-provided input metadata is trusted here.
        """
        subject = getattr(principal, "principal_id", None)
        if (getattr(principal, "is_authenticated", False) is not True
                or not isinstance(subject, str) or not subject or subject != subject.strip()
                or not Member4AuthorizedExecutionAdapter._valid_digest(baseline_digest)
                or not Member4AuthorizedExecutionAdapter._valid_digest(definition_digest)):
            return None
        registered = self._source.get_baseline(principal, scope)
        if getattr(registered, "subject_id", None) != subject:
            return None
        baseline = getattr(registered, "baseline", None)
        if (baseline is None
                or (getattr(baseline, "workflow_id", None),
                    getattr(baseline, "workflow_revision_id", None),
                    getattr(baseline, "execution_run_id", None))
                != (scope.workflow_id, scope.workflow_revision_id, scope.execution_run_id)):
            return None
        reference = getattr(registered, "requirements_reference", None)
        if (not isinstance(reference, tuple) or len(reference) != 2
                or not Member4AuthorizedExecutionAdapter._valid_digest(reference[1])
                or reference != (baseline_id, baseline_digest)):
            return None
        definitions = getattr(registered, "definitions", None)
        if not _valid_inventory(baseline, definitions, require_failed=False):
            return None
        matches = [definition for definition in definitions
                   if definition.case.test_case_id == case_id]
        if len(matches) != 1:
            return None
        for definition in matches:
            case = definition.case
            definition_reference = getattr(definition, "reference", None)
            if not isinstance(definition_reference, BaselineTest):
                return None
            revision_id = getattr(definition_reference, "definition_revision_id", None)
            if (not _valid_identifier(getattr(definition_reference, "test_id", None))
                    or definition_reference.test_id != case.test_case_id
                    or not _valid_identifier(revision_id)):
                return None
            # The complete inventory check already recomputed this canonical digest.
            actual_definition = definition.digest
            actual_input = _input_digest(case.sample_input)
            if (not Member4AuthorizedExecutionAdapter._valid_digest(definition.digest)
                    or definition.digest != actual_definition or definition_digest != actual_definition):
                return None
            return RegisteredTestCaseContext(
                case_id=case_id, workflow_id=scope.workflow_id,
                workflow_revision_id=scope.workflow_revision_id,
                baseline_id=baseline_id, baseline_digest=baseline_digest,
                definition_revision_id=revision_id, definition_digest=actual_definition, input_digest=actual_input,
                input_payload=deepcopy(case.sample_input), typed_assertions=deepcopy(tuple(case.typed_assertions)),
            )
        return None

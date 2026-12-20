"""M5 trusted test-case lookup for M4 execution-time binding.

This is a provider-backed boundary: callers supply no definition payload; the
registered immutable baseline is the sole source of inputs and assertions.
"""
from dataclasses import dataclass

from app.services.member4_execution_adapter import HostPrincipal, Member4AuthorizedExecutionAdapter, _input_digest
from app.services.repair.receipt_verification import VerificationEvidenceSource
from app.services.repair.recovery_contracts import BaselineTest, RecoveryScope
from app.services.testing.definition_digest import compute_test_definition_digest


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
        if (not Member4AuthorizedExecutionAdapter._valid_digest(baseline_digest)
                or not Member4AuthorizedExecutionAdapter._valid_digest(definition_digest)):
            return None
        registered = self._source.get_baseline(principal, scope)
        if registered is None or registered.subject_id != principal.principal_id:
            return None
        reference = registered.requirements_reference
        if (not isinstance(reference, tuple) or len(reference) != 2
                or not Member4AuthorizedExecutionAdapter._valid_digest(reference[1])
                or reference != (baseline_id, baseline_digest)):
            return None
        matches = [definition for definition in registered.definitions
                   if definition.case.test_case_id == case_id]
        if len(matches) != 1:
            return None
        for definition in matches:
            case = definition.case
            definition_reference = getattr(definition, "reference", None)
            if not isinstance(definition_reference, BaselineTest):
                return None
            revision_id = getattr(definition_reference, "definition_revision_id", None)
            if (getattr(definition_reference, "test_id", None) != case.test_case_id
                    or not isinstance(revision_id, str) or not revision_id
                    or revision_id != revision_id.strip() or len(revision_id) > 128):
                return None
            actual_definition = compute_test_definition_digest(case)
            actual_input = _input_digest(case.sample_input)
            if (not Member4AuthorizedExecutionAdapter._valid_digest(definition.digest)
                    or definition.digest != actual_definition or definition_digest != actual_definition):
                return None
            return RegisteredTestCaseContext(
                case_id=case_id, workflow_id=scope.workflow_id,
                workflow_revision_id=scope.workflow_revision_id,
                baseline_id=baseline_id, baseline_digest=baseline_digest,
                definition_revision_id=revision_id, definition_digest=actual_definition, input_digest=actual_input,
                input_payload=dict(case.sample_input), typed_assertions=tuple(case.typed_assertions),
            )
        return None

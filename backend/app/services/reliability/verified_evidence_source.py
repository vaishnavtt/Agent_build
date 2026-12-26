"""Fail-closed validation for an explicitly configured host evidence source.

This adapter does not establish authority: its delegate must perform authorized
reads from the host's authoritative stores. No provider is configured here.
"""

from copy import deepcopy

from app.services.member4_execution_adapter import Member4AuthorizedExecutionAdapter
from app.services.repair.consumer_adapter import RegisteredCandidateRun
from app.services.repair.receipt_verification import (
    ImmutableTestDefinition,
    RegisteredVerificationBaseline,
    VerificationEvidenceSource,
)
from app.services.repair.recovery_contracts import BaselineTest, VerificationBaseline
from app.services.testing.definition_digest import compute_test_definition_digest
from app.services.testing.registered_case_registry import _valid_identifier


class VerifiedEvidenceSource:
    """Validate and isolate records supplied through the existing host protocol."""

    def __init__(self, source: VerificationEvidenceSource | None = None) -> None:
        self._source = source

    @staticmethod
    def _subject(principal):
        subject = getattr(principal, "principal_id", None)
        if (getattr(principal, "is_authenticated", False) is not True
                or not isinstance(subject, str) or not subject or subject != subject.strip()):
            return None
        return subject

    def get_baseline(self, principal, scope) -> RegisteredVerificationBaseline | None:
        subject = self._subject(principal)
        if self._source is None or subject is None:
            return None
        try:
            record = deepcopy(self._source.get_baseline(principal, scope))
            if not isinstance(record, RegisteredVerificationBaseline) or record.subject_id != subject:
                return None
            baseline = record.baseline
            if (not isinstance(baseline, VerificationBaseline)
                    or (baseline.workflow_id, baseline.workflow_revision_id, baseline.execution_run_id)
                    != (scope.workflow_id, scope.workflow_revision_id, scope.execution_run_id)):
                return None
            reference = record.requirements_reference
            if (type(reference) is not tuple or len(reference) != 2
                    or not isinstance(reference[0], str) or not reference[0]
                    or reference[0] != reference[0].strip()
                    or not Member4AuthorizedExecutionAdapter._valid_digest(reference[1])):
                return None
            if type(record.definitions) is not tuple:
                return None
            refs = (*baseline.failed_tests, *baseline.regression_tests)
            # Case IDs must be unique even across different definition revisions.
            if (not baseline.failed_tests
                    or any(not isinstance(ref, BaselineTest)
                           or not _valid_identifier(getattr(ref, "test_id", None))
                           or not _valid_identifier(getattr(ref, "definition_revision_id", None))
                           for ref in refs)
                    or len({ref.test_id for ref in refs}) != len(refs)
                    or len(record.definitions) != len(refs)):
                return None
            expected = {(ref.test_id, ref.definition_revision_id) for ref in refs}
            actual = set()
            for definition in record.definitions:
                if not isinstance(definition, ImmutableTestDefinition) or not isinstance(definition.reference, BaselineTest):
                    return None
                ref = definition.reference
                if (not _valid_identifier(getattr(ref, "test_id", None))
                        or not _valid_identifier(getattr(ref, "definition_revision_id", None))):
                    return None
                key = (ref.test_id, ref.definition_revision_id)
                if (key in actual or ref.test_id != definition.case.test_case_id
                        or not Member4AuthorizedExecutionAdapter._valid_digest(definition.digest)
                        or definition.digest != compute_test_definition_digest(definition.case)):
                    return None
                actual.add(key)
            return record if actual == expected else None
        except Exception:
            return None

    def get_candidate_run(self, principal, scope, candidate_revision_id) -> RegisteredCandidateRun | None:
        subject = self._subject(principal)
        if (self._source is None or subject is None or not isinstance(candidate_revision_id, str)
                or not candidate_revision_id or candidate_revision_id != candidate_revision_id.strip()):
            return None
        try:
            record = deepcopy(self._source.get_candidate_run(principal, scope, candidate_revision_id))
            if (not isinstance(record, RegisteredCandidateRun) or record.subject_id != subject
                    or record.original_scope != scope or record.side_effect_safe is not True
                    or record.original.workflow_id != scope.workflow_id
                    or record.original.revision_id != scope.workflow_revision_id
                    or record.candidate.workflow_id != scope.workflow_id
                    or record.candidate.revision_id != candidate_revision_id
                    or candidate_revision_id == scope.workflow_revision_id):
                return None
            # Full graph, baseline and execution checks remain in the M6 consumer.
            return record
        except Exception:
            return None

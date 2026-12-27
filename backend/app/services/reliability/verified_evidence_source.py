"""Fail-closed validation for an explicitly configured host evidence source.

This adapter does not establish authority: its delegate must perform authorized
reads from the host's authoritative stores. No provider is configured here.
"""

from copy import Error as CopyError, deepcopy

from app.services.member4_execution_adapter import Member4AuthorizedExecutionAdapter
from app.services.repair.consumer_adapter import RegisteredCandidateRun
from app.services.repair.receipt_verification import RegisteredVerificationBaseline, VerificationEvidenceSource
from app.services.repair.recovery_contracts import VerificationBaseline
from app.services.testing.registered_case_registry import _valid_inventory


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
            supplied = self._source.get_baseline(principal, scope)
        except (OSError, RuntimeError):
            return None
        if not isinstance(supplied, RegisteredVerificationBaseline):
            return None
        try:
            record = deepcopy(supplied)
        except (CopyError, TypeError, ValueError):
            return None
        if record.subject_id != subject:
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
        return record if _valid_inventory(baseline, record.definitions) else None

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

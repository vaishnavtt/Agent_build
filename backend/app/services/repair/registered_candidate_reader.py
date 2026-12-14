"""Unbound M1 registration reader for the existing M6 candidate consumer."""

from fastapi import HTTPException

from app.core.security import VerifiedPrincipal
from app.services.member4_execution_adapter import (
    AuthorizedReceiptReader,
    ExecutionIntegrationError,
    Member4AuthorizedExecutionAdapter,
)
from app.services.repair.candidate_execution import CandidateRegistration
from app.services.repair.consumer_adapter import _baseline
from app.services.repair.graph_policy import canonical, fingerprint
from app.services.repair.recovery_contracts import RecoveryScope
from app.services.repair.service import WorkflowSnapshot
from app.services.repair.structural import StructuralCandidateIdentity
from app.services.workflow_service import WorkflowService


class RegisteredCandidateReader:
    """Use M1 authorized immutable revisions and the protected failed-run reader."""

    def __init__(self, workflows: WorkflowService, receipts: AuthorizedReceiptReader) -> None:
        self._workflows = workflows
        self._receipts = receipts

    def __call__(
        self, principal: VerifiedPrincipal, scope: RecoveryScope, candidate_revision_id: str,
    ) -> CandidateRegistration | None:
        if principal.is_authenticated is not True:
            return None
        try:
            receipt = Member4AuthorizedExecutionAdapter.read_terminal_receipt(
                self._receipts, principal=principal, execution_id=scope.execution_run_id,
            )
            if (
                getattr(receipt, "is_trusted", None) is not True
                or getattr(receipt.status, "value", receipt.status) != "FAILED"
                or (receipt.workflow_id, receipt.workflow_revision_id) != (
                    scope.workflow_id, scope.workflow_revision_id,
                )
            ):
                return None
            original = self._workflows.get_authorized_revision(
                scope.workflow_id, scope.workflow_revision_id, principal, require_graph_digest=True,
            )
            candidate = self._workflows.get_authorized_revision(
                scope.workflow_id, candidate_revision_id, principal, require_graph_digest=True,
            )
            if (
                original.is_candidate or not candidate.is_candidate
                or candidate.source_revision_id != original.id or candidate.is_active or candidate.is_verified
                or fingerprint(original.snapshot) != original.graph_digest
                or fingerprint(candidate.snapshot) != candidate.graph_digest
            ):
                return None
            baseline = _baseline(original.snapshot)
            if (
                baseline is None or _baseline(candidate.snapshot) != baseline
                or original.requirements_baseline != dict(zip(("baseline_id", "baseline_digest"), baseline))
                or candidate.requirements_baseline != original.requirements_baseline
            ):
                return None
            return CandidateRegistration(
                scope, principal.principal_id,
                WorkflowSnapshot(scope.workflow_id, original.id, canonical(original.snapshot)),
                original.graph_digest,
                StructuralCandidateIdentity(scope.workflow_id, candidate.id, candidate.graph_digest),
                baseline,
            )
        except (HTTPException, ExecutionIntegrationError, PermissionError, ValueError):
            return None

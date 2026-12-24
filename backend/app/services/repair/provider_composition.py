"""Production adapter composition without changing application startup wiring."""

from dataclasses import asdict

from fastapi import HTTPException, Request
from sqlalchemy.exc import SQLAlchemyError

from app.core.security import (
    PERM_RECOVERY_READ, PERM_RECOVERY_WRITE, VerifiedPrincipal, get_current_principal,
)
from app.services.baseline_payload import (
    AuthorizedPlanSource, to_member6_original_requirements, verify_plan_digest_integrity,
)
from app.services.member4_execution_adapter import (
    ExecutionIntegrationError, Member4AuthorizedExecutionAdapter, VerifiedReceiptEvidence,
)
from app.services.member4_execution_bindings import M1ExecutionReceiptStore
from app.services.repair.composition_preflight import production_composition_blockers
from app.services.repair.consumer_adapter import RegisteredFailure, _baseline, check_registered_failure
from app.services.repair.diagnosis import DiagnosticNode, OriginalRequirements
from app.services.repair.durable_composition import (
    ScopedCandidateRegistrar, ScopedDurableVerifier, ScopedRecoveryHistory, ScopedRecoveryLedger, ScopedRevisionLifecycle,
)
from app.services.repair.graph_policy import canonical, fingerprint
from app.services.repair.integration import RepairAction, RepairBindings, RepairService
from app.services.repair.recovery_contracts import RecoveryScope
from app.services.repair.revision_policies import BaselineBindingReader
from app.services.repair.service import WorkflowSnapshot
from app.services.workflow_service import WorkflowService


def compose_production_repair(bindings: RepairBindings) -> RepairService:
    """Construct the service from host-approved dependencies for one request.

    This checks the composition shape. The host must independently accept provider
    authority and lifecycle behavior before calling it or mounting any routes.
    """
    blockers = production_composition_blockers(bindings)
    if blockers:
        raise ValueError("Incomplete repair composition: " + ", ".join(blockers))
    if (
        not isinstance(bindings.access, ScopedRepairReads)
        or bindings.failures is not bindings.access
        or bindings.snapshots is not bindings.access
        or not isinstance(bindings.attempts, ScopedRecoveryLedger)
        or bindings.access._scope != bindings.attempts.scope
        or bindings.attempts._authorize != bindings.access.can_write
        or bindings.recorder is not bindings.attempts
        or not isinstance(bindings.candidate_registrar, ScopedCandidateRegistrar)
        or bindings.candidate_registrar.ledger is not bindings.attempts
        or bindings.candidate_registrar._authorize != bindings.access.can_write
        or bindings.candidate_registrar._principal != bindings.access._principal
        or not isinstance(bindings.verifier, ScopedDurableVerifier)
        or bindings.verifier.scope != bindings.attempts.scope
        or bindings.attempts._verify_attempt != bindings.verifier.confirm_stored
        or not isinstance(bindings.lifecycle, ScopedRevisionLifecycle)
        or bindings.lifecycle.verifier is not bindings.verifier
        or bindings.lifecycle._authorize != bindings.access.can_write
        or not isinstance(bindings.history, ScopedRecoveryHistory)
        or bindings.history.verifier is not bindings.verifier
    ):
        raise ValueError("Incomplete repair composition: request-scoped durable providers")
    return RepairService(bindings)


class ScopedRepairReads:
    """Read-only M1/M4 adapters for one verified original failed run."""

    def __init__(self, workflows: WorkflowService, principal: VerifiedPrincipal, scope: RecoveryScope) -> None:
        self._workflows = workflows
        self._principal = principal
        self._scope = scope
        self._receipts = M1ExecutionReceiptStore(workflows, inputs={})

    def _original(self):
        principal, scope = self._principal, self._scope
        if principal.is_authenticated is not True or not principal.has_permission(PERM_RECOVERY_READ):
            return None
        evidence = Member4AuthorizedExecutionAdapter.read_terminal_evidence(
            self._receipts, principal=principal, execution_id=scope.execution_run_id,
        )
        if (
            not isinstance(evidence, VerifiedReceiptEvidence)
            or (evidence.principal_id, evidence.owner_id) != (principal.principal_id, principal.principal_id)
            or evidence.terminal_status != "FAILED"
            or (evidence.workflow_id, evidence.workflow_revision_id, evidence.execution_id)
            != (scope.workflow_id, scope.workflow_revision_id, scope.execution_run_id)
        ):
            return None
        revision = self._workflows.get_authorized_revision(
            scope.workflow_id, scope.workflow_revision_id, principal, require_graph_digest=True,
        )
        if (
            (revision.workflow_id, revision.id) != (scope.workflow_id, scope.workflow_revision_id)
            or revision.is_candidate
            or fingerprint(revision.snapshot) != revision.graph_digest
        ):
            return None
        if evidence.binding is not None:
            provenance = evidence.provenance
            baseline = _baseline(revision.snapshot)
            if (
                provenance is None or baseline is None
                or (provenance.baseline_id, provenance.baseline_digest) != baseline
                or revision.requirements_baseline != dict(zip(("baseline_id", "baseline_digest"), baseline))
            ):
                return None
        return evidence.receipt_snapshot(), revision

    def allows(self, request: Request, scope: RecoveryScope, action: RepairAction) -> bool:
        if scope != self._scope or action not in {"diagnose", "recover", "history"}:
            return False
        try:
            caller = get_current_principal(authorization=request.headers.get("Authorization"))
            permission = PERM_RECOVERY_WRITE if action == "recover" else PERM_RECOVERY_READ
            return caller == self._principal and caller.has_permission(permission) and self._original() is not None
        except _READ_ERRORS:
            return False

    def can_write(self, scope: RecoveryScope, *, require_active: bool) -> bool:
        if scope != self._scope or not self._principal.has_permission(PERM_RECOVERY_WRITE):
            return False
        try:
            if self._original() is None:
                return False
            if not require_active:
                return True
            workflow = self._workflows.authorize_workflow(scope.workflow_id, self._principal)
            return workflow.active_revision_id == scope.workflow_revision_id
        except _READ_ERRORS:
            return False

    def get_failure(self, scope: RecoveryScope):
        if scope != self._scope:
            return None
        try:
            source = self._original()
            if source is None:
                return None
            receipt, revision = source
            evidence = RegisteredFailure(
                scope, self._principal.principal_id, receipt.failed_node_id, receipt.error_code or "", "FAILED",
            )
            nodes = tuple(DiagnosticNode(node["id"], node["type"], {}) for node in revision.snapshot["nodes"])
            return check_registered_failure(
                {
                    "failure_information": {
                        **scope.model_dump(), "failed_node_id": receipt.failed_node_id,
                        "error_code": receipt.error_code, "error_message": "Protected execution failed.",
                    },
                    "diagnosis_context": {**scope.model_dump(), "nodes": [asdict(node) for node in nodes]},
                },
                scope=scope, subject_id=self._principal.principal_id, receipt=evidence,
            )
        except _READ_ERRORS:
            return None

    def save_snapshot(self, workflow_id: str, revision_id: str) -> WorkflowSnapshot | None:
        if (workflow_id, revision_id) != (self._scope.workflow_id, self._scope.workflow_revision_id):
            return None
        try:
            source = self._original()
            return WorkflowSnapshot(workflow_id, revision_id, canonical(source[1].snapshot)) if source else None
        except _READ_ERRORS:
            return None



class ScopedOriginalRequirements:
    """Project the exact stored plan bound to this authorized immutable revision."""

    def __init__(
        self,
        workflows: WorkflowService,
        principal: VerifiedPrincipal,
        scope: RecoveryScope,
        request: Request,
        plan_source: AuthorizedPlanSource,
        *,
        read_baseline_binding: BaselineBindingReader,
    ) -> None:
        self._workflows = workflows
        self._principal = principal
        self._scope = scope
        self._request = request
        self._plan_source = plan_source
        self._read_baseline_binding = read_baseline_binding

    def get_original_requirements(self, workflow_id: str, revision_id: str) -> OriginalRequirements | None:
        if (workflow_id, revision_id) != (self._scope.workflow_id, self._scope.workflow_revision_id):
            return None
        try:
            caller = get_current_principal(authorization=self._request.headers.get("Authorization"))
            if caller != self._principal or not caller.has_permission(PERM_RECOVERY_READ):
                return None
            revision = self._workflows.get_authorized_revision(
                workflow_id, revision_id, caller, require_graph_digest=True,
            )
            pair = _baseline(revision.snapshot)
            if (
                revision.is_candidate or pair is None or fingerprint(revision.snapshot) != revision.graph_digest
                or revision.requirements_baseline != dict(zip(("baseline_id", "baseline_digest"), pair))
                or self._read_baseline_binding(caller, workflow_id, revision_id) != pair
            ):
                return None
            plan = self._plan_source.read(self._request, *pair)
            if (
                plan is None or (plan.baseline_id, plan.baseline_digest) != pair
                or plan.schema_version != "1.1.0" or plan.contract_version != "1.1.0"
                or plan.status != "ready" or plan.plan_state != "ready" or plan.is_valid is not True
                or not plan.tasks or plan.contradictions or plan.validation_errors or plan.unsupported_capabilities
            ):
                return None
            verify_plan_digest_integrity(plan)
            return to_member6_original_requirements(plan)
        except _READ_ERRORS:
            return None


_READ_ERRORS = (
    HTTPException, ExecutionIntegrationError, SQLAlchemyError, PermissionError,
    TypeError, ValueError, KeyError, AttributeError,
)

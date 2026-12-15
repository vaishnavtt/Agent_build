"""Fail-closed authenticated Reliability Lab boundary.

Routes deliberately resolve the exact immutable revision before reporting that
the still-unwired authoritative baseline/receipt composition is unavailable.
They never execute a workflow or accept caller-supplied evidence.
"""
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.core.security import PERM_WORKFLOW_READ, VerifiedPrincipal, require_permission
from app.database.session import get_db
from app.schemas.reliability import ReliabilityRevisionRequest
from app.services.workflow_service import WorkflowService

router = APIRouter()


def _authorize_exact_revision(workflow_id: str, request: ReliabilityRevisionRequest, db: Session, principal: VerifiedPrincipal):
    return WorkflowService(db).get_authorized_revision(
        workflow_id, request.workflow_revision_id, principal, include_inactive=True,
    )


def _unavailable() -> None:
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="RELIABILITY_EVIDENCE_UNAVAILABLE: authoritative revision-bound baseline and trusted receipt-to-case binding are not configured.",
    )


def _orchestrator(request: Request):
    """Host composition may attach a real provider-backed orchestrator to app state."""
    return getattr(request.app.state, "reliability_orchestrator", None)


@router.post("/{workflow_id}/reliability/scenarios")
def generate_scenarios(workflow_id: str, request: ReliabilityRevisionRequest, http_request: Request,
                       db: Session = Depends(get_db),
                       principal: VerifiedPrincipal = Depends(require_permission(PERM_WORKFLOW_READ))):
    revision = _authorize_exact_revision(workflow_id, request, db, principal)
    service = _orchestrator(http_request)
    if service is not None:
        from app.services.repair.recovery_contracts import RecoveryScope
        scenarios = service.scenarios(principal, RecoveryScope(workflow_id=workflow_id,
            workflow_revision_id=revision.id, execution_run_id="reliability-scenarios"))
        if scenarios is not None:
            return {"workflow_id": workflow_id, "workflow_revision_id": revision.id,
                    "scenarios": [{"case_id": item.case_id, "definition_digest": item.definition_digest,
                                   "input_digest": item.input_digest, "sample_input": item.input_payload,
                                   "typed_assertions": [a.model_dump() for a in item.typed_assertions], "status": item.status}
                                  for item in scenarios]}
    _unavailable()


@router.post("/{workflow_id}/reliability/run")
def run_reliability(workflow_id: str, request: ReliabilityRevisionRequest,
                    db: Session = Depends(get_db),
                    principal: VerifiedPrincipal = Depends(require_permission(PERM_WORKFLOW_READ))):
    _authorize_exact_revision(workflow_id, request, db, principal)
    _unavailable()


@router.post("/{workflow_id}/regression/compare")
def compare_regression(workflow_id: str, request: ReliabilityRevisionRequest,
                       db: Session = Depends(get_db),
                       principal: VerifiedPrincipal = Depends(require_permission(PERM_WORKFLOW_READ))):
    _authorize_exact_revision(workflow_id, request, db, principal)
    _unavailable()

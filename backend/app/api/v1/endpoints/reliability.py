"""Fail-closed authenticated Reliability Lab boundary.

Routes deliberately resolve the exact immutable revision before reporting that
the still-unwired authoritative baseline/receipt composition is unavailable.
They never execute a workflow or accept caller-supplied evidence.
"""
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.core.security import PERM_WORKFLOW_READ, VerifiedPrincipal, require_permission
from app.database.session import get_db
from app.schemas.reliability import ReliabilityRevisionRequest, RegisteredReliabilityScenarioResponse
from pydantic import ValidationError
from app.services.workflow_service import WorkflowService
from app.services.member4_execution_adapter import _input_digest, ExecutionIntegrationError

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


@router.post("/{workflow_id}/reliability/scenarios", response_model=RegisteredReliabilityScenarioResponse)
def generate_scenarios(workflow_id: str, request: ReliabilityRevisionRequest, http_request: Request,
                       db: Session = Depends(get_db),
                       principal: VerifiedPrincipal = Depends(require_permission(PERM_WORKFLOW_READ))):
    revision = _authorize_exact_revision(workflow_id, request, db, principal)
    service = getattr(http_request.app.state, "reliability_orchestrator", None)
    if service is None:
        _unavailable()
    from app.services.repair.recovery_contracts import RecoveryScope
    scenarios = service.scenarios(principal, RecoveryScope(workflow_id=workflow_id,
        workflow_revision_id=revision.id, execution_run_id="reliability-scenarios"))
    if not scenarios:
        _unavailable()
    categories = {"normal": [], "robustness": [], "edge": []}
    seen = set()
    try:
        baseline = (scenarios[0].baseline_id, scenarios[0].baseline_digest)
        for item in scenarios:
            if (not isinstance(item.case_id, str) or not item.case_id.strip()
                    or item.case_id in seen or item.status != "NOT_RUN"
                    or item.category not in categories
                    or (item.baseline_id, item.baseline_digest) != baseline
                    or item.input_digest != _input_digest(item.input_payload)):
                _unavailable()
            seen.add(item.case_id)
            categories[item.category].append({
                "scenario_id": item.case_id, "case_id": item.case_id,
                "definition_digest": item.definition_digest, "input_digest": item.input_digest,
                "sample_input": item.input_payload,
                "typed_assertions": [a.model_dump() for a in item.typed_assertions], "status": item.status,
            })
        return RegisteredReliabilityScenarioResponse.model_validate({
            "kind": "registered_scenarios", "workflow_id": workflow_id,
            "workflow_revision_id": revision.id, "baseline_id": baseline[0],
            "baseline_digest": baseline[1], "validation_evidence": None,
            "total_scenarios": len(scenarios), "scenarios_by_category": categories,
        })
    except (AttributeError, TypeError, ValueError, ValidationError, ExecutionIntegrationError):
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

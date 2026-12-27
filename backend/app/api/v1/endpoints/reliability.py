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
from app.services.reliability.revision_scenarios import ScenarioEvidenceInvalid, ScenarioInventoryIncomplete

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
    service = getattr(http_request.app.state, "revision_scenario_service", None)
    if service is None:
        _unavailable()
    try:
        scenarios = service.scenarios(principal, workflow_id=workflow_id, workflow_revision_id=revision.id)
    except PermissionError:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="SCENARIO_ACCESS_DENIED") from None
    except ScenarioInventoryIncomplete:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="SCENARIO_INVENTORY_INCOMPLETE") from None
    except ScenarioEvidenceInvalid:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="SCENARIO_EVIDENCE_INVALID") from None
    if scenarios is None:
        _unavailable()
    categories = {"normal": [], "robustness": [], "edge": []}
    seen = set()
    try:
        for definition in scenarios.definitions:
            case = definition.case
            if (not isinstance(case.test_case_id, str) or not case.test_case_id.strip()
                    or case.test_case_id in seen or case.status != "NOT_RUN"
                    or case.category not in categories):
                raise ScenarioEvidenceInvalid("Invalid scenario projection")
            seen.add(case.test_case_id)
            categories[case.category].append({
                "scenario_id": case.test_case_id, "case_id": case.test_case_id,
                "definition_revision_id": definition.reference.definition_revision_id,
                "definition_digest": definition.digest, "input_digest": _input_digest(case.sample_input),
                "sample_input": case.sample_input,
                "typed_assertions": [a.model_dump() for a in case.typed_assertions], "status": "NOT_RUN",
            })
        return RegisteredReliabilityScenarioResponse.model_validate({
            "kind": "registered_scenarios", "workflow_id": workflow_id,
            "workflow_revision_id": revision.id, "baseline_id": scenarios.baseline_id,
            "baseline_digest": scenarios.baseline_digest, "validation_evidence": None,
            "total_scenarios": len(scenarios.definitions), "scenarios_by_category": categories,
        })
    except (AttributeError, TypeError, ValueError, ValidationError, ExecutionIntegrationError):
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="SCENARIO_EVIDENCE_INVALID") from None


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

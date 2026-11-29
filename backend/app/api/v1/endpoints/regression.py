import json
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Body, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.schemas.regression import RegressionCompareRequest, RegressionReport
from app.services.regression import (
    RegressionComparisonError,
    RegressionService,
    compute_workflow_fingerprint,
)
from app.services.workflow_service import WorkflowService

router = APIRouter()


def _ensure_list(value: Any) -> List[Dict[str, Any]]:
    """Ensure persisted JSON column values are returned as a list of dicts."""
    if value is None:
        return []
    if isinstance(value, str):
        parsed = json.loads(value)
        return parsed if isinstance(parsed, list) else []
    if isinstance(value, list):
        return value
    return []


@router.post(
    "/{workflow_id}/regression/compare",
    response_model=RegressionReport,
    status_code=status.HTTP_200_OK,
    summary="Compare Pre-Repair and Post-Repair Results",
    description=(
        "Reserved for server-verified immutable execution evidence. The local member-5 "
        "branch does not contain the authoritative execution-record and revision contracts, "
        "so caller-provided statuses are fail-closed and cannot establish a regression verdict."
    ),
)
def compare_regression_results(
    workflow_id: str,
    payload: Optional[RegressionCompareRequest] = Body(default=None),
    db: Session = Depends(get_db),
) -> RegressionReport:
    service = WorkflowService(db)
    workflow = service.get_workflow(workflow_id)
    if not workflow:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workflow with ID '{workflow_id}' not found.",
        )

    # Do not treat request bodies as execution evidence.  Member 4's remote
    # contract persists execution records, immutable workflow revisions, and
    # owner checks; none of those models/services are present on member-5.
    # Returning a report here would let a caller manufacture PASSED results and
    # obtain VERIFIED_SUCCESS, which is worse than an unavailable integration.
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail={
            "code": "REGRESSION_EVIDENCE_UNAVAILABLE",
            "message": (
                "Regression comparison requires authoritative, server-verified baseline "
                "and candidate execution evidence bound to immutable workflow revisions. "
                "That persistence contract is unavailable on this branch; caller-supplied "
                "statuses and fingerprints are intentionally not trusted."
            ),
        },
    )

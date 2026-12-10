"""Official plan ingress. The host must configure an authorized immutable plan reader."""

from typing import Any, Protocol

from fastapi import APIRouter, HTTPException, Request

from app.schemas.canonical_workflow import WorkflowCreate
from app.schemas.requirement_analysis import ExecutionPlanResponse
from app.services.official_plan_assembly import PlanRejected, generate_verified_plan, preflight


class AuthorizedPlanReader(Protocol):
    def read(self, request: Request, baseline_id: str, baseline_digest: str) -> ExecutionPlanResponse | None:
        """Return the immutable approved plan only for the authenticated requesting principal."""
        ...


router = APIRouter()


@router.post("/generate", response_model=WorkflowCreate, status_code=201)
def generate_workflow(plan: dict[str, Any], request: Request) -> WorkflowCreate:
    try:
        preflight(plan)
    except PlanRejected as error:
        raise HTTPException(422, detail={"code": "EXECUTION_PLAN_REJECTED", "message": str(error)}) from None

    reader: AuthorizedPlanReader | None = getattr(request.app.state, "authorized_plan_reader", None)
    if reader is None:
        raise HTTPException(503, detail={"code": "BASELINE_VERIFICATION_UNAVAILABLE"})
    try:
        approved = reader.read(request, plan["baseline_id"], plan["baseline_digest"])
    except PermissionError:
        raise HTTPException(403, detail={"code": "PLAN_ACCESS_DENIED"}) from None
    if approved is None:
        raise HTTPException(404, detail={"code": "AUTHORIZED_PLAN_NOT_FOUND"})
    try:
        return generate_verified_plan(plan, authorized_plan=approved)
    except PermissionError:
        raise HTTPException(409, detail={"code": "AUTHORIZED_PLAN_MISMATCH"}) from None
    except (PlanRejected, ValueError):
        raise HTTPException(422, detail={"code": "INVALID_GENERATED_WORKFLOW"}) from None

"""Official plan ingress. The host must configure an authorized immutable plan reader."""

from typing import Any, Protocol

from fastapi import APIRouter, HTTPException, Request

from app.core.security import PERM_WORKFLOW_WRITE, get_current_principal, require_permission
from app.schemas.canonical_workflow import WorkflowCreate
from app.schemas.requirement_analysis import ExecutionPlanResponse
from app.services.baseline_payload import BaselineMutationError, BaselineReferenceError, verify_authorized_plan_readback
from app.services.official_plan_assembly import PlanRejected, generate_verified_plan, preflight


class AuthorizedPlanReader(Protocol):
    def read(self, request: Request, baseline_id: str, baseline_digest: str) -> ExecutionPlanResponse | None:
        """Return the exact immutable plan scoped to request.state.verified_principal."""
        ...


router = APIRouter()
authorize_generation = require_permission(PERM_WORKFLOW_WRITE)


@router.get("/capabilities/openapi.json", include_in_schema=False)
def workflow_capability_document(request: Request) -> dict[str, Any]:
    """Serve the actual application schema through the existing API gateway."""
    if not request.app.openapi_url:
        raise HTTPException(status_code=404, detail="OpenAPI is disabled.")
    return request.app.openapi()


@router.post("/generate", response_model=WorkflowCreate, status_code=201)
def generate_workflow(plan: dict[str, Any], request: Request) -> WorkflowCreate:
    try:
        preflight(plan)
    except PlanRejected as error:
        raise HTTPException(422, detail={"code": "EXECUTION_PLAN_REJECTED", "message": str(error)}) from None

    reader: AuthorizedPlanReader | None = getattr(request.app.state, "authorized_plan_reader", None)
    if reader is None:
        raise HTTPException(503, detail={"code": "BASELINE_VERIFICATION_UNAVAILABLE"})
    # Keep the existing 422/503 contract for rejected plans and unavailable storage.
    # A configured reader is reachable only with a server-verified principal.
    principal = get_current_principal(authorization=request.headers.get("Authorization"))
    request.state.verified_principal = authorize_generation(principal)
    try:
        approved = reader.read(request, plan["baseline_id"], plan["baseline_digest"])
    except PermissionError:
        raise HTTPException(403, detail={"code": "PLAN_ACCESS_DENIED"}) from None
    if approved is None:
        raise HTTPException(404, detail={"code": "AUTHORIZED_PLAN_NOT_FOUND"})
    try:
        verified_plan = verify_authorized_plan_readback(plan, approved)
        return generate_verified_plan(plan, authorized_plan=verified_plan)
    except (PermissionError, BaselineMutationError, BaselineReferenceError):
        raise HTTPException(409, detail={"code": "AUTHORIZED_PLAN_MISMATCH"}) from None
    except (PlanRejected, ValueError):
        raise HTTPException(422, detail={"code": "INVALID_GENERATED_WORKFLOW"}) from None

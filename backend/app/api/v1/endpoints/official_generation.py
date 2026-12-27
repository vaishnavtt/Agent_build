"""Official plan ingress. The host must configure an authorized immutable plan reader."""

from typing import Any, Optional, Protocol

from fastapi import APIRouter, HTTPException, Request

from app.core.security import PERM_WORKFLOW_WRITE, get_current_principal, require_permission
from app.schemas.canonical_workflow import WorkflowCreate
from app.schemas.requirement_analysis import ExecutionPlanResponse
from app.services.baseline_payload import BaselineMutationError, BaselineReferenceError, verify_authorized_plan_readback
from app.services.official_plan_assembly import PlanRejected, generate_verified_plan, preflight, register_authoritative_baseline


class AuthorizedPlanReader(Protocol):
    def read(self, request: Request, baseline_id: str, baseline_digest: str) -> ExecutionPlanResponse | None:
        """Return the exact immutable plan scoped to request.state.verified_principal."""
        ...


class AuthoritativeBaselineRegistrar(Protocol):
    def register(self, envelope: dict[str, Any]) -> Optional[Any]:
        ...


router = APIRouter()
authorize_generation = require_permission(PERM_WORKFLOW_WRITE)


def _resolve_request_registrar(request: Request) -> Optional[Any]:
    registrar = getattr(request.app.state, "authorized_baseline_registrar", None)
    if registrar is None:
        return None
    bind_request = getattr(registrar, "bind_request", None)
    if callable(bind_request):
        return bind_request(request)
    return registrar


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
    # A configured reader/registrar is reachable only with a server-verified principal.
    principal = get_current_principal(authorization=request.headers.get("Authorization"))
    request.state.verified_principal = authorize_generation(principal)
    registrar = _resolve_request_registrar(request)
    try:
        # Register the authoritative baseline before workflow generation.
        # Member 1 registration is idempotent for the same canonical baseline identity.
        register_authoritative_baseline(plan, registrar=registrar)
    except PermissionError:
        raise HTTPException(403, detail={"code": "PLAN_ACCESS_DENIED"}) from None
    except (BaselineReferenceError, BaselineMutationError):
        raise HTTPException(422, detail={"code": "EXECUTION_PLAN_REJECTED"}) from None
    except Exception as error:
        # Fail closed on missing/unavailable provider configuration or persistence failures.
        from app.services.baseline_payload import BaselineRegistrationError

        if isinstance(error, BaselineRegistrationError):
            raise HTTPException(503, detail={"code": "BASELINE_VERIFICATION_UNAVAILABLE"}) from None
        raise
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

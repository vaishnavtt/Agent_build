from typing import List, Optional
from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from app.core.security import (
    PERM_EXECUTION_READ,
    PERM_EXECUTION_WRITE,
    PERM_REVISION_PROMOTE,
    PERM_REVISION_READ,
    PERM_REVISION_RESTORE,
    PERM_WORKFLOW_DELETE,
    PERM_WORKFLOW_READ,
    PERM_WORKFLOW_VALIDATE,
    PERM_WORKFLOW_WRITE,
    VerifiedPrincipal,
    require_permission,
)
from app.database.session import get_db
from app.schemas.workflow import (
    ExecutionClaimOutcome,
    ExecutionClaimRequest,
    ExecutionClaimResponse,
    WorkflowCandidateRevisionCreate,
    WorkflowCreate,
    WorkflowExecutionCreate,
    WorkflowExecutionRead,
    WorkflowRead,
    WorkflowRevisionPromoteRequest,
    WorkflowRevisionRead,
    WorkflowRevisionRestoreRequest,
    WorkflowUpdate,
    WorkflowValidateRequest,
    WorkflowValidateResponse,
)
from app.services.requirement_baseline_service import BaselineAuthorizationError
from app.services.workflow_service import (
    IdempotencyConflictError,
    RevisionConflictError,
    RevisionEligibilityError,
    WorkflowService,
)

router = APIRouter()


@router.get(
    "",
    response_model=List[WorkflowRead],
    status_code=status.HTTP_200_OK,
    summary="List Workflows",
    description="Retrieve list of active agent workflows scoped to the authenticated principal.",
)
def list_workflows(
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    status: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    principal: VerifiedPrincipal = Depends(require_permission(PERM_WORKFLOW_READ)),
) -> List[WorkflowRead]:
    service = WorkflowService(db)
    return service.list_workflows(
        skip=skip,
        limit=limit,
        status=status,
        owner_id=principal.principal_id,
        include_all_owners=(principal.is_admin or principal.is_service_principal),
    )


@router.post(
    "",
    response_model=WorkflowRead,
    status_code=status.HTTP_201_CREATED,
    summary="Create Workflow",
    description="Persist a new authoritative workflow graph and initialize immutable Revision 1.",
)
def create_workflow(
    workflow_in: WorkflowCreate,
    db: Session = Depends(get_db),
    principal: VerifiedPrincipal = Depends(require_permission(PERM_WORKFLOW_WRITE)),
) -> WorkflowRead:
    service = WorkflowService(db)
    try:
        return service.create_workflow(
            workflow_in, creator_id=principal.principal_id, principal=principal
        )
    except RevisionEligibilityError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from None
    except BaselineAuthorizationError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from None


@router.get(
    "/{workflow_id}",
    response_model=WorkflowRead,
    status_code=status.HTTP_200_OK,
    summary="Get Workflow",
    description="Retrieve a specific workflow graph by its unique ID.",
)
def get_workflow(
    workflow_id: str,
    db: Session = Depends(get_db),
    principal: VerifiedPrincipal = Depends(require_permission(PERM_WORKFLOW_READ)),
) -> WorkflowRead:
    service = WorkflowService(db)
    return service.authorize_workflow(workflow_id, principal)


@router.put(
    "/{workflow_id}",
    response_model=WorkflowRead,
    status_code=status.HTTP_200_OK,
    summary="Update Workflow",
    description="Update workflow configuration, nodes, and edges and append an immutable revision.",
)
def update_workflow(
    workflow_id: str,
    workflow_in: WorkflowUpdate,
    db: Session = Depends(get_db),
    principal: VerifiedPrincipal = Depends(require_permission(PERM_WORKFLOW_WRITE)),
) -> WorkflowRead:
    service = WorkflowService(db)
    service.authorize_workflow(workflow_id, principal)
    try:
        workflow = service.update_workflow(
            workflow_id,
            workflow_in,
            modifier_id=principal.principal_id,
            principal=principal,
            expected_active_revision_id=workflow_in.expected_active_revision_id,
        )
    except RevisionConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from None
    except RevisionEligibilityError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from None
    except BaselineAuthorizationError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from None
    if not workflow:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workflow with ID '{workflow_id}' not found.",
        )
    return workflow


@router.delete(
    "/{workflow_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete Workflow",
    description="Soft-delete workflow graph by marking it inactive.",
)
def delete_workflow(
    workflow_id: str,
    hard_delete: bool = Query(False),
    db: Session = Depends(get_db),
    principal: VerifiedPrincipal = Depends(require_permission(PERM_WORKFLOW_DELETE)),
):
    service = WorkflowService(db)
    service.authorize_workflow(workflow_id, principal, include_inactive=hard_delete)
    success = service.delete_workflow(workflow_id, hard_delete=hard_delete)
    if not success:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workflow with ID '{workflow_id}' not found.",
        )
    return None


@router.get(
    "/{workflow_id}/revisions",
    response_model=List[WorkflowRevisionRead],
    status_code=status.HTTP_200_OK,
    summary="List Workflow Revisions",
)
def list_workflow_revisions(
    workflow_id: str,
    db: Session = Depends(get_db),
    principal: VerifiedPrincipal = Depends(require_permission(PERM_REVISION_READ)),
) -> List[WorkflowRevisionRead]:
    service = WorkflowService(db)
    service.authorize_workflow(workflow_id, principal, include_inactive=True)
    return service.list_revisions(workflow_id)


@router.post(
    "/{workflow_id}/revisions/candidate",
    response_model=WorkflowRevisionRead,
    status_code=status.HTTP_201_CREATED,
    summary="Register Candidate Revision",
    description="Persistently register an isolated candidate revision without altering the active workflow revision.",
)
def register_candidate_revision(
    workflow_id: str,
    candidate_in: WorkflowCandidateRevisionCreate,
    db: Session = Depends(get_db),
    principal: VerifiedPrincipal = Depends(require_permission(PERM_WORKFLOW_WRITE)),
) -> WorkflowRevisionRead:
    service = WorkflowService(db)
    try:
        return service.register_candidate_revision(
            workflow_id, candidate_in, principal=principal
        )
    except RevisionEligibilityError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from None
    except BaselineAuthorizationError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from None


@router.get(
    "/{workflow_id}/revisions/last-working",
    response_model=WorkflowRevisionRead,
    status_code=status.HTTP_200_OK,
    summary="Get Last Working Revision",
)
def get_last_working_revision(
    workflow_id: str,
    db: Session = Depends(get_db),
    principal: VerifiedPrincipal = Depends(require_permission(PERM_REVISION_READ)),
) -> WorkflowRevisionRead:
    service = WorkflowService(db)
    service.authorize_workflow(workflow_id, principal, include_inactive=True)
    rev = service.get_last_working_revision(workflow_id)
    if not rev:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No verified working revision found for workflow '{workflow_id}'.",
        )
    return rev


@router.get(
    "/{workflow_id}/revisions/{revision_id}",
    response_model=WorkflowRevisionRead,
    status_code=status.HTTP_200_OK,
    summary="Get Workflow Revision",
)
def get_workflow_revision(
    workflow_id: str,
    revision_id: str,
    db: Session = Depends(get_db),
    principal: VerifiedPrincipal = Depends(require_permission(PERM_REVISION_READ)),
) -> WorkflowRevisionRead:
    service = WorkflowService(db)
    return service.get_authorized_revision(workflow_id, revision_id, principal)


@router.post(
    "/{workflow_id}/revisions/{revision_id}/promote",
    response_model=WorkflowRevisionRead,
    status_code=status.HTTP_200_OK,
    summary="Promote Verified Revision",
)
def promote_workflow_revision(
    workflow_id: str,
    revision_id: str,
    payload: WorkflowRevisionPromoteRequest,
    db: Session = Depends(get_db),
    principal: VerifiedPrincipal = Depends(require_permission(PERM_REVISION_PROMOTE)),
) -> WorkflowRevisionRead:
    service = WorkflowService(db)
    service.authorize_workflow(workflow_id, principal, include_inactive=True)
    try:
        return service.promote_revision(
            workflow_id,
            revision_id,
            expected_active_revision_id=payload.expected_active_revision_id,
            execution_id=payload.execution_id,
        )
    except RevisionConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except RevisionEligibilityError as exc:
        raise HTTPException(status_code=status.HTTP_412_PRECONDITION_FAILED, detail=str(exc))


@router.post(
    "/{workflow_id}/revisions/{revision_id}/restore",
    response_model=WorkflowRevisionRead,
    status_code=status.HTTP_200_OK,
    summary="Restore Verified Revision",
)
def restore_workflow_revision(
    workflow_id: str,
    revision_id: str,
    payload: WorkflowRevisionRestoreRequest,
    db: Session = Depends(get_db),
    principal: VerifiedPrincipal = Depends(require_permission(PERM_REVISION_RESTORE)),
) -> WorkflowRevisionRead:
    service = WorkflowService(db)
    service.authorize_workflow(workflow_id, principal, include_inactive=True)
    try:
        return service.restore_revision(
            workflow_id,
            revision_id,
            modifier_id=principal.principal_id,
            expected_active_revision_id=payload.expected_active_revision_id,
            summary=payload.summary,
        )
    except RevisionConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except RevisionEligibilityError as exc:
        raise HTTPException(status_code=status.HTTP_412_PRECONDITION_FAILED, detail=str(exc))


@router.post(
    "/validate",
    response_model=WorkflowValidateResponse,
    status_code=status.HTTP_200_OK,
    summary="Validate Workflow Graph",
    description="Validates topology, required connections, and node configurations.",
)
def validate_workflow(
    payload: WorkflowValidateRequest,
    principal: VerifiedPrincipal = Depends(require_permission(PERM_WORKFLOW_VALIDATE)),
) -> WorkflowValidateResponse:
    nodes = payload.nodes
    edges = payload.edges

    issues = []
    if not nodes:
        issues.append(
            {
                "id": "err-no-nodes",
                "category": "structural",
                "severity": "error",
                "title": "No Components in Workflow",
                "description": "The workflow contains no building blocks.",
                "suggestedFix": "Add at least one START block and one FINISH block.",
            }
        )

    has_start = any(
        n.get("data", {}).get("componentType") == "Input"
        or n.get("type") == "Input"
        or n.get("data", {}).get("label", "").lower() == "start"
        for n in nodes
    )
    if nodes and not has_start:
        issues.append(
            {
                "id": "warn-no-start",
                "category": "structural",
                "severity": "warning",
                "title": "Missing Start Step",
                "description": "Your agent does not have a designated entry step.",
                "suggestedFix": "Add a START (Input) block to capture incoming information.",
            }
        )

    if len(nodes) > 1:
        connected_node_ids = set()
        for e in edges:
            connected_node_ids.add(e.get("source"))
            connected_node_ids.add(e.get("target"))

        disconnected = [n for n in nodes if n.get("id") not in connected_node_ids]
        for d in disconnected:
            name = d.get("data", {}).get("label") or d.get("id")
            issues.append(
                {
                    "id": f"conn-{d.get('id')}",
                    "nodeId": d.get("id"),
                    "category": "connection",
                    "severity": "warning",
                    "title": f"'{name}' is Disconnected",
                    "description": "This step is not linked to any other step in the workflow.",
                    "suggestedFix": "Drag a connector line to link this step into your agent's flow.",
                }
            )

    is_valid = not any(i["severity"] == "error" for i in issues)
    error_count = sum(1 for i in issues if i["severity"] == "error")
    warn_count = sum(1 for i in issues if i["severity"] == "warning")
    score = max(0, 100 - (error_count * 30 + warn_count * 10))

    return WorkflowValidateResponse(
        is_valid=is_valid,
        readiness_score=score,
        issues=issues,
        metrics={
            "total_nodes": len(nodes),
            "total_edges": len(edges),
            "errors": error_count,
            "warnings": warn_count,
        },
    )


@router.post(
    "/{workflow_id}/executions/claim",
    response_model=ExecutionClaimResponse,
    status_code=status.HTTP_200_OK,
    summary="Atomically Claim Workflow Execution",
    description=(
        "Atomically claim an execution slot by (workflow_id, idempotency_key, revision_id, input_digest). "
        "Returns HTTP 201 for NEWLY_CLAIMED, HTTP 200 for IN_PROGRESS/COMPLETED, and HTTP 409 for CONFLICT."
    ),
)
def claim_execution(
    workflow_id: str,
    claim_in: ExecutionClaimRequest,
    db: Session = Depends(get_db),
    principal: VerifiedPrincipal = Depends(require_permission(PERM_EXECUTION_WRITE)),
):
    service = WorkflowService(db)
    service.authorize_workflow(workflow_id, principal)
    result = service.claim_execution(workflow_id, claim_in)
    if result.outcome == ExecutionClaimOutcome.NEWLY_CLAIMED:
        http_code = status.HTTP_201_CREATED
    elif result.outcome == ExecutionClaimOutcome.CONFLICT:
        http_code = status.HTTP_409_CONFLICT
    else:
        http_code = status.HTTP_200_OK
    return JSONResponse(status_code=http_code, content=jsonable_encoder(result))


@router.post(
    "/{workflow_id}/execute",
    response_model=WorkflowExecutionRead,
    status_code=status.HTTP_201_CREATED,
    summary="Record Workflow Execution",
    description="Persist runtime execution telemetry in SQLite.",
)
def record_execution(
    workflow_id: str,
    execution_in: WorkflowExecutionCreate,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
    principal: VerifiedPrincipal = Depends(require_permission(PERM_EXECUTION_WRITE)),
) -> WorkflowExecutionRead:
    service = WorkflowService(db)
    service.authorize_workflow(workflow_id, principal)
    try:
        return service.create_execution(
            execution_in,
            workflow_id=workflow_id,
            idempotency_key=idempotency_key or execution_in.idempotency_key,
            trusted_runner=(principal.is_service_principal or principal.is_admin),
        )
    except IdempotencyConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))


@router.get(
    "/{workflow_id}/executions",
    response_model=List[WorkflowExecutionRead],
    status_code=status.HTTP_200_OK,
    summary="List Workflow Executions",
    description="Get execution history for a workflow.",
)
def list_workflow_executions(
    workflow_id: str,
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    status: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    principal: VerifiedPrincipal = Depends(require_permission(PERM_EXECUTION_READ)),
) -> List[WorkflowExecutionRead]:
    service = WorkflowService(db)
    service.authorize_workflow(workflow_id, principal, include_inactive=True)
    return service.list_executions(
        workflow_id=workflow_id,
        skip=skip,
        limit=limit,
        status=status,
        owner_id=principal.principal_id,
        include_all_owners=(principal.is_admin or principal.is_service_principal),
    )

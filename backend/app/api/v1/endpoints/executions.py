from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.core.security import (
    PERM_EXECUTION_READ,
    PERM_EXECUTION_WRITE,
    VerifiedPrincipal,
    authorize_workflow_owner,
    require_permission,
)
from app.database.session import get_db
from app.schemas.workflow import WorkflowExecutionRead, WorkflowExecutionUpdate
from app.services.workflow_service import WorkflowService

router = APIRouter()


@router.get(
    "/{execution_id}",
    response_model=WorkflowExecutionRead,
    status_code=status.HTTP_200_OK,
    summary="Get Execution Record",
)
def get_execution(
    execution_id: str,
    db: Session = Depends(get_db),
    principal: VerifiedPrincipal = Depends(require_permission(PERM_EXECUTION_READ)),
) -> WorkflowExecutionRead:
    service = WorkflowService(db)
    record = service.get_execution(execution_id)
    if not record:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Execution record with ID '{execution_id}' not found.",
        )
    if record.workflow:
        authorize_workflow_owner(record.workflow, principal)
    elif not (principal.is_admin or principal.is_service_principal):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Access denied: execution '{execution_id}' has no accessible workflow owner.",
        )
    return record


@router.patch(
    "/{execution_id}",
    response_model=WorkflowExecutionRead,
    status_code=status.HTTP_200_OK,
    summary="Update Execution Record",
)
def update_execution(
    execution_id: str,
    execution_in: WorkflowExecutionUpdate,
    db: Session = Depends(get_db),
    principal: VerifiedPrincipal = Depends(require_permission(PERM_EXECUTION_WRITE)),
) -> WorkflowExecutionRead:
    service = WorkflowService(db)
    record = service.get_execution(execution_id)
    if not record:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Execution record with ID '{execution_id}' not found.",
        )
    if record.workflow:
        authorize_workflow_owner(record.workflow, principal)
    elif not (principal.is_admin or principal.is_service_principal):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Access denied: execution '{execution_id}' has no accessible workflow owner.",
        )
    return service.update_execution(execution_id, execution_in)


@router.get(
    "",
    response_model=List[WorkflowExecutionRead],
    status_code=status.HTTP_200_OK,
    summary="List All Executions",
)
def list_all_executions(
    workflow_id: Optional[str] = Query(None),
    revision_id: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    db: Session = Depends(get_db),
    principal: VerifiedPrincipal = Depends(require_permission(PERM_EXECUTION_READ)),
) -> List[WorkflowExecutionRead]:
    service = WorkflowService(db)
    return service.list_executions(
        workflow_id=workflow_id,
        revision_id=revision_id,
        skip=skip,
        limit=limit,
        status=status,
        owner_id=principal.principal_id,
        include_all_owners=(principal.is_admin or principal.is_service_principal),
    )


"""Member 4 authorized-execution endpoints over Member 1's services.

POST /workflows/{workflow_id}/executions
    Execute an exact, owner-authorized immutable revision through the M4
    adapter (M1 claim → M4 runner → M1 durable terminal receipt).

GET /member4-executions/{execution_id}/receipt
    Read a terminal receipt through owner-authorized lookup.

Terminal evidence is written only by the in-process binding
(``M1ExecutionReceiptStore.persist_terminal``); no route here accepts
client-supplied terminal evidence.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.security import (
    PERM_EXECUTION_READ,
    PERM_EXECUTION_WRITE,
    VerifiedPrincipal,
    require_permission,
)
from app.database.session import get_db
from app.services.member4_execution_adapter import (
    IdempotencyConflict,
    InvalidExecutionInput,
    ReceiptIntegrityError,
    ReceiptUnavailable,
    WorkflowRevisionUnavailable,
)
from app.services.member4_execution_bindings import (
    build_authorized_execution_adapter,
    jsonable,
)

router = APIRouter(tags=["Member4 Authorized Execution"])


class AuthorizedExecuteRequest(BaseModel):
    workflow_revision_id: str = Field(..., min_length=1, max_length=128)
    idempotency_key: str = Field(..., min_length=1, max_length=100)
    inputs: Dict[str, Any] = Field(default_factory=dict)


class AuthorizedExecuteResponse(BaseModel):
    execution_id: str
    status: str
    receipt: Optional[Dict[str, Any]] = None


def _receipt_dict(receipt) -> Optional[Dict[str, Any]]:
    if receipt is None:
        return None
    return {
        "execution_id": receipt.execution_id,
        "owner_id": receipt.owner_id,
        "workflow_id": receipt.workflow_id,
        "workflow_revision_id": receipt.workflow_revision_id,
        "idempotency_key": receipt.idempotency_key,
        "input_digest": receipt.input_digest,
        "status": receipt.status.value if hasattr(receipt.status, "value") else receipt.status,
        "output_result": jsonable(receipt.output_result),
        "error_message": receipt.error_message,
        "error_code": receipt.error_code,
        "failed_node_id": receipt.failed_node_id,
        "node_logs": jsonable(receipt.node_logs),
        "metrics": jsonable(receipt.metrics),
    }


def _map_adapter_error(exc: Exception) -> HTTPException:
    if isinstance(exc, PermissionError):
        return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied.")
    if isinstance(exc, (WorkflowRevisionUnavailable, ReceiptUnavailable)):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, IdempotencyConflict):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    if isinstance(exc, InvalidExecutionInput):
        return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    if isinstance(exc, ReceiptIntegrityError):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    return HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Execution failed.")


@router.post(
    "/workflows/{workflow_id}/executions",
    response_model=AuthorizedExecuteResponse,
    status_code=status.HTTP_200_OK,
    summary="Execute an authorized immutable workflow revision (Member 4)",
)
async def execute_authorized_revision(
    workflow_id: str,
    payload: AuthorizedExecuteRequest,
    idempotency_key_header: Optional[str] = Header(None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
    principal: VerifiedPrincipal = Depends(require_permission(PERM_EXECUTION_WRITE)),
) -> AuthorizedExecuteResponse:
    adapter = build_authorized_execution_adapter(db, inputs=payload.inputs, require_registered_graph_digest=True)
    try:
        result = await adapter.execute(
            principal=principal,
            workflow_id=workflow_id,
            workflow_revision_id=payload.workflow_revision_id,
            idempotency_key=(idempotency_key_header or payload.idempotency_key).strip(),
            inputs=payload.inputs,
        )
    except Exception as exc:
        if isinstance(
            exc,
            (
                PermissionError,
                WorkflowRevisionUnavailable,
                ReceiptUnavailable,
                IdempotencyConflict,
                InvalidExecutionInput,
                ReceiptIntegrityError,
            ),
        ):
            raise _map_adapter_error(exc) from exc
        raise
    return AuthorizedExecuteResponse(
        execution_id=result.execution_id,
        status=result.status,
        receipt=_receipt_dict(result.receipt),
    )


@router.get(
    "/member4-executions/{execution_id}/receipt",
    response_model=Dict[str, Any],
    summary="Read an authorized execution receipt (Member 4)",
)
def get_authorized_receipt(
    execution_id: str,
    db: Session = Depends(get_db),
    principal: VerifiedPrincipal = Depends(require_permission(PERM_EXECUTION_READ)),
) -> Dict[str, Any]:
    adapter = build_authorized_execution_adapter(db, inputs={})
    try:
        receipt = adapter.get_receipt(principal=principal, execution_id=execution_id)
    except Exception as exc:
        if isinstance(
            exc,
            (
                PermissionError,
                WorkflowRevisionUnavailable,
                ReceiptUnavailable,
                IdempotencyConflict,
                InvalidExecutionInput,
                ReceiptIntegrityError,
            ),
        ):
            raise _map_adapter_error(exc) from exc
        raise
    return _receipt_dict(receipt) or {}

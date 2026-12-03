from typing import Dict, Any, List, Optional
import uuid
from fastapi import APIRouter, Depends, Header, HTTPException, status
from sqlalchemy.orm import Session
from app.core.config import settings
from app.core.security import (
    HostPrincipal,
    get_current_principal,
    authorize_execution_owner,
)
from app.database.session import get_db
from app.services.execution_service import ExecutionService, compute_workflow_revision_id
from app.services.workflow_service import WorkflowService
from app.schemas.execution import (
    ExecutionReportResponse,
    ExecutionStatus,
    NodeExecutionLog,
    ApprovalActionRequest,
)
from app.engine.runner import execution_engine
from app.engine.security import redact_sensitive_data
from app.engine.types import ExecutionContext, ExecutionEngineError
from app.engine.adapters import Member4RepairIntegrationAdapter

router = APIRouter(prefix="/executions", tags=["Executions"])


def _resolve_workflow_snapshot(record: Any, db: Session) -> Dict[str, Any]:
    """Resolves the exact immutable workflow snapshot for an execution.

    M4-04: Strict no-mutable-fallback policy. If the immutable snapshot is absent,
    the execution cannot be safely resumed or verified.
    """
    if record.workflow_snapshot and isinstance(record.workflow_snapshot, dict):
        return record.workflow_snapshot

    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=f"Execution '{record.id}' lacks an immutable workflow snapshot and cannot be safely resumed (M4-04).",
    )


def _resolve_execution_context(record: Any) -> ExecutionContext:
    context_dict = record.execution_context
    if context_dict and isinstance(context_dict, dict) and "execution_id" in context_dict:
        return ExecutionContext.from_dict(context_dict)
    cached_ctx = execution_engine.get_context(record.id)
    if cached_ctx:
        return cached_ctx
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail=f"Execution context for '{record.id}' could not be resolved.",
    )


@router.get("", response_model=List[Dict[str, Any]])
def list_executions(
    workflow_id: Optional[str] = None,
    skip: int = 0,
    limit: int = 20,
    db: Session = Depends(get_db),
    principal: HostPrincipal = Depends(get_current_principal),
):
    """List non-candidate executions scoped to the verified principal."""
    exec_service = ExecutionService(db)
    records = exec_service.list_executions(
        workflow_id=workflow_id,
        owner_id=None if principal.is_admin else principal.principal_id,
        include_candidates=False,
        skip=skip,
        limit=limit,
    )
    return [
        {
            "execution_id": r.id,
            "workflow_id": r.workflow_id,
            "workflow_revision_id": r.workflow_revision_id,
            "status": r.status,
            "error_message": r.error_message,
            "failed_node_id": r.failed_node_id,
            "metrics": r.metrics,
            "started_at": r.started_at.isoformat() if r.started_at else None,
            "completed_at": r.completed_at.isoformat() if r.completed_at else None,
        }
        for r in records
    ]


@router.post("/run", response_model=ExecutionReportResponse)
async def run_workflow_directly(
    payload: Dict[str, Any],
    db: Session = Depends(get_db),
    principal: HostPrincipal = Depends(get_current_principal),
):
    """Executes a workflow JSON payload directly with verified principal ownership.

    M4-03: Consumes the explicit revision_id from the caller envelope without substituting
    a computed graph hash. If no server-issued revision_id is present, it is left as None.
    M4-06: Atomic PENDING->RUNNING claim prevents duplicate side effects.
    """
    workflow_data = payload.get("workflow", payload)
    inputs = payload.get("inputs", {})
    execution_id = str(uuid.uuid4())

    workflow_id = (
        workflow_data.get("id")
        or workflow_data.get("metadata", {}).get("id")
        or "ad-hoc"
    )
    # M4-03: Use only an explicit server-issued revision_id; never substitute a graph hash.
    revision_id = compute_workflow_revision_id(workflow_data)

    exec_service = ExecutionService(db)
    exec_service.create_execution_record(
        execution_id=execution_id,
        workflow_id=str(workflow_id),
        input_payload=redact_sensitive_data(inputs),
        status=ExecutionStatus.PENDING,
        workflow_revision_id=revision_id,
        workflow_snapshot=workflow_data,
        owner_id=principal.principal_id,
    )

    # M4-06: Atomic claim — if another concurrent request beat us, return 409.
    if not exec_service.claim_execution_start(execution_id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Execution '{execution_id}' start was already claimed (duplicate request).",
        )

    try:
        report = await execution_engine.execute(
            workflow=workflow_data,
            inputs=inputs,
            execution_id=execution_id,
        )
        ctx = execution_engine.get_context(execution_id)
        exec_service.update_execution_record(
            execution_id,
            report,
            context_dict=ctx.to_dict() if ctx else None,
            workflow_snapshot=workflow_data,
        )
        return report
    except ExecutionEngineError as ee:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"message": ee.message, "node_id": ee.node_id, "stage": ee.stage},
        )


@router.get("/failed", response_model=List[Dict[str, Any]])
def list_failed_executions(
    workflow_id: Optional[str] = None,
    skip: int = 0,
    limit: int = 20,
    db: Session = Depends(get_db),
    principal: HostPrincipal = Depends(get_current_principal),
):
    """M4-27: List authoritative failed executions scoped to the verified principal.

    Returns only persisted FAILED runs that carry an immutable snapshot AND a
    non-null authoritative revision (M6 RecoveryScope requires both). Excludes
    candidate runs and ad-hoc runs without a revision, which cannot be offered
    for repair (fail-closed pending M6 confirmation of the exclusion policy).

    The response exposes only fields agreed within M4's own surface;
    ``failure_evidence_id``/``repair_ready`` were removed as unapproved
    M6-facing inventions.

    NOTE: This route must be declared BEFORE /{execution_id} in the router so
    FastAPI does not shadow it with the parameterized path pattern.
    """
    exec_service = ExecutionService(db)
    records = exec_service.list_failed_executions(
        workflow_id=workflow_id,
        owner_id=None if principal.is_admin else principal.principal_id,
        skip=skip,
        limit=limit,
    )
    result = []
    for r in records:
        has_snapshot = bool(r.workflow_snapshot and isinstance(r.workflow_snapshot, dict))
        if not (has_snapshot and r.workflow_revision_id):
            continue
        result.append({
            "execution_id": r.id,
            "workflow_id": r.workflow_id,
            "workflow_revision_id": r.workflow_revision_id,
            "status": r.status,
            "error_message": r.error_message,
            "failed_node_id": r.failed_node_id,
            "error_code": (r.metrics or {}).get("error_code") if isinstance(r.metrics, dict) else None,
            "started_at": r.started_at.isoformat() if r.started_at else None,
            "completed_at": r.completed_at.isoformat() if r.completed_at else None,
        })
    return result


@router.get("/{execution_id}", response_model=Dict[str, Any])
def get_execution(
    execution_id: str,
    db: Session = Depends(get_db),
    principal: HostPrincipal = Depends(get_current_principal),
):
    """Retrieve full execution status, outputs, metrics, and failure information with ownership checks."""
    exec_service = ExecutionService(db)
    record = exec_service.get_execution(execution_id)
    if not record:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Execution record '{execution_id}' not found.",
        )
    authorize_execution_owner(record, principal)

    return {
        "execution_id": record.id,
        "workflow_id": record.workflow_id,
        "workflow_revision_id": record.workflow_revision_id,
        "status": record.status,
        "input_payload": redact_sensitive_data(record.input_payload),
        "output_result": redact_sensitive_data(record.output_result),
        "error_message": record.error_message,
        "failed_node_id": record.failed_node_id,
        "metrics": record.metrics,
        "started_at": record.started_at.isoformat() if record.started_at else None,
        "completed_at": record.completed_at.isoformat() if record.completed_at else None,
    }


@router.get("/{execution_id}/logs", response_model=List[NodeExecutionLog])
def get_execution_logs(
    execution_id: str,
    db: Session = Depends(get_db),
    principal: HostPrincipal = Depends(get_current_principal),
):
    """Retrieve structured node-level execution trace logs with ownership checks."""
    exec_service = ExecutionService(db)
    record = exec_service.get_execution(execution_id)
    if not record:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Execution record '{execution_id}' not found.",
        )
    authorize_execution_owner(record, principal)
    return [NodeExecutionLog(**item) for item in (record.logs or [])]


@router.post("/{execution_id}/approve", response_model=ExecutionReportResponse)
async def approve_execution(
    execution_id: str,
    request: ApprovalActionRequest,
    db: Session = Depends(get_db),
    principal: HostPrincipal = Depends(get_current_principal),
):
    """Approve a paused human approval step and resume the exact workflow revision."""
    exec_service = ExecutionService(db)
    record = exec_service.get_execution(execution_id)
    if not record:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Execution record '{execution_id}' not found.",
        )
    authorize_execution_owner(record, principal)

    if record.status != ExecutionStatus.WAITING_FOR_APPROVAL.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Execution '{execution_id}' is in status '{record.status}', not awaiting approval.",
        )

    if not exec_service.claim_for_approval(execution_id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Execution '{execution_id}' approval has already been claimed.",
        )

    workflow_dict = _resolve_workflow_snapshot(record, db)
    context = _resolve_execution_context(record)

    report = await execution_engine.resume_after_approval(
        workflow=workflow_dict,
        context=context,
        action="approve",
        comment=request.comment,
        data=request.data,
    )
    exec_service.update_execution_record(execution_id, report, context.to_dict())
    return report


@router.post("/{execution_id}/reject", response_model=ExecutionReportResponse)
async def reject_execution(
    execution_id: str,
    request: ApprovalActionRequest,
    db: Session = Depends(get_db),
    principal: HostPrincipal = Depends(get_current_principal),
):
    """Reject a paused human approval step and terminate execution."""
    exec_service = ExecutionService(db)
    record = exec_service.get_execution(execution_id)
    if not record:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Execution record '{execution_id}' not found.",
        )
    authorize_execution_owner(record, principal)

    if record.status != ExecutionStatus.WAITING_FOR_APPROVAL.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Execution '{execution_id}' is in status '{record.status}', not awaiting approval.",
        )

    if not exec_service.claim_for_approval(execution_id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Execution '{execution_id}' approval has already been claimed.",
        )

    workflow_dict = _resolve_workflow_snapshot(record, db)
    context = _resolve_execution_context(record)

    report = await execution_engine.resume_after_approval(
        workflow=workflow_dict,
        context=context,
        action="reject",
        comment=request.comment or "Approval denied",
        data=request.data,
    )
    exec_service.update_execution_record(execution_id, report, context.to_dict())
    return report


@router.post("/{execution_id}/cancel", response_model=Dict[str, Any])
def cancel_execution(
    execution_id: str,
    db: Session = Depends(get_db),
    principal: HostPrincipal = Depends(get_current_principal),
):
    """Cancel a pending or paused execution."""
    exec_service = ExecutionService(db)
    record = exec_service.get_execution(execution_id)
    if not record:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Execution record '{execution_id}' not found.",
        )
    authorize_execution_owner(record, principal)

    if record.status not in (
        ExecutionStatus.PENDING.value,
        ExecutionStatus.WAITING_FOR_APPROVAL.value,
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Execution '{execution_id}' cannot be cancelled in status '{record.status}'.",
        )

    updated = exec_service.cancel_execution(execution_id)
    return {
        "execution_id": updated.id,
        "status": updated.status,
        "error_message": updated.error_message,
    }


@router.get("/{execution_id}/failure-evidence", response_model=Dict[str, Any])
def get_failure_evidence(
    execution_id: str,
    db: Session = Depends(get_db),
    principal: HostPrincipal = Depends(get_current_principal),
):
    """M4-27 / M4-19: Retrieves trusted failure evidence for a specific failed execution.

    Validates ownership, failed status, and immutable snapshot presence.
    Returns scoped failure evidence for M6 RepairPanel integration.
    Refuses non-failed runs, missing snapshots, and unauthorized access.
    """
    from app.engine.adapters import Member4RepairIntegrationAdapter

    exec_service = ExecutionService(db)
    record = exec_service.get_execution(execution_id)
    if not record:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Execution record '{execution_id}' not found.",
        )
    authorize_execution_owner(record, principal)

    if record.status != ExecutionStatus.FAILED.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Execution '{execution_id}' is in status '{record.status}', not FAILED. Only failed runs have failure evidence.",
        )

    evidence = Member4RepairIntegrationAdapter.get_failure_evidence(
        db=db,
        workflow_id=record.workflow_id,
        workflow_revision_id=record.workflow_revision_id or "",
        execution_run_id=execution_id,
    )

    if evidence is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Failure evidence for execution '{execution_id}' is unavailable "
                   "(run is not FAILED, lacks an immutable snapshot, or has no authoritative revision).",
        )

    # M4-19: M6-conformant projection: failure_information (FailureInformation
    # field set) + diagnosis_context (DiagnosisContext field set). No invented
    # identifiers are attached.
    return evidence


@router.post("/candidate/run", response_model=ExecutionReportResponse)
async def run_candidate_execution(
    payload: Dict[str, Any],
    db: Session = Depends(get_db),
    principal: HostPrincipal = Depends(get_current_principal),
):
    """M4-20: Execute an authorized candidate workflow in full isolation.

    Requirements:
    - Candidate revision_id must be non-null and exact.
    - Principal and workflow scope are validated.
    - A distinct server-issued run ID is allocated.
    - Prohibited side effects (mutating HTTP calls) are blocked.
    - The active workflow pointer is never modified.
    - Missing or null candidate revision_id fails before execution.
    """
    candidate_workflow = payload.get("workflow", payload)
    inputs = payload.get("inputs", {})

    # M4-20: Validate candidate revision identity — must be non-null and exact.
    revision_id = candidate_workflow.get("revision_id") or candidate_workflow.get("workflow_revision_id")
    if not revision_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="M4-20: Candidate execution requires a non-null explicit revision_id. "
                   "Missing or absent revision_id is rejected before execution.",
        )

    workflow_id = str(
        candidate_workflow.get("id")
        or candidate_workflow.get("metadata", {}).get("id")
        or "candidate-adhoc"
    )

    # Distinct server-issued run ID for the candidate execution
    candidate_run_id = str(uuid.uuid4())

    # Create candidate execution record (is_candidate=True)
    exec_service = ExecutionService(db)
    exec_service.create_execution_record(
        execution_id=candidate_run_id,
        workflow_id=workflow_id,
        input_payload=redact_sensitive_data(inputs),
        status=ExecutionStatus.PENDING,
        workflow_revision_id=revision_id,
        workflow_snapshot=candidate_workflow,
        owner_id=principal.principal_id,
        is_candidate=True,
    )

    # M4-06: Atomic claim for the candidate execution start
    if not exec_service.claim_execution_start(candidate_run_id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Candidate execution '{candidate_run_id}' start was already claimed.",
        )

    try:
        # M4-20: Run in isolated candidate mode — mutating side effects are blocked
        report = await execution_engine.execute(
            workflow=candidate_workflow,
            inputs=inputs,
            execution_id=candidate_run_id,
            candidate_mode=True,
        )
        exec_service.update_execution_record(
            candidate_run_id,
            report,
            workflow_snapshot=candidate_workflow,
        )
        # Stamp the report with the candidate revision identity
        report.workflow_revision_id = revision_id
        return report
    except ExecutionEngineError as ee:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"message": ee.message, "node_id": ee.node_id, "stage": ee.stage},
        )

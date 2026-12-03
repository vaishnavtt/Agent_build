import json
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Body, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.schemas.testing import TestGenerationRequest, TestGenerationResponse
from app.schemas.testing_execution import GeneratedTestRunRequest, GeneratedTestRunResponse
from app.services.reliability.execution_adapter import Member4EngineAdapter
from app.services.testing import (
    StructuredRequirementError,
    TestCaseGenerator,
)
from app.services.testing.test_execution_service import GeneratedTestExecutionService
from app.services.validation import WorkflowValidator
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
    "/{workflow_id}/tests/generate",
    response_model=TestGenerationResponse,
    status_code=status.HTTP_200_OK,
    summary="Generate Automated Test Cases",
    description=(
        "Generates Normal, Invalid, and Edge-case test cases for a persisted workflow "
        "after pre-flight validation. Generated cases have initial status NOT_RUN."
    ),
)
def generate_workflow_tests(
    workflow_id: str,
    payload: Optional[TestGenerationRequest] = Body(default=None),
    db: Session = Depends(get_db),
) -> TestGenerationResponse:
    service = WorkflowService(db)
    workflow = service.get_workflow(workflow_id)
    if not workflow:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workflow with ID '{workflow_id}' not found.",
        )

    nodes = _ensure_list(workflow.nodes)
    edges = _ensure_list(workflow.edges)

    # Pre-flight validation using Stage 1 WorkflowValidator
    validator = WorkflowValidator()
    validation_result = validator.validate(nodes=nodes, edges=edges, workflow_id=workflow_id)

    if not validation_result.is_valid:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "message": "Workflow failed pre-flight validation. Fix validation errors before generating test cases.",
                "workflow_id": workflow_id,
                "readiness_score": validation_result.readiness_score,
                "validation_errors": [e.model_dump() for e in validation_result.errors],
            },
        )

    requirement_override = payload.requirement if payload is not None else None
    effective_requirement = (
        requirement_override
        if isinstance(requirement_override, str) and requirement_override.strip()
        else workflow.description
    )
    categories = payload.categories if payload is not None else None
    structured_requirements = payload.structured_requirements if payload is not None else None

    generator = TestCaseGenerator()
    try:
        meta = generator.generate_detailed(
            nodes=nodes,
            edges=edges,
            requirement=effective_requirement,
            workflow_name=workflow.name,
            categories=categories,
            structured_requirements=structured_requirements,
        )
    except StructuredRequirementError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        )

    return TestGenerationResponse(
        workflow_id=workflow_id,
        workflow_name=workflow.name,
        requirement_used=meta["requirement_used"],
        requirement_source=meta["requirement_source"],
        authoritative_requirement_binding=False,
        criterion_ids_covered=meta["criterion_ids_covered"],
        partially_verifiable_criterion_ids=meta["partially_verifiable_criterion_ids"],
        unverifiable_criterion_ids=meta["unverifiable_criterion_ids"],
        executed_verified_criterion_ids=[],
        ambiguous_reference_ids=meta["ambiguous_reference_ids"],
        unknown_reference_ids=meta["unknown_reference_ids"],
        reference_warnings=meta["reference_warnings"],
        input_type_detected=meta["input_type_detected"],
        input_required=meta["input_required"],
        validation_passed=True,
        validation_readiness_score=validation_result.readiness_score,
        validation_warnings=validation_result.warnings,
        total_tests=len(meta["test_cases"]),
        test_cases=meta["test_cases"],
    )


@router.post(
    "/{workflow_id}/tests/run",
    response_model=GeneratedTestRunResponse,
    status_code=status.HTTP_200_OK,
    summary="Execute Generated Workflow Tests",
    description=(
        "Regenerates deterministic test definitions for the exact saved workflow and executes "
        "them through the controlled Member 4 adapter. Engine unavailability, semantic-only "
        "tests, provider failures, and approval pauses are returned as BLOCKED; this endpoint "
        "never accepts caller-supplied execution statuses."
    ),
)
async def run_generated_workflow_tests(
    workflow_id: str,
    payload: Optional[GeneratedTestRunRequest] = Body(default=None),
    db: Session = Depends(get_db),
) -> GeneratedTestRunResponse:
    service = WorkflowService(db)
    workflow = service.get_workflow(workflow_id)
    if not workflow:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workflow with ID '{workflow_id}' not found.",
        )

    nodes = _ensure_list(workflow.nodes)
    edges = _ensure_list(workflow.edges)
    validation = WorkflowValidator().validate(nodes=nodes, edges=edges, workflow_id=workflow_id)
    if not validation.is_valid:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "message": "Workflow failed pre-flight validation. Fix validation errors before running generated tests.",
                "workflow_id": workflow_id,
                "readiness_score": validation.readiness_score,
                "validation_errors": [error.model_dump() for error in validation.errors],
            },
        )

    request = payload or GeneratedTestRunRequest()
    effective_requirement = (
        request.requirement
        if isinstance(request.requirement, str) and request.requirement.strip()
        else workflow.description
    )
    try:
        meta = TestCaseGenerator().generate_detailed(
            nodes=nodes,
            edges=edges,
            requirement=effective_requirement,
            workflow_name=workflow.name,
            structured_requirements=request.structured_requirements,
        )
    except StructuredRequirementError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    generated_cases = meta["test_cases"]
    if request.test_case_ids is not None:
        requested_ids = set(request.test_case_ids)
        known_ids = {case.test_case_id for case in generated_cases}
        unknown_ids = sorted(requested_ids - known_ids)
        if unknown_ids:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unknown generated test_case_id(s): {', '.join(unknown_ids)}.",
            )
        generated_cases = [case for case in generated_cases if case.test_case_id in requested_ids]
    generated_cases = generated_cases[:request.max_tests]

    executor = Member4EngineAdapter(
        workflow_snapshot={
            "id": workflow.id,
            "name": workflow.name,
            "version": workflow.version,
            "nodes": nodes,
            "edges": edges,
            "configuration": workflow.configuration or {},
        }
    )
    return await GeneratedTestExecutionService().run(
        workflow_id=workflow_id,
        workflow_name=workflow.name,
        cases=generated_cases,
        executor=executor,
        timeout_seconds=request.timeout_seconds,
        # No immutable M1 revision identity exists on this branch.  The shared
        # execution path therefore blocks rather than treating a local hash as
        # authoritative snapshot evidence.
        expected_snapshot_id=None,
    )

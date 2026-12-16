"""Draft-only test and scenario generation for an authorized immutable revision."""
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException
from pydantic import ConfigDict
from sqlalchemy.orm import Session
from app.core.security import PERM_WORKFLOW_READ, VerifiedPrincipal, require_permission
from app.database.session import get_db
from app.schemas.testing import TestGenerationRequest, TestCaseSchema
from app.services.testing.test_case_generator import TestCaseGenerator, StructuredRequirementError
from app.services.reliability.scenario_generator import ReliabilityScenarioGenerator
from app.services.validation import WorkflowValidator
from app.services.workflow_service import WorkflowService

router = APIRouter()

class DraftRequest(TestGenerationRequest):
    workflow_revision_id: str
    model_config = ConfigDict(extra="forbid")

@router.post("/{workflow_id}/tests/generate")
def generate_test_drafts(workflow_id: str, request: DraftRequest,
        db: Session = Depends(get_db),
        principal: VerifiedPrincipal = Depends(require_permission(PERM_WORKFLOW_READ))):
    revision = WorkflowService(db).get_authorized_revision(workflow_id, request.workflow_revision_id, principal)
    graph = revision.snapshot
    nodes, edges = graph.get("nodes", []), graph.get("edges", [])
    validation = WorkflowValidator().validate(nodes=nodes, edges=edges, workflow_id=workflow_id)
    if not validation.is_valid:
        raise HTTPException(status_code=400, detail={"message": "Workflow failed structural validation", "errors": [e.model_dump() for e in validation.errors], "validation_errors": [e.model_dump() for e in validation.errors]})
    metadata = graph.get("metadata") if isinstance(graph.get("metadata"), dict) else {}
    name = metadata.get("name") or "Workflow"
    requirement = request.requirement if request.requirement is not None else metadata.get("description")
    try:
        meta = TestCaseGenerator().generate_detailed(nodes, edges, requirement=requirement,
            workflow_name=name, categories=request.categories, structured_requirements=request.structured_requirements)
        scenarios, _, _ = ReliabilityScenarioGenerator().generate(nodes, edges, requirement=requirement,
            workflow_name=name, structured_requirements=request.structured_requirements)
    except StructuredRequirementError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"kind": "unregistered_drafts", "workflow_id": workflow_id, "workflow_revision_id": revision.id,
        "requirement_used": meta["requirement_used"], "requirement_source": meta["requirement_source"],
        "input_type_detected": meta["input_type_detected"], "input_required": meta["input_required"],
        "validation_passed": validation.is_valid, "validation_readiness_score": validation.readiness_score,
        "total_tests": len(meta["test_cases"]), "executed_verified_criterion_ids": [],
        "authoritative_requirement_binding": False, "validation": validation.model_dump(),
        "criterion_ids_covered": meta["criterion_ids_covered"],
        "partially_verifiable_criterion_ids": meta["partially_verifiable_criterion_ids"],
        "unverifiable_criterion_ids": meta["unverifiable_criterion_ids"],
        "ambiguous_reference_ids": meta["ambiguous_reference_ids"], "unknown_reference_ids": meta["unknown_reference_ids"],
        "reference_warnings": meta["reference_warnings"],
        "test_cases": [TestCaseSchema.model_validate(case.model_dump()).model_dump() for case in meta["test_cases"]],
        "scenarios_by_category": {key: [case.model_dump() for case in cases] for key, cases in scenarios.items()}}

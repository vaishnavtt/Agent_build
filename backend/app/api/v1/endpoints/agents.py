"""Agents API Endpoints - Direct management, communication, and execution of the 6 specialized AI agents:
1. Planner Agent
2. Research Agent
3. Execution Agent
4. Validation Agent
5. Error Detection Agent
6. Self-Repair Agent
"""

from typing import List, Dict, Any, Optional
from fastapi import APIRouter, HTTPException, Depends, status, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from app.database.session import get_db
from app.agents.planner_agent import PlannerAgent
from app.agents.research_agent import ResearchAgent
from app.agents.execution_agent import ExecutionAgent
from app.agents.validation_agent import ValidationAgent
from app.agents.error_detection_agent import ErrorDetectionAgent
from app.agents.self_repair_agent import SelfRepairAgent
from app.agents.requirement_analysis_agent import RequirementAnalysisAgent
from app.schemas.requirement_analysis import (
    AnalysisRequest,
    ExecutionPlanResponse,
    BaselineBindRequest,
    BaselineLookupResponse,
)
from app.services.baseline_service import (
    RequirementBaselineService,
    BaselineMutationError,
    BaselineNotFoundError,
)
from app.services.tool_catalog import get_capability_catalog

router = APIRouter()


class AgentInfo(BaseModel):
    id: str
    name: str
    role: str
    status: str = "active"
    description: str
    capabilities: List[str]


class PlanRequest(BaseModel):
    prompt: str = Field(..., min_length=3)
    requirements: Optional[List[str]] = None


class ResearchRequest(BaseModel):
    topic: str = Field(..., min_length=2)
    context: Optional[Dict[str, Any]] = None


class DiagnoseRequest(BaseModel):
    workflow: Dict[str, Any]
    execution_steps: List[Dict[str, Any]] = Field(default_factory=list)
    error_message: Optional[str] = None


class RepairRequest(BaseModel):
    workflow: Dict[str, Any]
    diagnosis: Dict[str, Any]
    attempt: int = 1


@router.get(
    "",
    response_model=List[AgentInfo],
    summary="List Specialized AI Agents",
    description="Lists the 6 active AI agents, their responsibilities, and operational statuses.",
)
def list_agents() -> List[AgentInfo]:
    return [
        AgentInfo(
            id="planner-agent",
            name="Planner Agent",
            role="Workflow Planner",
            description="Decomposes high-level instructions into multi-agent visual workflows.",
            capabilities=["Requirement deconstruction", "Topology planning", "Node mapping", "Gemini AI generation"],
        ),
        AgentInfo(
            id="research-agent",
            name="Research Agent",
            role="Information Researcher",
            description="Extracts data from documents and prepares domain context for tasks.",
            capabilities=["Document parsing", "Entity extraction", "Context enrichment", "Domain research"],
        ),
        AgentInfo(
            id="execution-agent",
            name="Execution Agent",
            role="Workflow Executor",
            description="Coordinates and executes assigned workflow steps, calling LLMs and tools.",
            capabilities=["Step orchestration", "Gemini LLM reasoning", "Tool invocation", "State tracking"],
        ),
        AgentInfo(
            id="validation-agent",
            name="Validation Agent",
            role="Workflow Validator",
            description="Checks graph topology, connection completeness, and calculates dynamic readiness score.",
            capabilities=["Topology verification", "Missing config detection", "Readiness score (0-100)", "Cycle check"],
        ),
        AgentInfo(
            id="error-detection-agent",
            name="Error Detection Agent",
            role="Error Diagnostician",
            description="Isolates failure root causes and generates the Diagnostic Triad with log evidence.",
            capabilities=["Failure isolation", "Diagnostic triad", "Log evidence extraction", "Stack trace analysis"],
        ),
        AgentInfo(
            id="self-repair-agent",
            name="Self-Repair Agent",
            role="Autonomous Repairer",
            description="Performs autonomous 5-stage workflow self-repair strictly capped at 2 attempts.",
            capabilities=["5-stage repair loop", "Targeted parameter injection", "Revalidation gate", "Retest verification"],
        ),
    ]


@router.post(
    "/plan",
    summary="Plan Workflow with Planner Agent",
    description="Generates a structured workflow graph from natural language prompt.",
)
def plan_workflow(payload: PlanRequest) -> Dict[str, Any]:
    agent = PlannerAgent()
    return agent.plan_workflow(payload.prompt, payload.requirements)


@router.post(
    "/research",
    summary="Collect Context with Research Agent",
    description="Gathers domain information or extracts entities from text/documents.",
)
def research_information(payload: ResearchRequest) -> Dict[str, Any]:
    agent = ResearchAgent()
    return agent.collect_information(payload.topic, payload.context)


@router.post(
    "/diagnose",
    summary="Diagnose Error with Error Detection Agent",
    description="Generates Diagnostic Triad and timestamped log evidence from failing steps.",
)
def diagnose_error(payload: DiagnoseRequest) -> Dict[str, Any]:
    agent = ErrorDetectionAgent()
    return agent.diagnose_failure(payload.workflow, payload.execution_steps, payload.error_message)


@router.post(
    "/repair",
    summary="Execute Self-Repair with Self-Repair Agent",
    description="Executes autonomous 5-stage repair and verification loop (max 2 attempts).",
)
def repair_workflow(payload: RepairRequest) -> Dict[str, Any]:
    agent = SelfRepairAgent()
    return agent.repair_workflow(payload.workflow, payload.diagnosis, payload.attempt)


@router.get(
    "/catalog",
    summary="Get Shared Capability & Registered M4 Tool Catalog",
    description="Returns versioned 7 canonical workflow components, handle ports, and Member 4 registered tools.",
)
def get_capabilities_catalog() -> Dict[str, Any]:
    return get_capability_catalog()


@router.post(
    "/analyze",
    response_model=ExecutionPlanResponse,
    summary="Analyze Requirements & Architect Agent Plan",
    description="Analyzes natural language instructions using LangGraph AI planning, extracts requirements, decomposes tasks, identifies components, validates strict contracts, persists immutable baseline when ready, and produces a structured execution plan for Member 3.",
)
def analyze_requirements(
    payload: AnalysisRequest,
    db: Session = Depends(get_db),
) -> ExecutionPlanResponse:
    if not payload.description or len(payload.description.strip()) < 3:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Description must contain at least 3 characters.",
        )
    try:
        agent = RequirementAnalysisAgent()
        plan = agent.analyze(
            description=payload.description,
            clarification_answers=payload.clarification_answers,
            context=payload.context,
        )

        # Persist immutable original baseline in SQLite whenever a plan is ready & valid (BRIEF-2-05)
        if plan.status == "ready" and plan.is_valid:
            try:
                baseline_svc = RequirementBaselineService(db)
                parent_id = (payload.context or {}).get("parent_baseline_id")
                baseline_svc.save_immutable_baseline(
                    original_text=plan.original_text or payload.description,
                    project_objective=plan.project_objective,
                    clarification_answers=plan.clarification_answers or {},
                    requirements=plan.requirements.model_dump(),
                    acceptance_criteria=[ac.model_dump() for ac in plan.acceptance_criteria],
                    edge_cases=[ec.model_dump() for ec in plan.edge_cases],
                    test_scenarios=[ts.model_dump() for ts in plan.test_scenarios],
                    plan_snapshot=plan.model_dump(),
                    parent_baseline_id=parent_id,
                )
            except BaselineMutationError as bme:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(bme))

        return plan
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Requirement analysis failed: {str(e)}",
        )


@router.post(
    "/baselines/bind",
    status_code=status.HTTP_201_CREATED,
    summary="Bind Immutable Requirement Baseline to Workflow Revision (M1/M3)",
)
def bind_baseline_to_workflow_revision(
    payload: BaselineBindRequest,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    svc = RequirementBaselineService(db)
    try:
        binding = svc.bind_workflow_revision(
            baseline_id=payload.baseline_id,
            workflow_id=payload.workflow_id,
            revision_id=payload.revision_id,
            expected_digest=payload.baseline_digest,
        )
        return {
            "status": "bound",
            "workflow_id": binding.workflow_id,
            "revision_id": binding.revision_id,
            "baseline_id": binding.baseline_id,
            "baseline_digest": binding.baseline_digest,
        }
    except BaselineNotFoundError as bnf:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(bnf))
    except BaselineMutationError as bme:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(bme))


@router.get(
    "/baselines/{workflow_id}/{revision_id}",
    response_model=BaselineLookupResponse,
    summary="Read Original Immutable Requirements & Criteria (M5/M6)",
)
def read_bound_baseline(
    workflow_id: str,
    revision_id: str,
    expected_digest: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
) -> BaselineLookupResponse:
    svc = RequirementBaselineService(db)
    try:
        return svc.lookup_bound_baseline(
            workflow_id=workflow_id,
            revision_id=revision_id,
            expected_digest=expected_digest,
        )
    except BaselineNotFoundError as bnf:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(bnf))
    except BaselineMutationError as bme:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(bme))


@router.get(
    "/baselines/{workflow_id}/{revision_id}/testing",
    summary="Export StructuredRequirementsInput for Member 5 Testing Engine",
)
def read_baseline_for_testing(
    workflow_id: str,
    revision_id: str,
    expected_digest: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    svc = RequirementBaselineService(db)
    try:
        return svc.get_structured_requirements_for_testing(
            workflow_id=workflow_id,
            revision_id=revision_id,
            expected_digest=expected_digest,
        )
    except BaselineNotFoundError as bnf:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(bnf))
    except BaselineMutationError as bme:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(bme))

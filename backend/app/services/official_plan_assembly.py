"""Compose the real planner and graph validator behind a host-owned trust boundary."""

from copy import deepcopy
from typing import Any

from app.schemas.canonical_workflow import WorkflowCreate
from app.schemas.requirement_analysis import ExecutionPlanResponse
from app.services.requirement_analysis_service import RequirementAnalysisService
from app.services.validation import WorkflowValidator
from app.services.workflow.generator import WorkflowGenerator
from app.services.workflow.member2_ingress import official_schema_errors, prepare_official_plan


class PlanRejected(ValueError):
    """The envelope cannot produce an executable graph."""


def analyze_offline(description: str, answers: dict[str, str] | None = None) -> ExecutionPlanResponse:
    return RequirementAnalysisService().analyze_requirements(description, answers, offline=True)


def preflight(plan: dict[str, Any]) -> tuple[dict, list[dict]]:
    if official_schema_errors(plan):
        raise PlanRejected("The submitted execution plan does not match contract 1.1.0.")
    try:
        return prepare_official_plan(plan)
    except ValueError:
        raise PlanRejected("The plan is not ready or its executable fields disagree.") from None


def generate_verified_plan(
    plan: dict[str, Any], *, authorized_plan: ExecutionPlanResponse
) -> WorkflowCreate:
    """Use the immutable plan returned by the host. This function never stores revisions."""
    if plan != authorized_plan.model_dump(mode="json"):
        raise PermissionError("The submitted plan differs from the authorized plan.")
    prepared, connections = preflight(plan)
    graph = WorkflowGenerator().generate(prepared, explicit_connections=connections)
    payload = graph.model_dump(mode="json")
    baseline = graph.requirements_baseline
    if baseline is None or baseline.model_dump() != prepared["requirements_baseline"]:
        raise PlanRejected("The generator did not preserve the requirements baseline.")
    report = WorkflowValidator().validate(deepcopy(payload["nodes"]), deepcopy(payload["edges"]), "unsaved-plan")
    if not report.is_valid:
        raise PlanRejected("The generated graph did not pass structural validation.")
    return graph

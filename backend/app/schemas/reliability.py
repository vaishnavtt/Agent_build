from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, model_validator

from app.schemas.testing import StructuredRequirementsInput, TypedOutputAssertion

ReliabilityCategory = Literal["normal", "robustness", "edge"]
ExpectedHandling = Literal["SUCCESS", "SAFE_REJECTION", "GRACEFUL_HANDLING"]
ScenarioStatus = Literal["NOT_RUN", "PASSED", "FAILED", "BLOCKED"]
CriticalDefectType = Literal["UNHANDLED_CRASH", "TIMEOUT_VIOLATION", "CORRUPTED_OUTPUT"]
FailureType = Literal[
    "UNCAUGHT_EXCEPTION",
    "TIMEOUT",
    "CORRUPTED_OUTPUT",
    "ROBUSTNESS_BREACH",
    "EXECUTION_FAILURE",
]


class AssertionEvaluationResult(BaseModel):
    """Per-assertion evaluation outcome against genuine execution evidence."""

    assertion_type: str
    target_field: Optional[str] = None
    passed: bool
    expected: Optional[Any] = None
    actual: Optional[Any] = None
    reason: Optional[str] = None


class ReliabilityScenario(BaseModel):
    """A single deterministic reliability test scenario."""

    scenario_id: str
    name: str
    description: str
    category: ReliabilityCategory
    stress_vector: str
    sample_input: Dict[str, Any]
    expected_handling: ExpectedHandling
    status: Literal["NOT_RUN"] = "NOT_RUN"
    criterion_id: Optional[str] = None
    requirement_id: Optional[str] = None
    source_scenario_id: Optional[str] = None
    typed_assertions: List[TypedOutputAssertion] = Field(default_factory=list)
    deterministic_verifiable: bool = True
    verification_limitation: Optional[str] = None
    requirement_source: Literal["caller_provided_structured", "heuristic_fallback"] = "heuristic_fallback"
    authoritative_requirement_binding: bool = False


class ReliabilityScenarioGenerationResponse(BaseModel):
    """Response returned by POST /api/v1/workflows/{workflow_id}/reliability/scenarios."""

    workflow_id: str
    workflow_revision_id: str = Field(min_length=1, max_length=128)
    workflow_name: str
    input_type_detected: str
    input_required: bool
    validation_passed: bool
    validation_readiness_score: int = Field(..., ge=0, le=100)
    total_scenarios: int = Field(..., ge=0)
    scenarios_by_category: Dict[ReliabilityCategory, List[ReliabilityScenario]]
    note: str = Field(
        default=(
            "Reliability scenarios generated with status NOT_RUN. "
            "Execution requires Member 4's workflow execution engine."
        )
    )



class RegisteredReliabilityScenario(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    scenario_id: str = Field(min_length=1)
    case_id: str = Field(min_length=1)
    definition_revision_id: str = Field(min_length=1, max_length=128, pattern=r"^\S(?:.*\S)?$")
    definition_digest: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")
    input_digest: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")
    sample_input: Dict[str, Any]
    typed_assertions: List[TypedOutputAssertion]
    status: Literal["NOT_RUN"]


class RegisteredReliabilityScenarioResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Literal["registered_scenarios"]
    workflow_id: str = Field(min_length=1)
    workflow_revision_id: str = Field(min_length=1)
    baseline_id: str = Field(min_length=1)
    baseline_digest: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")
    validation_evidence: None
    total_scenarios: int = Field(ge=0)
    scenarios_by_category: Dict[ReliabilityCategory, List[RegisteredReliabilityScenario]]

    @model_validator(mode="after")
    def validate_registered_set(self):
        if set(self.scenarios_by_category) != {"normal", "robustness", "edge"}:
            raise ValueError("All scenario groups must be present.")
        cases = [case for group in self.scenarios_by_category.values() for case in group]
        ids = [case.scenario_id for case in cases]
        if (len(cases) != self.total_scenarios or len(set(ids)) != len(ids)
                or any(case.case_id != case.scenario_id for case in cases)):
            raise ValueError("Registered scenario identities and count must match.")
        return self


class ScenarioResult(BaseModel):
    """Recorded outcome of a single reliability scenario."""

    scenario_id: str
    category: ReliabilityCategory
    stress_vector: str
    expected_handling: ExpectedHandling
    actual_handling: Optional[str] = None
    status: ScenarioStatus = "NOT_RUN"
    passed: Optional[bool] = None
    critical_defect: Optional[CriticalDefectType] = None
    actual_output: Optional[Dict[str, Any]] = None
    error_message: Optional[str] = None
    error_code: Optional[str] = None
    stack_trace: Optional[str] = None
    failing_node_id: Optional[str] = None
    failing_node_type: Optional[str] = None
    duration_ms: Optional[float] = None
    execution_id: Optional[str] = None
    workflow_snapshot_id: Optional[str] = None
    criterion_id: Optional[str] = None
    requirement_id: Optional[str] = None
    sample_input: Optional[Dict[str, Any]] = None
    typed_assertions: List[TypedOutputAssertion] = Field(default_factory=list)
    assertion_results: List[AssertionEvaluationResult] = Field(default_factory=list)
    evidence_source: Literal["member4_engine", "injected_fixture", "none"] = "none"
    blocked_reason: Optional[str] = None
    # Internal-only marker set after Stage 2 evidence validation succeeds.  It
    # is deliberately a Pydantic private attribute so it is never accepted
    # from API callers or exposed as an unapproved response contract.
    _controlled_execution_evidence: bool = PrivateAttr(default=False)


class ReliabilityRevisionRequest(BaseModel):
    """Mandatory immutable scope for connected Reliability Lab operations.

    The server resolves this identifier through the authorized workflow service;
    it is never derived from a client graph fingerprint or substituted with the
    currently active revision.
    """

    workflow_revision_id: str = Field(..., min_length=1, max_length=128, pattern=r"^\S(?:.*\S)?$")

    model_config = ConfigDict(extra="forbid")


class ReliabilityRunRequest(ReliabilityRevisionRequest):
    """Request body for executing reliability scenarios against a workflow.

    Rejects extra fields so caller-supplied fabricated PASSED/FAILED results cannot be injected.
    """

    requirement: Optional[str] = None
    structured_requirements: Optional[StructuredRequirementsInput] = None
    categories: Optional[List[ReliabilityCategory]] = None
    max_scenarios: int = Field(default=20, ge=1, le=50)
    timeout_seconds: float = Field(default=10.0, gt=0.1, le=60.0)

    model_config = ConfigDict(extra="forbid", json_schema_extra={"example": {"workflow_revision_id": "server-issued-revision"}})


class CategoryScoreDetail(BaseModel):
    """Score and execution counts for a single reliability category."""

    completed: int = Field(..., ge=0)
    passed: int = Field(..., ge=0)
    failed: int = Field(..., ge=0)
    blocked: int = Field(default=0, ge=0)
    not_run: int = Field(default=0, ge=0)
    total: int = Field(..., ge=0)
    execution_coverage: float = Field(..., ge=0.0, le=1.0)
    max_points: float = Field(..., ge=0)
    earned_points: Optional[float] = None


class ReliabilityScoreBreakdown(BaseModel):
    """Transparent breakdown of the deterministic reliability score."""

    normal: CategoryScoreDetail
    robustness: CategoryScoreDetail
    edge: CategoryScoreDetail
    unhandled_crashes: int = Field(default=0, ge=0)
    timeout_violations: int = Field(default=0, ge=0)
    corrupted_outputs: int = Field(default=0, ge=0)
    total_deductions: float = Field(default=0.0, ge=0.0)
    final_score: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    execution_coverage: float = Field(..., ge=0.0, le=1.0)
    is_complete: bool
    formula_description: str


class FailureDiagnosticPayload(BaseModel):
    """Standardized failure diagnostic contract for Member 6's self-repair module."""

    workflow_id: str
    scenario_id: str
    category: ReliabilityCategory
    stress_vector: str
    failure_type: FailureType
    failing_node_id: Optional[str] = None
    failing_node_type: Optional[str] = None
    input_payload: Dict[str, Any]
    expected_handling: ExpectedHandling
    actual_handling: Optional[str] = None
    actual_output: Optional[Dict[str, Any]] = None
    error_message: Optional[str] = None
    stack_trace: Optional[str] = None
    timestamp: datetime


class ReliabilityReport(BaseModel):
    """Complete reliability evaluation report generated from scenario results."""

    workflow_id: str
    workflow_name: str
    workflow_snapshot_id: Optional[str] = None
    execution_mode: Literal["member4_engine", "injected_fixture", "unavailable"] = "unavailable"
    generated_at: datetime
    total_scenarios: int = Field(..., ge=0)
    executed_scenarios: int = Field(..., ge=0)
    not_run_scenarios: int = Field(..., ge=0)
    blocked_scenarios: int = Field(default=0, ge=0)
    passed_scenarios: int = Field(..., ge=0)
    failed_scenarios: int = Field(..., ge=0)
    reliability_score: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    score_withheld_reason: Optional[str] = None
    score_breakdown: ReliabilityScoreBreakdown
    scenario_results: List[ScenarioResult] = Field(default_factory=list)
    failure_diagnostics: List[FailureDiagnosticPayload] = Field(default_factory=list)
    summary: str

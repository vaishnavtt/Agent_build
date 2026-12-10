"""Pydantic schemas for Member 2: AI Requirement Analysis & Agent Architect Module.

Provides stable data models and contract definitions coordinated across Members 1, 2, 3, 4, 5, and 6:
- Natural-language requirement analysis request & response
- Typed requirement records & deterministic constraints
- Ordered task/step decomposition with explicit connections and M3-compatible config
- Strictly enforced canonical workflow components & M4-aligned registered tools
- Traceable, typed acceptance criteria & immutable baseline identity/digest
- Structured edge cases & test scenarios for Member 5
- Original requirement readback contract for Member 6
"""

from typing import List, Dict, Any, Optional, Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.services.tool_catalog import get_registered_tools, CANONICAL_PORTS


# Supported Canonical Components in AgentForge AI
SupportedComponent = Literal[
    "Input",
    "LLM",
    "Document Reader",
    "Tool",
    "Condition",
    "Human Approval",
    "Output",
]

SUPPORTED_COMPONENTS_LIST: List[SupportedComponent] = [
    "Input",
    "LLM",
    "Document Reader",
    "Tool",
    "Condition",
    "Human Approval",
    "Output",
]

# Registered Tools synchronized with Member 4's PredefinedToolRegistry
REGISTERED_TOOLS: List[str] = get_registered_tools()


class TypedConstraint(BaseModel):
    """Typed constraint extracted deterministically from original prompt and clarifications."""

    constraint_id: str = Field(..., description="Unique constraint identifier e.g. CON-01")
    constraint_type: Literal[
        "output_format",
        "output_fields",
        "numeric_threshold",
        "approval",
        "restriction",
        "tool_requirement",
        "general",
    ] = Field(..., description="Semantic category of the constraint")
    description: str = Field(..., description="Human-readable constraint text")
    target_field: Optional[str] = Field(default=None, description="Target field name e.g. age, value, score")
    operator: Optional[str] = Field(default=None, description="Normalized operator e.g. greater_than, greater_than_or_equal")
    value: Optional[Any] = Field(default=None, description="Expected scalar threshold or format value")
    values: List[str] = Field(default_factory=list, description="Ordered expected field IDs or values")
    required: bool = Field(default=True, description="Whether constraint is mandatory")


class StructuredRequirementRecord(BaseModel):
    """Stable, uniquely identified requirement record linked by AcceptanceCriterion."""

    requirement_id: str = Field(..., description="Stable requirement ID e.g. REQ-01")
    category: Literal["input", "processing", "output", "threshold", "approval", "constraint", "tool"]
    description: str = Field(..., description="Exact preserved requirement specification")
    fields: List[str] = Field(default_factory=list, description="Exact ordered field IDs if applicable")
    target_field: Optional[str] = Field(default=None, description="Target field if threshold/filter requirement")
    operator: Optional[str] = Field(default=None, description="Operator if threshold/filter requirement")
    threshold_value: Optional[Any] = Field(default=None, description="Numeric or scalar threshold value")
    required: bool = Field(default=True)


class WorkflowConnectionSpec(BaseModel):
    """Explicit named edge/connection between workflow tasks/steps."""

    id: str = Field(..., description="Unique edge ID")
    source: str = Field(..., description="Source task/step ID")
    target: str = Field(..., description="Target task/step ID")
    source_handle: Optional[str] = Field(default=None, description="Canonical output port on source component")
    target_handle: Optional[str] = Field(default=None, description="Canonical input port on target component")
    condition: Optional[str] = Field(default=None, description="Branch condition key if conditional edge")


class ValidationIssueSpec(BaseModel):
    """Structured validation issue with corrective guidance."""

    code: str = Field(..., description="Machine-readable validation issue code")
    severity: Literal["error", "warning"] = Field(default="error")
    task_id: Optional[str] = Field(default=None, description="Offending task/step ID if scoped")
    message: str = Field(..., description="Safe, understandable error message")
    corrective_action: str = Field(..., description="Actionable fix recommendation")


class TaskDecompositionItem(BaseModel):
    """An ordered, executable task/step unified for Member 2 and Member 3 Generator."""

    # Identifiers (M2 + M3 compatible)
    task_id: str = Field(..., description="Unique task identifier, e.g. T1, T2")
    id: Optional[str] = Field(default=None, description="Alias for task_id for Member 3 ExecutionPlanStep")
    step_id: Optional[str] = Field(default=None, description="Alias for task_id for Member 3 ExecutionPlanStep")

    # Naming & Description (M2 + M3 compatible)
    task_name: Optional[str] = Field(default="", description="Concise human-readable task name")
    title: Optional[str] = Field(default=None, description="Alias for task_name for Member 3 ExecutionPlanStep")
    description: str = Field(default="", description="Detailed explanation of what the task performs")
    task_description: str = Field(default="", description="Alias for description for backward/forward compatibility")

    # Component Classification
    component: str = Field(..., description="Required canonical workflow component")
    component_type: Optional[str] = Field(
        default=None,
        description="Alias for component matching Member 2 & Member 3 contracts"
    )
    required_component: Optional[str] = Field(
        default=None,
        description="Alias for component for contract compatibility"
    )

    # Port & Data I/O (M2 strings + M3 handle lists)
    input: str = Field(default="", description="Inputs consumed by this task")
    expected_output: str = Field(default="", description="Output produced by this task")
    inputs: List[str] = Field(default_factory=list, description="Canonical input ports for Member 3")
    outputs: List[str] = Field(default_factory=list, description="Canonical output ports for Member 3")

    # Execution Graph Links
    dependencies: List[str] = Field(
        default_factory=list,
        description="List of prerequisite task IDs that must complete before this task executes"
    )
    next_steps: List[str] = Field(
        default_factory=list,
        description="Forward target task/step IDs for Member 3 Generator"
    )
    branch_conditions: Optional[Dict[str, str]] = Field(
        default=None,
        description="For Condition/Human Approval tasks: maps branch key ('true'/'false' or 'approved'/'rejected') to target task_id"
    )
    execution_order: int = Field(default=1, ge=1, description="1-based topological execution sequence order")

    # Typed Config (M2 hints synced with M3 config)
    component_config_hints: Optional[Dict[str, Any]] = Field(
        default_factory=dict,
        description="Configuration parameters and hints for Member 3's node configuration"
    )
    config: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Canonical Member 3 node configuration synced from component_config_hints"
    )

    # Requirement Traceability
    requirement_ids: List[str] = Field(
        default_factory=list,
        description="Linked StructuredRequirementRecord IDs satisfied by this task"
    )

    @model_validator(mode="after")
    def sync_aliases(self):
        # Sync identifiers
        if not self.id:
            self.id = self.task_id
        if not self.step_id:
            self.step_id = self.task_id

        # Fallback task_name & title sync
        if not self.task_name and self.title:
            self.task_name = self.title
        elif not self.task_name:
            self.task_name = f"Task {self.task_id}"
        if not self.title:
            self.title = self.task_name

        # Sync description and task_description
        if not self.description and self.task_description:
            self.description = self.task_description
        elif not self.task_description and self.description:
            self.task_description = self.description

        # Sync component, component_type, and required_component
        chosen_comp = self.component or self.component_type or self.required_component
        self.component = chosen_comp
        self.component_type = chosen_comp
        self.required_component = chosen_comp

        # Sync canonical ports for Member 3 if empty
        if chosen_comp in CANONICAL_PORTS:
            if not self.inputs:
                self.inputs = list(CANONICAL_PORTS[chosen_comp]["inputs"])
            if not self.outputs:
                self.outputs = list(CANONICAL_PORTS[chosen_comp]["outputs"])

        # Bi-directionally sync config and component_config_hints
        if self.config and not self.component_config_hints:
            self.component_config_hints = dict(self.config)
        elif self.component_config_hints is not None and not self.config:
            self.config = dict(self.component_config_hints)
        elif self.config is None and self.component_config_hints is None:
            self.component_config_hints = {}
            self.config = {}

        return self


class RequirementsBreakdown(BaseModel):
    """Extracted requirements categorized by purpose with immutable typed records."""

    functional: List[str] = Field(default_factory=list, description="Functional capabilities and business logic")
    non_functional: List[str] = Field(default_factory=list, description="Non-functional requirements like latency, safety, scalability")
    inputs: List[str] = Field(default_factory=list, description="Data and trigger inputs required")
    processing: List[str] = Field(default_factory=list, description="Processing and reasoning steps needed")
    outputs: List[str] = Field(default_factory=list, description="Expected artifacts, reports, or results")
    expected_outputs: List[str] = Field(default_factory=list, description="Alias for outputs for schema flexibility")
    tools: List[str] = Field(default_factory=list, description="External tools, APIs, or data integrations")
    constraints: List[str] = Field(default_factory=list, description="Constraints, timeouts, or policy rules")
    requirement_records: List[StructuredRequirementRecord] = Field(
        default_factory=list,
        description="Typed requirement records with stable IDs (REQ-01, ...)"
    )
    typed_constraints: List[TypedConstraint] = Field(
        default_factory=list,
        description="Structured machine-verifiable constraints extracted from user prompt"
    )

    @model_validator(mode="after")
    def sync_outputs(self):
        if not self.outputs and self.expected_outputs:
            self.outputs = list(self.expected_outputs)
        elif not self.expected_outputs and self.outputs:
            self.expected_outputs = list(self.outputs)
        return self


class AcceptanceCriterion(BaseModel):
    """Measurable, testable acceptance criterion with typed expectations for Member 5 & Member 6."""

    id: str = Field(..., description="Unique criterion identifier e.g. AC1, AC2")
    criterion_id: Optional[str] = Field(default=None, description="Alias for id for baseline contract")
    requirement_id: Optional[str] = Field(default=None, description="Linked unique requirement ID e.g. REQ-01")
    criteria: str = Field(..., description="Specific, verifiable rule or condition to satisfy")
    assertion: Optional[str] = Field(default=None, description="Alias for criteria / formal assertion text")
    description: Optional[str] = Field(default="", description="Detailed explanation of the criterion")
    pass_condition: Optional[str] = Field(default=None, description="Explicit testable pass condition")
    expected: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Structured expected verification payload {type, operator, value, required_fields, branch, approval_state}"
    )

    # Member 5 StructuredAcceptanceCriterionInput deterministic expectation fields
    sample_input: Optional[Dict[str, Any]] = Field(default=None)
    expected_type: Optional[str] = Field(default=None)
    required_fields: Optional[List[str]] = Field(default=None)
    expected_value: Optional[Any] = Field(default=None)
    operator: Optional[str] = Field(default=None)
    min_value: Optional[float] = Field(default=None)
    max_value: Optional[float] = Field(default=None)
    min_length: Optional[int] = Field(default=None)
    max_length: Optional[int] = Field(default=None)
    expected_branch: Optional[str] = Field(default=None)
    expected_approval_state: Optional[Literal["APPROVED", "REJECTED", "WAITING_FOR_APPROVAL"]] = Field(default=None)
    example_type: Literal["positive", "negative", "boundary"] = Field(default="positive")

    @model_validator(mode="after")
    def sync_criterion_fields(self):
        if not self.criterion_id:
            self.criterion_id = self.id
        if not self.assertion:
            self.assertion = self.criteria
        if self.expected is None:
            exp: Dict[str, Any] = {}
            if self.expected_type is not None:
                exp["type"] = self.expected_type
            if self.required_fields:
                exp["required_fields"] = list(self.required_fields)
            if self.operator is not None:
                exp["operator"] = self.operator
            if self.expected_value is not None:
                exp["value"] = self.expected_value
            if self.min_value is not None:
                exp["min_value"] = self.min_value
            if self.max_value is not None:
                exp["max_value"] = self.max_value
            if self.expected_branch is not None:
                exp["branch"] = self.expected_branch
            if self.expected_approval_state is not None:
                exp["approval_state"] = self.expected_approval_state
            self.expected = exp or {"condition": self.pass_condition or self.criteria}
        return self


class EdgeCaseScenario(BaseModel):
    """Edge-case or invalid-input failure scenario to ensure workflow resilience."""

    scenario_id: str = Field(..., description="Unique scenario ID e.g. EC1, EC2")
    description: str = Field(..., description="Description of the edge case or failure mode")
    input_condition: str = Field(..., description="Specific abnormal, boundary, or invalid input triggering the scenario")
    expected_behavior: str = Field(..., description="Expected system handling (e.g. graceful error, fallback, human alert)")
    expected_result: Optional[str] = Field(default="", description="Expected outcome or error response")
    sample_input: Optional[Dict[str, Any]] = Field(default=None, description="Typed sample input for Member 5")
    expected_outcome: Optional[Literal["SUCCESS", "SAFE_REJECTION", "WAITING_FOR_APPROVAL", "UNVERIFIABLE_SEMANTIC"]] = Field(
        default=None
    )
    severity: Literal["Low", "Medium", "High", "Critical"] = Field(
        default="Medium",
        description="Severity level of the edge case impact"
    )


class TestScenario(BaseModel):
    """Automated test scenario for Member 5 testing module and validation."""

    test_id: str = Field(..., description="Unique test scenario ID e.g. TS1, TS2")
    requirement_id: Optional[str] = Field(default=None, description="Linked criterion ID (AC1, ...) or unique requirement ID")
    test_description: str = Field(..., description="Description of test purpose")
    test_input: Any = Field(default="", description="Sample test input payload or parameters")
    expected_output: Any = Field(default="", description="Expected output or response payload")
    expected_status: str = Field(default="SUCCESS", description="Expected execution status e.g. SUCCESS, FAILURE, ERROR, WAITING_FOR_APPROVAL")
    expected_outcome: Optional[Literal["SUCCESS", "SAFE_REJECTION", "WAITING_FOR_APPROVAL", "UNVERIFIABLE_SEMANTIC"]] = Field(
        default=None
    )
    pass_fail_condition: str = Field(..., description="Measurable evaluation check to determine pass/fail")
    scenario_type: Literal["positive", "negative", "edge_case"] = Field(
        default="positive",
        description="Scenario type for test stratification"
    )
    assert_exact_output: Optional[bool] = Field(
        default=None,
        description="When True, Member 5 treats expected_output as mandatory exact-value assertion"
    )


class ClarificationQuestion(BaseModel):
    """Clarification question generated when requirements are ambiguous or contradictory."""

    id: str = Field(..., description="Identifier for question, e.g. Q1, Q2")
    question: str = Field(..., description="The clarification question for the user")
    reason: str = Field(..., description="Explanation of why clarification is needed to build a reliable plan")
    category: Optional[str] = Field(default="clarification", description="Question category e.g. input_source, output_format, contradiction, unsupported_capability")


class AnalysisRequest(BaseModel):
    """User input for AI requirement analysis."""

    description: str = Field(
        ...,
        min_length=3,
        description="User's natural-language agent description"
    )
    clarification_answers: Optional[Dict[str, str]] = Field(
        default_factory=dict,
        description="Key-value mapping of clarification question IDs to user answers"
    )
    context: Optional[Dict[str, Any]] = Field(
        default_factory=dict,
        description="Optional additional context, capability catalog overrides, or user preferences"
    )


class ExecutionPlanResponse(BaseModel):
    """Structured execution plan output ready for direct handoff to Member 3, Member 5, and Member 6."""

    # Envelope & Immutable Baseline Identity (BRIEF-2-04 & BRIEF-2-05)
    schema_version: str = Field(default="1.1.0", description="Envelope schema version")
    contract_version: str = Field(default="1.1.0", description="Contract schema version for Member 3 and Member 5")
    plan_id: Optional[str] = Field(default=None, description="Unique identifier for this execution plan")
    baseline_id: Optional[str] = Field(default=None, description="Immutable baseline identity")
    baseline_digest: Optional[str] = Field(default=None, description="Canonical SHA-256 digest of requirements & criteria")
    name: Optional[str] = Field(default=None, description="Concise workflow name for Member 3 Generator")
    description: Optional[str] = Field(default=None, description="Workflow description for Member 3 Generator")
    goal: Optional[str] = Field(default=None, description="Alias for project_objective")
    version: str = Field(default="1.0.0", description="Initial workflow version")

    # Original Immutable Request Tracking (BRIEF-2-03)
    project_objective: str = Field(..., description="Understood high-level objective of the agent")
    original_text: Optional[str] = Field(default=None, description="Immutable original natural-language description")
    source_text_digest: Optional[str] = Field(default=None, description="SHA-256 digest of original_text")
    clarification_fingerprint: Optional[str] = Field(default=None, description="Canonical digest of applied clarification answers")
    clarification_answers: Dict[str, str] = Field(default_factory=dict, description="Applied clarification answers")

    # Status & Validation Gates (BRIEF-2-01)
    status: Literal["ready", "needs_clarification", "invalid", "error"] = Field(
        default="ready",
        description="Status of planning: ready for workflow generation, needs clarification, or invalid"
    )
    plan_state: Optional[Literal["ready", "needs_clarification", "invalid", "error"]] = Field(
        default=None,
        description="Normalized plan_state synced with status"
    )
    is_valid: bool = Field(
        default=True,
        description="Whether the workflow plan passed strict structural and contract validations"
    )
    validation_errors: List[str] = Field(
        default_factory=list,
        description="List of critical validation errors preventing plan readiness"
    )
    corrective_actions: List[str] = Field(
        default_factory=list,
        description="List of actionable corrective recommendations to resolve validation errors"
    )
    issues: List[ValidationIssueSpec] = Field(
        default_factory=list,
        description="Structured validation issues synced with validation_errors"
    )
    contradictions: List[str] = Field(
        default_factory=list,
        description="Detected logical contradictions in user instructions or answers"
    )
    unsupported_capabilities: List[str] = Field(
        default_factory=list,
        description="Explicitly detected unsupported tools or actions requested by the user"
    )
    required_approvals: List[str] = Field(
        default_factory=list,
        description="Mandatory human approval task IDs governing protected actions and outputs"
    )

    # Requirements & Task/Step Graph (BRIEF-2-01 & BRIEF-2-04)
    requirements: RequirementsBreakdown = Field(
        default_factory=RequirementsBreakdown,
        description="Structured extracted requirements"
    )
    tasks: List[TaskDecompositionItem] = Field(
        default_factory=list,
        description="Ordered executable task decomposition"
    )
    steps: Optional[List[TaskDecompositionItem]] = Field(
        default=None,
        description="Member 3 compatible step list synced with tasks"
    )
    execution_plan: Optional[List[TaskDecompositionItem]] = Field(
        default=None,
        description="Alias for tasks for Member 3 / Member 5 execution plan format"
    )
    connections: List[WorkflowConnectionSpec] = Field(
        default_factory=list,
        description="Explicit directed connections with source/target handles"
    )
    required_components: List[str] = Field(
        default_factory=list,
        description="Deduplicated list of required canonical components"
    )
    components: Optional[List[str]] = Field(
        default=None,
        description="Alias for required_components"
    )

    # Clarification, Criteria, Edge Cases & Test Scenarios (BRIEF-2-05)
    clarification_questions: List[ClarificationQuestion] = Field(
        default_factory=list,
        description="Questions to ask user if requirements are incomplete or contradictory"
    )
    acceptance_criteria: List[AcceptanceCriterion] = Field(
        default_factory=list,
        description="Testable, typed acceptance criteria for Member 5 & Member 6"
    )
    edge_cases: List[EdgeCaseScenario] = Field(
        default_factory=list,
        description="Identified edge cases and invalid-input handling scenarios"
    )
    test_scenarios: List[TestScenario] = Field(
        default_factory=list,
        description="Generated test scenarios for Member 5 automated testing module"
    )
    assumptions: List[str] = Field(
        default_factory=list,
        description="Technical and operational assumptions made during architecture synthesis"
    )
    confidence_score: float = Field(
        default=1.0,
        ge=0.0,
        le=1.0,
        description="Confidence score in the requirement analysis and plan completeness"
    )
    architecture_summary: Optional[str] = Field(
        default=None,
        description="Short technical architecture summary of the designed agent workflow"
    )

    # Provider Provenance (BRIEF-2-02)
    ai_provider: Literal["google-gemini", "deterministic_engine", "mock"] = Field(
        default="deterministic_engine",
        description="Transparent indicator of whether Gemini API or deterministic fallback generated the analysis"
    )
    provider: Optional[str] = Field(default=None, description="Synced alias for ai_provider")
    model_used: Optional[str] = Field(
        default=None,
        description="Name of the Gemini model used or None if fallback"
    )
    model: Optional[str] = Field(default=None, description="Synced alias for model_used")
    source_mode: Literal["live_gemini", "mocked_provider", "deterministic_fallback"] = Field(
        default="deterministic_fallback",
        description="Explicit provenance mode distinguishing live Gemini, mocked provider, and deterministic fallback"
    )
    provider_outcome: Optional[str] = Field(
        default="deterministic_fallback",
        description="Bounded provider transport outcome classification"
    )
    transport_timeout: Optional[int] = Field(default=None, description="Configured transport timeout seconds")

    @model_validator(mode="after")
    def sync_aliases(self):
        # Sync status and plan_state
        if not self.plan_state:
            self.plan_state = self.status

        # Enforce ready gate invariant: invalid/clarification plans MUST NEVER claim is_valid=True
        if self.status != "ready":
            self.is_valid = False

        # Sync tasks, steps, and execution_plan
        if not self.steps and self.tasks:
            self.steps = list(self.tasks)
        elif not self.tasks and self.steps:
            self.tasks = list(self.steps)

        if not self.execution_plan and self.tasks:
            self.execution_plan = list(self.tasks)
        elif not self.tasks and self.execution_plan:
            self.tasks = list(self.execution_plan)

        # Sync required_components and components
        if not self.components and self.required_components:
            self.components = list(self.required_components)
        elif not self.required_components and self.components:
            self.required_components = list(self.components)

        # Sync name, description, goal
        if not self.goal:
            self.goal = self.project_objective
        if not self.name:
            self.name = self.project_objective[:100] if self.project_objective else "Synthesized Agent Workflow"
        if not self.description:
            self.description = self.architecture_summary or self.project_objective

        # Sync provider provenance fields
        if not self.provider:
            self.provider = self.ai_provider
        if self.model is None and self.model_used is not None:
            self.model = self.model_used

        return self


class BaselineBindRequest(BaseModel):
    """Request to bind an immutable baseline to a saved workflow revision (M1/M3)."""

    baseline_id: str = Field(..., min_length=3)
    workflow_id: str = Field(..., min_length=1)
    revision_id: str = Field(..., min_length=1)
    baseline_digest: Optional[str] = Field(default=None, description="Expected canonical digest to verify freshness")


class BaselineLookupResponse(BaseModel):
    """Readback of immutable original requirements & criteria for M1/M5/M6."""

    baseline_id: str
    baseline_digest: str
    source_text_digest: str
    workflow_id: Optional[str] = None
    revision_id: Optional[str] = None
    parent_baseline_id: Optional[str] = None
    original_text: str
    project_objective: str
    clarification_answers: Dict[str, str] = Field(default_factory=dict)
    requirements: Dict[str, Any] = Field(default_factory=dict)
    acceptance_criteria: List[AcceptanceCriterion] = Field(default_factory=list)
    edge_cases: List[EdgeCaseScenario] = Field(default_factory=list)
    test_scenarios: List[TestScenario] = Field(default_factory=list)


BASELINE_SCHEMA_VERSION = "1.0.0"
EXECUTION_PLAN_COMPATIBILITY_VERSION = "1.1.0"
PUBLISHED_BASELINE_ID_PATTERN = r"^bl-[0-9a-f]{16}$"
PUBLISHED_BASELINE_DIGEST_PATTERN = r"^[0-9a-f]{64}$"


class BaselineReference(BaseModel):
    """
    Immutable shared baseline reference carrying (baseline_id, baseline_digest).
    Requires non-empty strings by default; Member 1 strict server format confirmation
    remains pending, while Member 2's published format matches PUBLISHED_BASELINE_*.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    baseline_id: str = Field(..., min_length=1)
    baseline_digest: str = Field(..., min_length=1)

    @field_validator("baseline_id", "baseline_digest")
    @classmethod
    def reject_blank_values(cls, value: str) -> str:
        if not isinstance(value, str) or not value.strip() or value != value.strip():
            raise ValueError("Baseline reference fields must be non-empty trimmed strings.")
        return value


class OriginalRequirementsSummary(BaseModel):
    """Preserved natural-language user prompt, clarifications, inclusions, exclusions, and constraints."""

    original_text: str = Field(..., min_length=1, description="Exact verbatim original user request")
    source_text_digest: str = Field(..., pattern=r"^[0-9a-f]{64}$")
    project_objective: str = Field(..., min_length=1)
    clarification_answers: Dict[str, str] = Field(default_factory=dict)
    clarification_fingerprint: str = Field(..., pattern=r"^[0-9a-f]{64}$")
    inclusions: List[str] = Field(default_factory=list)
    exclusions: List[str] = Field(default_factory=list)
    requested_output_format: Optional[str] = Field(default=None)
    explicit_conditions: List[Dict[str, Any]] = Field(default_factory=list)
    thresholds_and_constraints: List[str] = Field(default_factory=list)
    required_tools: List[str] = Field(default_factory=list)
    prohibited_tools: List[str] = Field(default_factory=list)
    ambiguities: List[str] = Field(default_factory=list)
    contradictions: List[str] = Field(default_factory=list)


class BaselineStructuredRequirementItem(BaseModel):
    """Stable, deterministic structured requirement record independent of downstream task order."""

    requirement_id: str = Field(..., pattern=r"^REQ-\d{2,}$")
    category: Literal["input", "processing", "output", "threshold", "approval", "constraint", "tool"]
    description: str = Field(..., min_length=1)
    source_reference: str = Field(default="original_text")
    explicit_constraints: List[str] = Field(default_factory=list)
    required_behavior: str = Field(..., min_length=1)
    expected_outcome: str = Field(default="")
    target_field: Optional[str] = Field(default=None)
    operator: Optional[str] = Field(default=None)
    value: Optional[Any] = Field(default=None)
    values: List[str] = Field(default_factory=list)
    required: bool = Field(default=True)


class BaselineTypedCriterionItem(BaseModel):
    """Immutable acceptance criterion derived from original requirements with stable ID."""

    criterion_id: str = Field(..., pattern=r"^AC\d+$")
    requirement_id: str = Field(..., pattern=r"^REQ-\d{2,}$")
    description: str = Field(..., min_length=1)
    assertion: str = Field(..., min_length=1)
    operator: Optional[str] = Field(default=None)
    expected_value: Optional[Any] = Field(default=None)
    expected: Dict[str, Any] = Field(default_factory=dict)
    verification_intent: str = Field(..., min_length=1)
    example_type: Literal["positive", "negative", "boundary"] = Field(default="positive")


class OriginalRequirementsBaselinePayload(BaseModel):
    """
    Member 2 Producer Schema for Original Requirements Baseline (Baseline Schema v1.0.0).
    Explicitly separates local compatibility digests from Member 1 authoritative persistence.
    """

    baseline_schema_version: str = Field(default=BASELINE_SCHEMA_VERSION)
    execution_plan_schema_version: str = Field(default=EXECUTION_PLAN_COMPATIBILITY_VERSION)
    baseline_authority: Literal["local_compatibility_only", "member1_authoritative"] = Field(
        default="local_compatibility_only",
        description="Distinguishes local M2 compatibility identity/digest from Member 1 authoritative storage",
    )
    baseline_id: Optional[str] = Field(default=None, pattern=r"^bl-[0-9a-f]{16}$")
    baseline_digest: Optional[str] = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    original_requirements: OriginalRequirementsSummary
    structured_requirements: List[BaselineStructuredRequirementItem] = Field(default_factory=list)
    acceptance_criteria: List[BaselineTypedCriterionItem] = Field(default_factory=list)
    edge_cases: List[EdgeCaseScenario] = Field(default_factory=list)
    test_scenarios: List[TestScenario] = Field(default_factory=list)

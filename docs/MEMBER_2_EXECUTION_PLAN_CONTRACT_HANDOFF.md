# Member 2 Execution-Plan Contract Handoff (`BRIEF-3-01` Interface Specification)

- **Project:** AgentForge AI (`https://github.com/vaishnavtt/Agent_build.git`)
- **Author Role:** Member 2 — AI Requirement Analysis & Agent Architect
- **Target Consumer:** Member 3 (`BRIEF-3-01` — Visual Workflow Generation)
- **Active Branch:** `member-2`
- **Published Commit SHA:** `38ace92bafe335f134e51c2df09879bb71334061`
- **Inspection & Test Timestamp:** `2026-12-02`
- **Status Legend:** `IMPLEMENTED AND VERIFIED` | `IMPLEMENTED BUT NOT VERIFIED` | `PARTIALLY IMPLEMENTED` | `NOT IMPLEMENTED` | `BLOCKED`

---

## 1. Repository and Implementation Verification

Full repository inspection on branch `member-2` (`38ace92bafe335f134e51c2df09879bb71334061`) verified the following implementation inventory:

| Artifact / Capability | File Path | Status | Verification Notes |
|---|---|---|---|
| FastAPI Application & Router Mount | `backend/app/main.py`, `backend/app/api/v1/router.py` | `IMPLEMENTED AND VERIFIED` | Mounts `agents.router` at `/api/v1/agents` (note: `/api/workflows` & `/api/executions` also aliased; `/api/v1/agents` is only at `/api/v1/agents`). |
| Settings & Gemini Defaults | `backend/app/core/config.py` | `IMPLEMENTED AND VERIFIED` | Loads `.env`; defines `GEMINI_DEFAULT_MODEL="gemini-2.5-flash"` (overridden at runtime if host `.env` specifies another value such as `gemini-1.5-pro`), `GEMINI_REQUEST_TIMEOUT_SECONDS=30`, `GEMINI_MAX_RETRIES=2`, `SUPPORTED_GEMINI_MODELS`. |
| Modernized Gemini Client Boundary | `backend/app/core/gemini_client.py` | `IMPLEMENTED AND VERIFIED` (mocked) / `BLOCKED` (live API) | Uses `google.genai.Client`; `GEMINI_API_KEY` is not configured in this runtime (`has_valid_api_key` check `_get_api_key() is None`), so live Gemini API execution is `BLOCKED` and falls back to `deterministic_engine`. |
| Execution-Plan Pydantic Models | `backend/app/schemas/requirement_analysis.py` | `IMPLEMENTED AND VERIFIED` | Defines `ExecutionPlanResponse`, `TaskDecompositionItem`, `RequirementsBreakdown`, `StructuredRequirementRecord`, `TypedConstraint`, `WorkflowConnectionSpec`, `ValidationIssueSpec`, `AcceptanceCriterion`, `EdgeCaseScenario`, `TestScenario`, `ClarificationQuestion`, `AnalysisRequest`, `BaselineBindRequest`, `BaselineLookupResponse`. |
| Shared JSON Schema Artifact | `shared/execution_plan.schema.json` | `IMPLEMENTED BUT NOT VERIFIED` | Hand-maintained Draft-07 schema for M2/M3/M5/M6; differs in `required` keys from `ExecutionPlanResponse.model_json_schema()` (see Section 17). |
| Shared Node Definitions | `shared/node_definitions.json` | `PARTIALLY IMPLEMENTED` | Defines the 7 node types & default configs, but still lists legacy `Tool.toolName` options (`python_interpreter`, `custom`) and lacks `gemini-2.5-*` model options. |
| Agent Wrapper & LangGraph Service | `backend/app/agents/requirement_analysis_agent.py`, `backend/app/services/requirement_analysis_service.py` | `IMPLEMENTED AND VERIFIED` | 7-node LangGraph `StateGraph`: `requirement_input` -> `requirement_analysis` -> `task_decomposition` -> `component_selection` -> `requirement_validation` -> (`planning` | `output`) -> `output`. |
| Legacy Template Planner Agent | `backend/app/agents/planner_agent.py` | `PARTIALLY IMPLEMENTED` | Exposed at `POST /api/v1/agents/plan`; returns raw React Flow `DEFAULT_TEMPLATES` dict (`{name, description, requirements, nodes, edges}`), NOT `ExecutionPlanResponse`. Do **not** consume for `BRIEF-3-01`. |
| Agents API Endpoints | `backend/app/api/v1/endpoints/agents.py` | `IMPLEMENTED AND VERIFIED` | Exposes `GET /api/v1/agents/catalog`, `POST /api/v1/agents/analyze`, `POST /api/v1/agents/baselines/bind`, `GET /api/v1/agents/baselines/{workflow_id}/{revision_id}`, `GET .../testing`. |
| Capability & Tool Registry Catalog | `backend/app/services/tool_catalog.py` | `IMPLEMENTED AND VERIFIED` | Canonical 7 components, `CANONICAL_PORTS`, `SUPPORTED_CONDITION_OPERATORS`, and M4-synced `M4_CANONICAL_TOOLS`. Dynamically imports `app.engine.tool_registry` if mounted (`backend/app/engine` is absent on `member-2` and lives on `origin/member-4`). |
| Immutable Baseline Persistence | `backend/app/models/requirement_baseline.py`, `backend/app/services/baseline_service.py` | `IMPLEMENTED AND VERIFIED` | Persists immutable SHA-256 requirement baselines in SQLite and binds `(workflow_id, revision_id)`. |
| Cross-Branch `POST /api/v1/workflows/generate` Runtime | `origin/feat/member-3-workflow-generation` | `BLOCKED` (unmerged) | Endpoint does not exist on `member-2` branch (`member-2` has M1 workflow CRUD routes). |

---

## 2. Exact Pydantic Execution-Plan Model

**Status:** `IMPLEMENTED AND VERIFIED`  
**Pydantic Compatibility:** Tested on **Pydantic `2.14.3`** (`BaseModel`, `Field`, `model_validator(mode="after")`, `model_json_schema()`, `model_dump()`). Incompatible with Pydantic v1 without porting `model_validator` / `model_json_schema`.

- **Exact Execution-Plan Model Class Name:** `ExecutionPlanResponse`
- **API Request Model Class Name:** `AnalysisRequest`
- **Supporting Enumeration & Nested Models:** `SupportedComponent`, `SUPPORTED_COMPONENTS_LIST`, `TypedConstraint`, `StructuredRequirementRecord`, `WorkflowConnectionSpec`, `ValidationIssueSpec`, `TaskDecompositionItem`, `RequirementsBreakdown`, `AcceptanceCriterion`, `EdgeCaseScenario`, `TestScenario`, `ClarificationQuestion`, `BaselineBindRequest`, `BaselineLookupResponse`.

### Complete Source Code (`backend/app/schemas/requirement_analysis.py`)

```python
from typing import List, Dict, Any, Optional, Literal
from pydantic import BaseModel, Field, model_validator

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
        if not self.id:
            self.id = self.task_id
        if not self.step_id:
            self.step_id = self.task_id

        if not self.task_name and self.title:
            self.task_name = self.title
        elif not self.task_name:
            self.task_name = f"Task {self.task_id}"
        if not self.title:
            self.title = self.task_name

        if not self.description and self.task_description:
            self.description = self.task_description
        elif not self.task_description and self.description:
            self.task_description = self.description

        chosen_comp = self.component or self.component_type or self.required_component
        self.component = chosen_comp
        self.component_type = chosen_comp
        self.required_component = chosen_comp

        if chosen_comp in CANONICAL_PORTS:
            if not self.inputs:
                self.inputs = list(CANONICAL_PORTS[chosen_comp]["inputs"])
            if not self.outputs:
                self.outputs = list(CANONICAL_PORTS[chosen_comp]["outputs"])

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

    schema_version: str = Field(default="1.1.0", description="Envelope schema version")
    contract_version: str = Field(default="1.1.0", description="Contract schema version for Member 3 and Member 5")
    plan_id: Optional[str] = Field(default=None, description="Unique identifier for this execution plan")
    baseline_id: Optional[str] = Field(default=None, description="Immutable baseline identity")
    baseline_digest: Optional[str] = Field(default=None, description="Canonical SHA-256 digest of requirements & criteria")
    name: Optional[str] = Field(default=None, description="Concise workflow name for Member 3 Generator")
    description: Optional[str] = Field(default=None, description="Workflow description for Member 3 Generator")
    goal: Optional[str] = Field(default=None, description="Alias for project_objective")
    version: str = Field(default="1.0.0", description="Initial workflow version")

    project_objective: str = Field(..., description="Understood high-level objective of the agent")
    original_text: Optional[str] = Field(default=None, description="Immutable original natural-language description")
    source_text_digest: Optional[str] = Field(default=None, description="SHA-256 digest of original_text")
    clarification_fingerprint: Optional[str] = Field(default=None, description="Canonical digest of applied clarification answers")
    clarification_answers: Dict[str, str] = Field(default_factory=dict, description="Applied clarification answers")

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
        if not self.plan_state:
            self.plan_state = self.status

        if self.status != "ready":
            self.is_valid = False

        if not self.steps and self.tasks:
            self.steps = list(self.tasks)
        elif not self.tasks and self.steps:
            self.tasks = list(self.steps)

        if not self.execution_plan and self.tasks:
            self.execution_plan = list(self.tasks)
        elif not self.tasks and self.execution_plan:
            self.tasks = list(self.execution_plan)

        if not self.components and self.required_components:
            self.components = list(self.required_components)
        elif not self.required_components and self.components:
            self.required_components = list(self.components)

        if not self.goal:
            self.goal = self.project_objective
        if not self.name:
            self.name = self.project_objective[:100] if self.project_objective else "Synthesized Agent Workflow"
        if not self.description:
            self.description = self.architecture_summary or self.project_objective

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
```

---

## 3. Actual Generated JSON Schema

Generated directly in Python (`Pydantic 2.14.3`) via `ExecutionPlanResponse.model_json_schema()`:

```json
{
  "$defs": {
    "AcceptanceCriterion": {
      "description": "Measurable, testable acceptance criterion with typed expectations for Member 5 & Member 6.",
      "properties": {
        "id": {
          "description": "Unique criterion identifier e.g. AC1, AC2",
          "title": "Id",
          "type": "string"
        },
        "criterion_id": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "Alias for id for baseline contract",
          "title": "Criterion Id"
        },
        "requirement_id": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "Linked unique requirement ID e.g. REQ-01",
          "title": "Requirement Id"
        },
        "criteria": {
          "description": "Specific, verifiable rule or condition to satisfy",
          "title": "Criteria",
          "type": "string"
        },
        "assertion": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "Alias for criteria / formal assertion text",
          "title": "Assertion"
        },
        "description": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": "",
          "description": "Detailed explanation of the criterion",
          "title": "Description"
        },
        "pass_condition": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "Explicit testable pass condition",
          "title": "Pass Condition"
        },
        "expected": {
          "anyOf": [
            {
              "additionalProperties": true,
              "type": "object"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "Structured expected verification payload {type, operator, value, required_fields, branch, approval_state}",
          "title": "Expected"
        },
        "sample_input": {
          "anyOf": [
            {
              "additionalProperties": true,
              "type": "object"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Sample Input"
        },
        "expected_type": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Expected Type"
        },
        "required_fields": {
          "anyOf": [
            {
              "items": {
                "type": "string"
              },
              "type": "array"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Required Fields"
        },
        "expected_value": {
          "anyOf": [
            {},
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Expected Value"
        },
        "operator": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Operator"
        },
        "min_value": {
          "anyOf": [
            {
              "type": "number"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Min Value"
        },
        "max_value": {
          "anyOf": [
            {
              "type": "number"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Max Value"
        },
        "min_length": {
          "anyOf": [
            {
              "type": "integer"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Min Length"
        },
        "max_length": {
          "anyOf": [
            {
              "type": "integer"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Max Length"
        },
        "expected_branch": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Expected Branch"
        },
        "expected_approval_state": {
          "anyOf": [
            {
              "enum": [
                "APPROVED",
                "REJECTED",
                "WAITING_FOR_APPROVAL"
              ],
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Expected Approval State"
        },
        "example_type": {
          "default": "positive",
          "enum": [
            "positive",
            "negative",
            "boundary"
          ],
          "title": "Example Type",
          "type": "string"
        }
      },
      "required": [
        "id",
        "criteria"
      ],
      "title": "AcceptanceCriterion",
      "type": "object"
    },
    "ClarificationQuestion": {
      "description": "Clarification question generated when requirements are ambiguous or contradictory.",
      "properties": {
        "id": {
          "description": "Identifier for question, e.g. Q1, Q2",
          "title": "Id",
          "type": "string"
        },
        "question": {
          "description": "The clarification question for the user",
          "title": "Question",
          "type": "string"
        },
        "reason": {
          "description": "Explanation of why clarification is needed to build a reliable plan",
          "title": "Reason",
          "type": "string"
        },
        "category": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": "clarification",
          "description": "Question category e.g. input_source, output_format, contradiction, unsupported_capability",
          "title": "Category"
        }
      },
      "required": [
        "id",
        "question",
        "reason"
      ],
      "title": "ClarificationQuestion",
      "type": "object"
    },
    "EdgeCaseScenario": {
      "description": "Edge-case or invalid-input failure scenario to ensure workflow resilience.",
      "properties": {
        "scenario_id": {
          "description": "Unique scenario ID e.g. EC1, EC2",
          "title": "Scenario Id",
          "type": "string"
        },
        "description": {
          "description": "Description of the edge case or failure mode",
          "title": "Description",
          "type": "string"
        },
        "input_condition": {
          "description": "Specific abnormal, boundary, or invalid input triggering the scenario",
          "title": "Input Condition",
          "type": "string"
        },
        "expected_behavior": {
          "description": "Expected system handling (e.g. graceful error, fallback, human alert)",
          "title": "Expected Behavior",
          "type": "string"
        },
        "expected_result": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": "",
          "description": "Expected outcome or error response",
          "title": "Expected Result"
        },
        "sample_input": {
          "anyOf": [
            {
              "additionalProperties": true,
              "type": "object"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "Typed sample input for Member 5",
          "title": "Sample Input"
        },
        "expected_outcome": {
          "anyOf": [
            {
              "enum": [
                "SUCCESS",
                "SAFE_REJECTION",
                "WAITING_FOR_APPROVAL",
                "UNVERIFIABLE_SEMANTIC"
              ],
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Expected Outcome"
        },
        "severity": {
          "default": "Medium",
          "description": "Severity level of the edge case impact",
          "enum": [
            "Low",
            "Medium",
            "High",
            "Critical"
          ],
          "title": "Severity",
          "type": "string"
        }
      },
      "required": [
        "scenario_id",
        "description",
        "input_condition",
        "expected_behavior"
      ],
      "title": "EdgeCaseScenario",
      "type": "object"
    },
    "RequirementsBreakdown": {
      "description": "Extracted requirements categorized by purpose with immutable typed records.",
      "properties": {
        "functional": {
          "description": "Functional capabilities and business logic",
          "items": {
            "type": "string"
          },
          "title": "Functional",
          "type": "array"
        },
        "non_functional": {
          "description": "Non-functional requirements like latency, safety, scalability",
          "items": {
            "type": "string"
          },
          "title": "Non Functional",
          "type": "array"
        },
        "inputs": {
          "description": "Data and trigger inputs required",
          "items": {
            "type": "string"
          },
          "title": "Inputs",
          "type": "array"
        },
        "processing": {
          "description": "Processing and reasoning steps needed",
          "items": {
            "type": "string"
          },
          "title": "Processing",
          "type": "array"
        },
        "outputs": {
          "description": "Expected artifacts, reports, or results",
          "items": {
            "type": "string"
          },
          "title": "Outputs",
          "type": "array"
        },
        "expected_outputs": {
          "description": "Alias for outputs for schema flexibility",
          "items": {
            "type": "string"
          },
          "title": "Expected Outputs",
          "type": "array"
        },
        "tools": {
          "description": "External tools, APIs, or data integrations",
          "items": {
            "type": "string"
          },
          "title": "Tools",
          "type": "array"
        },
        "constraints": {
          "description": "Constraints, timeouts, or policy rules",
          "items": {
            "type": "string"
          },
          "title": "Constraints",
          "type": "array"
        },
        "requirement_records": {
          "description": "Typed requirement records with stable IDs (REQ-01, ...)",
          "items": {
            "$ref": "#/$defs/StructuredRequirementRecord"
          },
          "title": "Requirement Records",
          "type": "array"
        },
        "typed_constraints": {
          "description": "Structured machine-verifiable constraints extracted from user prompt",
          "items": {
            "$ref": "#/$defs/TypedConstraint"
          },
          "title": "Typed Constraints",
          "type": "array"
        }
      },
      "title": "RequirementsBreakdown",
      "type": "object"
    },
    "StructuredRequirementRecord": {
      "description": "Stable, uniquely identified requirement record linked by AcceptanceCriterion.",
      "properties": {
        "requirement_id": {
          "description": "Stable requirement ID e.g. REQ-01",
          "title": "Requirement Id",
          "type": "string"
        },
        "category": {
          "enum": [
            "input",
            "processing",
            "output",
            "threshold",
            "approval",
            "constraint",
            "tool"
          ],
          "title": "Category",
          "type": "string"
        },
        "description": {
          "description": "Exact preserved requirement specification",
          "title": "Description",
          "type": "string"
        },
        "fields": {
          "description": "Exact ordered field IDs if applicable",
          "items": {
            "type": "string"
          },
          "title": "Fields",
          "type": "array"
        },
        "target_field": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "Target field if threshold/filter requirement",
          "title": "Target Field"
        },
        "operator": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "Operator if threshold/filter requirement",
          "title": "Operator"
        },
        "threshold_value": {
          "anyOf": [
            {},
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "Numeric or scalar threshold value",
          "title": "Threshold Value"
        },
        "required": {
          "default": true,
          "title": "Required",
          "type": "boolean"
        }
      },
      "required": [
        "requirement_id",
        "category",
        "description"
      ],
      "title": "StructuredRequirementRecord",
      "type": "object"
    },
    "TaskDecompositionItem": {
      "description": "An ordered, executable task/step unified for Member 2 and Member 3 Generator.",
      "properties": {
        "task_id": {
          "description": "Unique task identifier, e.g. T1, T2",
          "title": "Task Id",
          "type": "string"
        },
        "id": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "Alias for task_id for Member 3 ExecutionPlanStep",
          "title": "Id"
        },
        "step_id": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "Alias for task_id for Member 3 ExecutionPlanStep",
          "title": "Step Id"
        },
        "task_name": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": "",
          "description": "Concise human-readable task name",
          "title": "Task Name"
        },
        "title": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "Alias for task_name for Member 3 ExecutionPlanStep",
          "title": "Title"
        },
        "description": {
          "default": "",
          "description": "Detailed explanation of what the task performs",
          "title": "Description",
          "type": "string"
        },
        "task_description": {
          "default": "",
          "description": "Alias for description for backward/forward compatibility",
          "title": "Task Description",
          "type": "string"
        },
        "component": {
          "description": "Required canonical workflow component",
          "title": "Component",
          "type": "string"
        },
        "component_type": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "Alias for component matching Member 2 & Member 3 contracts",
          "title": "Component Type"
        },
        "required_component": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "Alias for component for contract compatibility",
          "title": "Required Component"
        },
        "input": {
          "default": "",
          "description": "Inputs consumed by this task",
          "title": "Input",
          "type": "string"
        },
        "expected_output": {
          "default": "",
          "description": "Output produced by this task",
          "title": "Expected Output",
          "type": "string"
        },
        "inputs": {
          "description": "Canonical input ports for Member 3",
          "items": {
            "type": "string"
          },
          "title": "Inputs",
          "type": "array"
        },
        "outputs": {
          "description": "Canonical output ports for Member 3",
          "items": {
            "type": "string"
          },
          "title": "Outputs",
          "type": "array"
        },
        "dependencies": {
          "description": "List of prerequisite task IDs that must complete before this task executes",
          "items": {
            "type": "string"
          },
          "title": "Dependencies",
          "type": "array"
        },
        "next_steps": {
          "description": "Forward target task/step IDs for Member 3 Generator",
          "items": {
            "type": "string"
          },
          "title": "Next Steps",
          "type": "array"
        },
        "branch_conditions": {
          "anyOf": [
            {
              "additionalProperties": {
                "type": "string"
              },
              "type": "object"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "For Condition/Human Approval tasks: maps branch key ('true'/'false' or 'approved'/'rejected') to target task_id",
          "title": "Branch Conditions"
        },
        "execution_order": {
          "default": 1,
          "description": "1-based topological execution sequence order",
          "minimum": 1,
          "title": "Execution Order",
          "type": "integer"
        },
        "component_config_hints": {
          "anyOf": [
            {
              "additionalProperties": true,
              "type": "object"
            },
            {
              "type": "null"
            }
          ],
          "description": "Configuration parameters and hints for Member 3's node configuration",
          "title": "Component Config Hints"
        },
        "config": {
          "anyOf": [
            {
              "additionalProperties": true,
              "type": "object"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "Canonical Member 3 node configuration synced from component_config_hints",
          "title": "Config"
        },
        "requirement_ids": {
          "description": "Linked StructuredRequirementRecord IDs satisfied by this task",
          "items": {
            "type": "string"
          },
          "title": "Requirement Ids",
          "type": "array"
        }
      },
      "required": [
        "task_id",
        "component"
      ],
      "title": "TaskDecompositionItem",
      "type": "object"
    },
    "TestScenario": {
      "description": "Automated test scenario for Member 5 testing module and validation.",
      "properties": {
        "test_id": {
          "description": "Unique test scenario ID e.g. TS1, TS2",
          "title": "Test Id",
          "type": "string"
        },
        "requirement_id": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "Linked criterion ID (AC1, ...) or unique requirement ID",
          "title": "Requirement Id"
        },
        "test_description": {
          "description": "Description of test purpose",
          "title": "Test Description",
          "type": "string"
        },
        "test_input": {
          "default": "",
          "description": "Sample test input payload or parameters",
          "title": "Test Input"
        },
        "expected_output": {
          "default": "",
          "description": "Expected output or response payload",
          "title": "Expected Output"
        },
        "expected_status": {
          "default": "SUCCESS",
          "description": "Expected execution status e.g. SUCCESS, FAILURE, ERROR, WAITING_FOR_APPROVAL",
          "title": "Expected Status",
          "type": "string"
        },
        "expected_outcome": {
          "anyOf": [
            {
              "enum": [
                "SUCCESS",
                "SAFE_REJECTION",
                "WAITING_FOR_APPROVAL",
                "UNVERIFIABLE_SEMANTIC"
              ],
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Expected Outcome"
        },
        "pass_fail_condition": {
          "description": "Measurable evaluation check to determine pass/fail",
          "title": "Pass Fail Condition",
          "type": "string"
        },
        "scenario_type": {
          "default": "positive",
          "description": "Scenario type for test stratification",
          "enum": [
            "positive",
            "negative",
            "edge_case"
          ],
          "title": "Scenario Type",
          "type": "string"
        },
        "assert_exact_output": {
          "anyOf": [
            {
              "type": "boolean"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "When True, Member 5 treats expected_output as mandatory exact-value assertion",
          "title": "Assert Exact Output"
        }
      },
      "required": [
        "test_id",
        "test_description",
        "pass_fail_condition"
      ],
      "title": "TestScenario",
      "type": "object"
    },
    "TypedConstraint": {
      "description": "Typed constraint extracted deterministically from original prompt and clarifications.",
      "properties": {
        "constraint_id": {
          "description": "Unique constraint identifier e.g. CON-01",
          "title": "Constraint Id",
          "type": "string"
        },
        "constraint_type": {
          "description": "Semantic category of the constraint",
          "enum": [
            "output_format",
            "output_fields",
            "numeric_threshold",
            "approval",
            "restriction",
            "tool_requirement",
            "general"
          ],
          "title": "Constraint Type",
          "type": "string"
        },
        "description": {
          "description": "Human-readable constraint text",
          "title": "Description",
          "type": "string"
        },
        "target_field": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "Target field name e.g. age, value, score",
          "title": "Target Field"
        },
        "operator": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "Normalized operator e.g. greater_than, greater_than_or_equal",
          "title": "Operator"
        },
        "value": {
          "anyOf": [
            {},
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "Expected scalar threshold or format value",
          "title": "Value"
        },
        "values": {
          "description": "Ordered expected field IDs or values",
          "items": {
            "type": "string"
          },
          "title": "Values",
          "type": "array"
        },
        "required": {
          "default": true,
          "description": "Whether constraint is mandatory",
          "title": "Required",
          "type": "boolean"
        }
      },
      "required": [
        "constraint_id",
        "constraint_type",
        "description"
      ],
      "title": "TypedConstraint",
      "type": "object"
    },
    "ValidationIssueSpec": {
      "description": "Structured validation issue with corrective guidance.",
      "properties": {
        "code": {
          "description": "Machine-readable validation issue code",
          "title": "Code",
          "type": "string"
        },
        "severity": {
          "default": "error",
          "enum": [
            "error",
            "warning"
          ],
          "title": "Severity",
          "type": "string"
        },
        "task_id": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "Offending task/step ID if scoped",
          "title": "Task Id"
        },
        "message": {
          "description": "Safe, understandable error message",
          "title": "Message",
          "type": "string"
        },
        "corrective_action": {
          "description": "Actionable fix recommendation",
          "title": "Corrective Action",
          "type": "string"
        }
      },
      "required": [
        "code",
        "message",
        "corrective_action"
      ],
      "title": "ValidationIssueSpec",
      "type": "object"
    },
    "WorkflowConnectionSpec": {
      "description": "Explicit named edge/connection between workflow tasks/steps.",
      "properties": {
        "id": {
          "description": "Unique edge ID",
          "title": "Id",
          "type": "string"
        },
        "source": {
          "description": "Source task/step ID",
          "title": "Source",
          "type": "string"
        },
        "target": {
          "description": "Target task/step ID",
          "title": "Target",
          "type": "string"
        },
        "source_handle": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "Canonical output port on source component",
          "title": "Source Handle"
        },
        "target_handle": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "Canonical input port on target component",
          "title": "Target Handle"
        },
        "condition": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "Branch condition key if conditional edge",
          "title": "Condition"
        }
      },
      "required": [
        "id",
        "source",
        "target"
      ],
      "title": "WorkflowConnectionSpec",
      "type": "object"
    }
  },
  "description": "Structured execution plan output ready for direct handoff to Member 3, Member 5, and Member 6.",
  "properties": {
    "schema_version": {
      "default": "1.1.0",
      "description": "Envelope schema version",
      "title": "Schema Version",
      "type": "string"
    },
    "contract_version": {
      "default": "1.1.0",
      "description": "Contract schema version for Member 3 and Member 5",
      "title": "Contract Version",
      "type": "string"
    },
    "plan_id": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Unique identifier for this execution plan",
      "title": "Plan Id"
    },
    "baseline_id": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Immutable baseline identity",
      "title": "Baseline Id"
    },
    "baseline_digest": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Canonical SHA-256 digest of requirements & criteria",
      "title": "Baseline Digest"
    },
    "name": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Concise workflow name for Member 3 Generator",
      "title": "Name"
    },
    "description": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Workflow description for Member 3 Generator",
      "title": "Description"
    },
    "goal": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Alias for project_objective",
      "title": "Goal"
    },
    "version": {
      "default": "1.0.0",
      "description": "Initial workflow version",
      "title": "Version",
      "type": "string"
    },
    "project_objective": {
      "description": "Understood high-level objective of the agent",
      "title": "Project Objective",
      "type": "string"
    },
    "original_text": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Immutable original natural-language description",
      "title": "Original Text"
    },
    "source_text_digest": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "SHA-256 digest of original_text",
      "title": "Source Text Digest"
    },
    "clarification_fingerprint": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Canonical digest of applied clarification answers",
      "title": "Clarification Fingerprint"
    },
    "clarification_answers": {
      "additionalProperties": {
        "type": "string"
      },
      "description": "Applied clarification answers",
      "title": "Clarification Answers",
      "type": "object"
    },
    "status": {
      "default": "ready",
      "description": "Status of planning: ready for workflow generation, needs clarification, or invalid",
      "enum": [
        "ready",
        "needs_clarification",
        "invalid",
        "error"
      ],
      "title": "Status",
      "type": "string"
    },
    "plan_state": {
      "anyOf": [
        {
          "enum": [
            "ready",
            "needs_clarification",
            "invalid",
            "error"
          ],
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Normalized plan_state synced with status",
      "title": "Plan State"
    },
    "is_valid": {
      "default": true,
      "description": "Whether the workflow plan passed strict structural and contract validations",
      "title": "Is Valid",
      "type": "boolean"
    },
    "validation_errors": {
      "description": "List of critical validation errors preventing plan readiness",
      "items": {
        "type": "string"
      },
      "title": "Validation Errors",
      "type": "array"
    },
    "corrective_actions": {
      "description": "List of actionable corrective recommendations to resolve validation errors",
      "items": {
        "type": "string"
      },
      "title": "Corrective Actions",
      "type": "array"
    },
    "issues": {
      "description": "Structured validation issues synced with validation_errors",
      "items": {
        "$ref": "#/$defs/ValidationIssueSpec"
      },
      "title": "Issues",
      "type": "array"
    },
    "contradictions": {
      "description": "Detected logical contradictions in user instructions or answers",
      "items": {
        "type": "string"
      },
      "title": "Contradictions",
      "type": "array"
    },
    "unsupported_capabilities": {
      "description": "Explicitly detected unsupported tools or actions requested by the user",
      "items": {
        "type": "string"
      },
      "title": "Unsupported Capabilities",
      "type": "array"
    },
    "required_approvals": {
      "description": "Mandatory human approval task IDs governing protected actions and outputs",
      "items": {
        "type": "string"
      },
      "title": "Required Approvals",
      "type": "array"
    },
    "requirements": {
      "$ref": "#/$defs/RequirementsBreakdown",
      "description": "Structured extracted requirements"
    },
    "tasks": {
      "description": "Ordered executable task decomposition",
      "items": {
        "$ref": "#/$defs/TaskDecompositionItem"
      },
      "title": "Tasks",
      "type": "array"
    },
    "steps": {
      "anyOf": [
        {
          "items": {
            "$ref": "#/$defs/TaskDecompositionItem"
          },
          "type": "array"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Member 3 compatible step list synced with tasks",
      "title": "Steps"
    },
    "execution_plan": {
      "anyOf": [
        {
          "items": {
            "$ref": "#/$defs/TaskDecompositionItem"
          },
          "type": "array"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Alias for tasks for Member 3 / Member 5 execution plan format",
      "title": "Execution Plan"
    },
    "connections": {
      "description": "Explicit directed connections with source/target handles",
      "items": {
        "$ref": "#/$defs/WorkflowConnectionSpec"
      },
      "title": "Connections",
      "type": "array"
    },
    "required_components": {
      "description": "Deduplicated list of required canonical components",
      "items": {
        "type": "string"
      },
      "title": "Required Components",
      "type": "array"
    },
    "components": {
      "anyOf": [
        {
          "items": {
            "type": "string"
          },
          "type": "array"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Alias for required_components",
      "title": "Components"
    },
    "clarification_questions": {
      "description": "Questions to ask user if requirements are incomplete or contradictory",
      "items": {
        "$ref": "#/$defs/ClarificationQuestion"
      },
      "title": "Clarification Questions",
      "type": "array"
    },
    "acceptance_criteria": {
      "description": "Testable, typed acceptance criteria for Member 5 & Member 6",
      "items": {
        "$ref": "#/$defs/AcceptanceCriterion"
      },
      "title": "Acceptance Criteria",
      "type": "array"
    },
    "edge_cases": {
      "description": "Identified edge cases and invalid-input handling scenarios",
      "items": {
        "$ref": "#/$defs/EdgeCaseScenario"
      },
      "title": "Edge Cases",
      "type": "array"
    },
    "test_scenarios": {
      "description": "Generated test scenarios for Member 5 automated testing module",
      "items": {
        "$ref": "#/$defs/TestScenario"
      },
      "title": "Test Scenarios",
      "type": "array"
    },
    "assumptions": {
      "description": "Technical and operational assumptions made during architecture synthesis",
      "items": {
        "type": "string"
      },
      "title": "Assumptions",
      "type": "array"
    },
    "confidence_score": {
      "default": 1.0,
      "description": "Confidence score in the requirement analysis and plan completeness",
      "maximum": 1.0,
      "minimum": 0.0,
      "title": "Confidence Score",
      "type": "number"
    },
    "architecture_summary": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Short technical architecture summary of the designed agent workflow",
      "title": "Architecture Summary"
    },
    "ai_provider": {
      "default": "deterministic_engine",
      "description": "Transparent indicator of whether Gemini API or deterministic fallback generated the analysis",
      "enum": [
        "google-gemini",
        "deterministic_engine",
        "mock"
      ],
      "title": "Ai Provider",
      "type": "string"
    },
    "provider": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Synced alias for ai_provider",
      "title": "Provider"
    },
    "model_used": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Name of the Gemini model used or None if fallback",
      "title": "Model Used"
    },
    "model": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Synced alias for model_used",
      "title": "Model"
    },
    "source_mode": {
      "default": "deterministic_fallback",
      "description": "Explicit provenance mode distinguishing live Gemini, mocked provider, and deterministic fallback",
      "enum": [
        "live_gemini",
        "mocked_provider",
        "deterministic_fallback"
      ],
      "title": "Source Mode",
      "type": "string"
    },
    "provider_outcome": {
      "anyOf": [
        {
          "type": "string"
        },
        {
          "type": "null"
        }
      ],
      "default": "deterministic_fallback",
      "description": "Bounded provider transport outcome classification",
      "title": "Provider Outcome"
    },
    "transport_timeout": {
      "anyOf": [
        {
          "type": "integer"
        },
        {
          "type": "null"
        }
      ],
      "default": null,
      "description": "Configured transport timeout seconds",
      "title": "Transport Timeout"
    }
  },
  "required": [
    "project_objective"
  ],
  "title": "ExecutionPlanResponse",
  "type": "object"
}
```

---

## 4. Untouched `READY` Planner Response

- **Input Supplied to `RequirementAnalysisAgent().analyze(description=...)`:**
  `"Summarize pasted text as JSON with title, summary and action_items."`
- **Execution Engine Used:** **Deterministic fallback engine** (`"ai_provider": "deterministic_engine"`, `"source_mode": "deterministic_fallback"`, `"provider_outcome": "missing_credentials"`, `"model_used": null`). Live Gemini execution did not run because no valid `GEMINI_API_KEY` is configured in this environment (`BLOCKED` for live Gemini).

```json
{
  "schema_version": "1.1.0",
  "contract_version": "1.1.0",
  "plan_id": "plan-7250e3dee4f2",
  "baseline_id": "bl-0e5ac8be107c6a62",
  "baseline_digest": "0e5ac8be107c6a629f97c65f54177f1eae80bcc2f87cf2a2aa80dac089682884",
  "name": "Summarize pasted text as JSON with title, summary and action_items.",
  "description": "Execution plan for 'Summarize pasted text as JSON with title, summary and action_items.' with 3 ordered steps utilizing canonical components: Input, LLM, Output.",
  "goal": "Summarize pasted text as JSON with title, summary and action_items.",
  "version": "1.0.0",
  "project_objective": "Summarize pasted text as JSON with title, summary and action_items.",
  "original_text": "Summarize pasted text as JSON with title, summary and action_items.",
  "source_text_digest": "41230728bd877b123aae3d2ed8d9cb686d2c02036220686cb510accf909fba7d",
  "clarification_fingerprint": "44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a",
  "clarification_answers": {},
  "status": "ready",
  "plan_state": "ready",
  "is_valid": true,
  "validation_errors": [],
  "corrective_actions": [],
  "issues": [],
  "contradictions": [],
  "unsupported_capabilities": [],
  "required_approvals": [],
  "requirements": {
    "functional": [
      "Ingest and validate source input: Pasted plain text payload",
      "Execute core processing pipeline for: Ingest Pasted plain text payload, Summarize content while preserving key facts and ordered structure",
      "Produce json payload containing exact fields: title, summary, action_items"
    ],
    "non_functional": [
      "Execution respects exact topological dependencies and DAG order",
      "Strict adherence to M3 canonical components and M4 registered tools",
      "Immutable original requirement baseline preserved across clarification turns"
    ],
    "inputs": [
      "Pasted plain text payload"
    ],
    "processing": [
      "Ingest Pasted plain text payload",
      "Summarize content while preserving key facts and ordered structure",
      "Emit output in 'json' format"
    ],
    "outputs": [
      "Structured JSON object with exact fields: title, summary, action_items"
    ],
    "expected_outputs": [
      "Structured JSON object with exact fields: title, summary, action_items"
    ],
    "tools": [],
    "constraints": [
      "Output format MUST be 'json'",
      "Preserve exact ordered output fields: title, summary, action_items"
    ],
    "requirement_records": [
      {
        "requirement_id": "REQ-01",
        "category": "input",
        "description": "Ingest and validate source input: Pasted plain text payload",
        "fields": [],
        "target_field": null,
        "operator": null,
        "threshold_value": null,
        "required": true
      },
      {
        "requirement_id": "REQ-02",
        "category": "processing",
        "description": "Execute core processing pipeline for: Ingest Pasted plain text payload, Summarize content while preserving key facts and ordered structure",
        "fields": [],
        "target_field": null,
        "operator": null,
        "threshold_value": null,
        "required": true
      },
      {
        "requirement_id": "REQ-03",
        "category": "output",
        "description": "Produce json payload containing exact fields: title, summary, action_items",
        "fields": [
          "title",
          "summary",
          "action_items"
        ],
        "target_field": "outputFormat",
        "operator": "equals",
        "threshold_value": "json",
        "required": true
      }
    ],
    "typed_constraints": [
      {
        "constraint_id": "CON-01",
        "constraint_type": "output_format",
        "description": "Output format MUST strictly equal 'json'",
        "target_field": "outputFormat",
        "operator": "equals",
        "value": "json",
        "values": [],
        "required": true
      },
      {
        "constraint_id": "CON-02",
        "constraint_type": "output_fields",
        "description": "Output must contain exact ordered fields: title, summary, action_items",
        "target_field": "required_fields",
        "operator": "contains_all_ordered",
        "value": [
          "title",
          "summary",
          "action_items"
        ],
        "values": [
          "title",
          "summary",
          "action_items"
        ],
        "required": true
      }
    ]
  },
  "tasks": [
    {
      "task_id": "T1",
      "id": "T1",
      "step_id": "T1",
      "task_name": "Ingest Pasted Text",
      "title": "Ingest Pasted Text",
      "description": "Ingest user-provided source files, pasted text, or structured parameters.",
      "task_description": "Ingest user-provided source files, pasted text, or structured parameters.",
      "component": "Input",
      "component_type": "Input",
      "required_component": "Input",
      "input": "Pasted plain text payload",
      "expected_output": "Validated raw input reference or text payload",
      "inputs": [],
      "outputs": [
        "output"
      ],
      "dependencies": [],
      "next_steps": [
        "T2"
      ],
      "branch_conditions": null,
      "execution_order": 1,
      "component_config_hints": {
        "inputType": "text",
        "required": true
      },
      "config": {
        "inputType": "text",
        "required": true
      },
      "requirement_ids": []
    },
    {
      "task_id": "T2",
      "id": "T2",
      "step_id": "T2",
      "task_name": "Summarize & Structure JSON",
      "title": "Summarize & Structure JSON",
      "description": "Process input for objective: Summarize pasted text as JSON with title, summary and action_items.. Return exact ordered fields: title, summary, action_items.",
      "task_description": "Process input for objective: Summarize pasted text as JSON with title, summary and action_items.. Return exact ordered fields: title, summary, action_items.",
      "component": "LLM",
      "component_type": "LLM",
      "required_component": "LLM",
      "input": "Data from T1",
      "expected_output": "Structured title, summary, action_items payload",
      "inputs": [
        "prompt",
        "context"
      ],
      "outputs": [
        "response",
        "tokens"
      ],
      "dependencies": [
        "T1"
      ],
      "next_steps": [
        "T3"
      ],
      "branch_conditions": null,
      "execution_order": 2,
      "component_config_hints": {
        "model": "gemini-1.5-pro",
        "temperature": 0.2,
        "maxOutputTokens": 2048,
        "responseFormat": "json_object",
        "systemPrompt": "Process input for objective: Summarize pasted text as JSON with title, summary and action_items.. Return exact ordered fields: title, summary, action_items.",
        "instructions": "Process input for objective: Summarize pasted text as JSON with title, summary and action_items.. Return exact ordered fields: title, summary, action_items.",
        "requiredFields": [
          "title",
          "summary",
          "action_items"
        ]
      },
      "config": {
        "model": "gemini-1.5-pro",
        "temperature": 0.2,
        "maxOutputTokens": 2048,
        "responseFormat": "json_object",
        "systemPrompt": "Process input for objective: Summarize pasted text as JSON with title, summary and action_items.. Return exact ordered fields: title, summary, action_items.",
        "instructions": "Process input for objective: Summarize pasted text as JSON with title, summary and action_items.. Return exact ordered fields: title, summary, action_items.",
        "requiredFields": [
          "title",
          "summary",
          "action_items"
        ]
      },
      "requirement_ids": []
    },
    {
      "task_id": "T3",
      "id": "T3",
      "step_id": "T3",
      "task_name": "Deliver JSON Output",
      "title": "Deliver JSON Output",
      "description": "Format and emit final deliverable strictly in 'json' format.",
      "task_description": "Format and emit final deliverable strictly in 'json' format.",
      "component": "Output",
      "component_type": "Output",
      "required_component": "Output",
      "input": "Validated results from T2",
      "expected_output": "Final json deliverable with fields ['title', 'summary', 'action_items']",
      "inputs": [
        "input"
      ],
      "outputs": [],
      "dependencies": [
        "T2"
      ],
      "next_steps": [],
      "branch_conditions": null,
      "execution_order": 3,
      "component_config_hints": {
        "outputFormat": "json",
        "includeExecutionMetrics": true,
        "requiredFields": [
          "title",
          "summary",
          "action_items"
        ]
      },
      "config": {
        "outputFormat": "json",
        "includeExecutionMetrics": true,
        "requiredFields": [
          "title",
          "summary",
          "action_items"
        ]
      },
      "requirement_ids": []
    }
  ],
  "steps": [
    {
      "task_id": "T1",
      "id": "T1",
      "step_id": "T1",
      "task_name": "Ingest Pasted Text",
      "title": "Ingest Pasted Text",
      "description": "Ingest user-provided source files, pasted text, or structured parameters.",
      "task_description": "Ingest user-provided source files, pasted text, or structured parameters.",
      "component": "Input",
      "component_type": "Input",
      "required_component": "Input",
      "input": "Pasted plain text payload",
      "expected_output": "Validated raw input reference or text payload",
      "inputs": [],
      "outputs": [
        "output"
      ],
      "dependencies": [],
      "next_steps": [
        "T2"
      ],
      "branch_conditions": null,
      "execution_order": 1,
      "component_config_hints": {
        "inputType": "text",
        "required": true
      },
      "config": {
        "inputType": "text",
        "required": true
      },
      "requirement_ids": []
    },
    {
      "task_id": "T2",
      "id": "T2",
      "step_id": "T2",
      "task_name": "Summarize & Structure JSON",
      "title": "Summarize & Structure JSON",
      "description": "Process input for objective: Summarize pasted text as JSON with title, summary and action_items.. Return exact ordered fields: title, summary, action_items.",
      "task_description": "Process input for objective: Summarize pasted text as JSON with title, summary and action_items.. Return exact ordered fields: title, summary, action_items.",
      "component": "LLM",
      "component_type": "LLM",
      "required_component": "LLM",
      "input": "Data from T1",
      "expected_output": "Structured title, summary, action_items payload",
      "inputs": [
        "prompt",
        "context"
      ],
      "outputs": [
        "response",
        "tokens"
      ],
      "dependencies": [
        "T1"
      ],
      "next_steps": [
        "T3"
      ],
      "branch_conditions": null,
      "execution_order": 2,
      "component_config_hints": {
        "model": "gemini-1.5-pro",
        "temperature": 0.2,
        "maxOutputTokens": 2048,
        "responseFormat": "json_object",
        "systemPrompt": "Process input for objective: Summarize pasted text as JSON with title, summary and action_items.. Return exact ordered fields: title, summary, action_items.",
        "instructions": "Process input for objective: Summarize pasted text as JSON with title, summary and action_items.. Return exact ordered fields: title, summary, action_items.",
        "requiredFields": [
          "title",
          "summary",
          "action_items"
        ]
      },
      "config": {
        "model": "gemini-1.5-pro",
        "temperature": 0.2,
        "maxOutputTokens": 2048,
        "responseFormat": "json_object",
        "systemPrompt": "Process input for objective: Summarize pasted text as JSON with title, summary and action_items.. Return exact ordered fields: title, summary, action_items.",
        "instructions": "Process input for objective: Summarize pasted text as JSON with title, summary and action_items.. Return exact ordered fields: title, summary, action_items.",
        "requiredFields": [
          "title",
          "summary",
          "action_items"
        ]
      },
      "requirement_ids": []
    },
    {
      "task_id": "T3",
      "id": "T3",
      "step_id": "T3",
      "task_name": "Deliver JSON Output",
      "title": "Deliver JSON Output",
      "description": "Format and emit final deliverable strictly in 'json' format.",
      "task_description": "Format and emit final deliverable strictly in 'json' format.",
      "component": "Output",
      "component_type": "Output",
      "required_component": "Output",
      "input": "Validated results from T2",
      "expected_output": "Final json deliverable with fields ['title', 'summary', 'action_items']",
      "inputs": [
        "input"
      ],
      "outputs": [],
      "dependencies": [
        "T2"
      ],
      "next_steps": [],
      "branch_conditions": null,
      "execution_order": 3,
      "component_config_hints": {
        "outputFormat": "json",
        "includeExecutionMetrics": true,
        "requiredFields": [
          "title",
          "summary",
          "action_items"
        ]
      },
      "config": {
        "outputFormat": "json",
        "includeExecutionMetrics": true,
        "requiredFields": [
          "title",
          "summary",
          "action_items"
        ]
      },
      "requirement_ids": []
    }
  ],
  "execution_plan": [
    {
      "task_id": "T1",
      "id": "T1",
      "step_id": "T1",
      "task_name": "Ingest Pasted Text",
      "title": "Ingest Pasted Text",
      "description": "Ingest user-provided source files, pasted text, or structured parameters.",
      "task_description": "Ingest user-provided source files, pasted text, or structured parameters.",
      "component": "Input",
      "component_type": "Input",
      "required_component": "Input",
      "input": "Pasted plain text payload",
      "expected_output": "Validated raw input reference or text payload",
      "inputs": [],
      "outputs": [
        "output"
      ],
      "dependencies": [],
      "next_steps": [
        "T2"
      ],
      "branch_conditions": null,
      "execution_order": 1,
      "component_config_hints": {
        "inputType": "text",
        "required": true
      },
      "config": {
        "inputType": "text",
        "required": true
      },
      "requirement_ids": []
    },
    {
      "task_id": "T2",
      "id": "T2",
      "step_id": "T2",
      "task_name": "Summarize & Structure JSON",
      "title": "Summarize & Structure JSON",
      "description": "Process input for objective: Summarize pasted text as JSON with title, summary and action_items.. Return exact ordered fields: title, summary, action_items.",
      "task_description": "Process input for objective: Summarize pasted text as JSON with title, summary and action_items.. Return exact ordered fields: title, summary, action_items.",
      "component": "LLM",
      "component_type": "LLM",
      "required_component": "LLM",
      "input": "Data from T1",
      "expected_output": "Structured title, summary, action_items payload",
      "inputs": [
        "prompt",
        "context"
      ],
      "outputs": [
        "response",
        "tokens"
      ],
      "dependencies": [
        "T1"
      ],
      "next_steps": [
        "T3"
      ],
      "branch_conditions": null,
      "execution_order": 2,
      "component_config_hints": {
        "model": "gemini-1.5-pro",
        "temperature": 0.2,
        "maxOutputTokens": 2048,
        "responseFormat": "json_object",
        "systemPrompt": "Process input for objective: Summarize pasted text as JSON with title, summary and action_items.. Return exact ordered fields: title, summary, action_items.",
        "instructions": "Process input for objective: Summarize pasted text as JSON with title, summary and action_items.. Return exact ordered fields: title, summary, action_items.",
        "requiredFields": [
          "title",
          "summary",
          "action_items"
        ]
      },
      "config": {
        "model": "gemini-1.5-pro",
        "temperature": 0.2,
        "maxOutputTokens": 2048,
        "responseFormat": "json_object",
        "systemPrompt": "Process input for objective: Summarize pasted text as JSON with title, summary and action_items.. Return exact ordered fields: title, summary, action_items.",
        "instructions": "Process input for objective: Summarize pasted text as JSON with title, summary and action_items.. Return exact ordered fields: title, summary, action_items.",
        "requiredFields": [
          "title",
          "summary",
          "action_items"
        ]
      },
      "requirement_ids": []
    },
    {
      "task_id": "T3",
      "id": "T3",
      "step_id": "T3",
      "task_name": "Deliver JSON Output",
      "title": "Deliver JSON Output",
      "description": "Format and emit final deliverable strictly in 'json' format.",
      "task_description": "Format and emit final deliverable strictly in 'json' format.",
      "component": "Output",
      "component_type": "Output",
      "required_component": "Output",
      "input": "Validated results from T2",
      "expected_output": "Final json deliverable with fields ['title', 'summary', 'action_items']",
      "inputs": [
        "input"
      ],
      "outputs": [],
      "dependencies": [
        "T2"
      ],
      "next_steps": [],
      "branch_conditions": null,
      "execution_order": 3,
      "component_config_hints": {
        "outputFormat": "json",
        "includeExecutionMetrics": true,
        "requiredFields": [
          "title",
          "summary",
          "action_items"
        ]
      },
      "config": {
        "outputFormat": "json",
        "includeExecutionMetrics": true,
        "requiredFields": [
          "title",
          "summary",
          "action_items"
        ]
      },
      "requirement_ids": []
    }
  ],
  "connections": [
    {
      "id": "conn_T1_T2",
      "source": "T1",
      "target": "T2",
      "source_handle": "output",
      "target_handle": "prompt",
      "condition": null
    },
    {
      "id": "conn_T2_T3",
      "source": "T2",
      "target": "T3",
      "source_handle": "response",
      "target_handle": "input",
      "condition": null
    }
  ],
  "required_components": [
    "Input",
    "LLM",
    "Output"
  ],
  "components": [
    "Input",
    "LLM",
    "Output"
  ],
  "clarification_questions": [],
  "acceptance_criteria": [
    {
      "id": "AC1",
      "criterion_id": "AC1",
      "requirement_id": "REQ-01",
      "criteria": "System must accept valid input payload for 'Summarize pasted text as JSON with title, summary and action'.",
      "assertion": "System must accept valid input payload for 'Summarize pasted text as JSON with title, summary and action'.",
      "description": "Input node validates non-empty required input.",
      "pass_condition": "Valid input payload accepted without validation errors.",
      "expected": {
        "type": "object"
      },
      "sample_input": {
        "text": "Sample input content requiring processing and summary."
      },
      "expected_type": "object",
      "required_fields": null,
      "expected_value": null,
      "operator": null,
      "min_value": null,
      "max_value": null,
      "min_length": 1,
      "max_length": null,
      "expected_branch": null,
      "expected_approval_state": null,
      "example_type": "positive"
    },
    {
      "id": "AC2",
      "criterion_id": "AC2",
      "requirement_id": "REQ-03",
      "criteria": "Output must be valid JSON containing exact ordered keys: title, summary, action_items.",
      "assertion": "Output must be valid JSON object containing required fields: title, summary, action_items.",
      "description": "Verifies strict JSON schema compliance with ordered fields ['title', 'summary', 'action_items'].",
      "pass_condition": "Parsed JSON object contains all required keys ['title', 'summary', 'action_items'].",
      "expected": {
        "type": "object",
        "required_fields": [
          "title",
          "summary",
          "action_items"
        ]
      },
      "sample_input": {
        "text": "Input text to extract title, summary, action_items"
      },
      "expected_type": "object",
      "required_fields": [
        "title",
        "summary",
        "action_items"
      ],
      "expected_value": null,
      "operator": null,
      "min_value": null,
      "max_value": null,
      "min_length": null,
      "max_length": null,
      "expected_branch": null,
      "expected_approval_state": null,
      "example_type": "positive"
    }
  ],
  "edge_cases": [
    {
      "scenario_id": "EC1",
      "description": "Missing or empty input payload",
      "input_condition": "Empty object {} or blank input text submitted",
      "expected_behavior": "Input component raises safe validation rejection error",
      "expected_result": "SAFE_REJECTION with clear missing-input explanation",
      "sample_input": {},
      "expected_outcome": "SAFE_REJECTION",
      "severity": "High"
    },
    {
      "scenario_id": "EC2",
      "description": "Upstream LLM provider timeout or rate limit",
      "input_condition": "Gemini returns HTTP 429 rate limit or request exceeds timeout budget",
      "expected_behavior": "Bounded retry within limit; deterministic fallback without spoofing Gemini",
      "expected_result": "Degraded or deterministic fallback status recorded cleanly",
      "sample_input": null,
      "expected_outcome": null,
      "severity": "Medium"
    }
  ],
  "test_scenarios": [
    {
      "test_id": "TS1",
      "requirement_id": "AC1",
      "test_description": "Verify safe rejection of empty or missing required input",
      "test_input": {},
      "expected_output": "Validation error indicating missing required input",
      "expected_status": "FAILURE",
      "expected_outcome": "SAFE_REJECTION",
      "pass_fail_condition": "Execution safely rejects empty input without crashing",
      "scenario_type": "negative",
      "assert_exact_output": null
    },
    {
      "test_id": "TS2",
      "requirement_id": "AC2",
      "test_description": "Verify JSON output preserves exact fields ['title', 'summary', 'action_items']",
      "test_input": {
        "text": "First quarterly meeting reviewed launch tasks and next action items."
      },
      "expected_output": {
        "title": "sample_title",
        "summary": "sample_summary",
        "action_items": "sample_action_items"
      },
      "expected_status": "SUCCESS",
      "expected_outcome": "SUCCESS",
      "pass_fail_condition": "Output is JSON object with exact keys ['title', 'summary', 'action_items']",
      "scenario_type": "positive",
      "assert_exact_output": null
    }
  ],
  "assumptions": [
    "Original natural-language request remains immutable across clarification turns.",
    "All workflow components adhere strictly to the 7 canonical M3 definitions.",
    "All external Tool components use capabilities registered in Member 4's tool registry.",
    "Automated verification is driven by Member 5 using typed criteria and scenarios."
  ],
  "confidence_score": 0.95,
  "architecture_summary": "Execution plan for 'Summarize pasted text as JSON with title, summary and action_items.' with 3 ordered steps utilizing canonical components: Input, LLM, Output.",
  "ai_provider": "deterministic_engine",
  "provider": "deterministic_engine",
  "model_used": null,
  "model": null,
  "source_mode": "deterministic_fallback",
  "provider_outcome": "missing_credentials",
  "transport_timeout": 30
}
```

---

## 5. Untouched `NEEDS_CLARIFICATION` Planner Response

- **Status:** `IMPLEMENTED AND VERIFIED`
- **Input Supplied to `RequirementAnalysisAgent().analyze(description=...)`:** `"Make a bot"`
- **Execution Engine Used:** Deterministic fallback engine (`"source_mode": "deterministic_fallback"`). Notice `status == "needs_clarification"`, `plan_state == "needs_clarification"`, `is_valid == false`, and draft `tasks`/`steps` remain populated for inspection while `next_steps` is `[]` and `connections` is `[]`.

```json
{
  "schema_version": "1.1.0",
  "contract_version": "1.1.0",
  "plan_id": "plan-189372ad418b",
  "baseline_id": "bl-189372ad418b4d12",
  "baseline_digest": "189372ad418b4d125980d0f21dc2856aabedd29dcc1c5d3476a567aeafdb04bd",
  "name": "Make a bot",
  "description": "Make a bot",
  "goal": "Make a bot",
  "version": "1.0.0",
  "project_objective": "Make a bot",
  "original_text": "Make a bot",
  "source_text_digest": "c4558aa7fc05a6d80fd06f4632119da51cff424707878587f25d35e25203d4f5",
  "clarification_fingerprint": "44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a",
  "clarification_answers": {},
  "status": "needs_clarification",
  "plan_state": "needs_clarification",
  "is_valid": false,
  "validation_errors": [],
  "corrective_actions": [
    "What is the primary input source or document type (e.g., pasted text, uploaded PDF/CSV, API payload)?",
    "What is the desired final output format (e.g., structured JSON with specific keys, markdown summary, or filtered CSV)?"
  ],
  "issues": [],
  "contradictions": [],
  "unsupported_capabilities": [],
  "required_approvals": [],
  "requirements": {
    "functional": [],
    "non_functional": [
      "Strict adherence to canonical workflow components"
    ],
    "inputs": [],
    "processing": [
      "Awaiting clarification to determine processing requirements"
    ],
    "outputs": [],
    "expected_outputs": [],
    "tools": [],
    "constraints": [
      "Requirements pending user clarification"
    ],
    "requirement_records": [],
    "typed_constraints": []
  },
  "tasks": [
    {
      "task_id": "T1",
      "id": "T1",
      "step_id": "T1",
      "task_name": "Upload Input Data",
      "title": "Upload Input Data",
      "description": "Ingest user-provided source files, pasted text, or structured parameters.",
      "task_description": "Ingest user-provided source files, pasted text, or structured parameters.",
      "component": "Input",
      "component_type": "Input",
      "required_component": "Input",
      "input": "",
      "expected_output": "Validated raw input reference or text payload",
      "inputs": [],
      "outputs": [
        "output"
      ],
      "dependencies": [],
      "next_steps": [],
      "branch_conditions": null,
      "execution_order": 1,
      "component_config_hints": {
        "inputType": "text",
        "required": true
      },
      "config": {
        "inputType": "text",
        "required": true
      },
      "requirement_ids": []
    },
    {
      "task_id": "T2",
      "id": "T2",
      "step_id": "T2",
      "task_name": "Analyze and Structure Data",
      "title": "Analyze and Structure Data",
      "description": "Process input for objective: Make a bot.",
      "task_description": "Process input for objective: Make a bot.",
      "component": "LLM",
      "component_type": "LLM",
      "required_component": "LLM",
      "input": "Data from T1",
      "expected_output": "Structured analysis payload",
      "inputs": [
        "prompt",
        "context"
      ],
      "outputs": [
        "response",
        "tokens"
      ],
      "dependencies": [
        "T1"
      ],
      "next_steps": [],
      "branch_conditions": null,
      "execution_order": 2,
      "component_config_hints": {
        "model": "gemini-1.5-pro",
        "temperature": 0.3,
        "maxOutputTokens": 2048,
        "responseFormat": "text",
        "systemPrompt": "Process input for objective: Make a bot.",
        "instructions": "Process input for objective: Make a bot."
      },
      "config": {
        "model": "gemini-1.5-pro",
        "temperature": 0.3,
        "maxOutputTokens": 2048,
        "responseFormat": "text",
        "systemPrompt": "Process input for objective: Make a bot.",
        "instructions": "Process input for objective: Make a bot."
      },
      "requirement_ids": []
    },
    {
      "task_id": "T3",
      "id": "T3",
      "step_id": "T3",
      "task_name": "Generate Final Output",
      "title": "Generate Final Output",
      "description": "Format and emit final deliverable strictly in 'markdown' format.",
      "task_description": "Format and emit final deliverable strictly in 'markdown' format.",
      "component": "Output",
      "component_type": "Output",
      "required_component": "Output",
      "input": "Validated results from T2",
      "expected_output": "Final markdown deliverable",
      "inputs": [
        "input"
      ],
      "outputs": [],
      "dependencies": [
        "T2"
      ],
      "next_steps": [],
      "branch_conditions": null,
      "execution_order": 3,
      "component_config_hints": {
        "outputFormat": "markdown",
        "includeExecutionMetrics": true
      },
      "config": {
        "outputFormat": "markdown",
        "includeExecutionMetrics": true
      },
      "requirement_ids": []
    }
  ],
  "steps": [
    {
      "task_id": "T1",
      "id": "T1",
      "step_id": "T1",
      "task_name": "Upload Input Data",
      "title": "Upload Input Data",
      "description": "Ingest user-provided source files, pasted text, or structured parameters.",
      "task_description": "Ingest user-provided source files, pasted text, or structured parameters.",
      "component": "Input",
      "component_type": "Input",
      "required_component": "Input",
      "input": "",
      "expected_output": "Validated raw input reference or text payload",
      "inputs": [],
      "outputs": [
        "output"
      ],
      "dependencies": [],
      "next_steps": [],
      "branch_conditions": null,
      "execution_order": 1,
      "component_config_hints": {
        "inputType": "text",
        "required": true
      },
      "config": {
        "inputType": "text",
        "required": true
      },
      "requirement_ids": []
    },
    {
      "task_id": "T2",
      "id": "T2",
      "step_id": "T2",
      "task_name": "Analyze and Structure Data",
      "title": "Analyze and Structure Data",
      "description": "Process input for objective: Make a bot.",
      "task_description": "Process input for objective: Make a bot.",
      "component": "LLM",
      "component_type": "LLM",
      "required_component": "LLM",
      "input": "Data from T1",
      "expected_output": "Structured analysis payload",
      "inputs": [
        "prompt",
        "context"
      ],
      "outputs": [
        "response",
        "tokens"
      ],
      "dependencies": [
        "T1"
      ],
      "next_steps": [],
      "branch_conditions": null,
      "execution_order": 2,
      "component_config_hints": {
        "model": "gemini-1.5-pro",
        "temperature": 0.3,
        "maxOutputTokens": 2048,
        "responseFormat": "text",
        "systemPrompt": "Process input for objective: Make a bot.",
        "instructions": "Process input for objective: Make a bot."
      },
      "config": {
        "model": "gemini-1.5-pro",
        "temperature": 0.3,
        "maxOutputTokens": 2048,
        "responseFormat": "text",
        "systemPrompt": "Process input for objective: Make a bot.",
        "instructions": "Process input for objective: Make a bot."
      },
      "requirement_ids": []
    },
    {
      "task_id": "T3",
      "id": "T3",
      "step_id": "T3",
      "task_name": "Generate Final Output",
      "title": "Generate Final Output",
      "description": "Format and emit final deliverable strictly in 'markdown' format.",
      "task_description": "Format and emit final deliverable strictly in 'markdown' format.",
      "component": "Output",
      "component_type": "Output",
      "required_component": "Output",
      "input": "Validated results from T2",
      "expected_output": "Final markdown deliverable",
      "inputs": [
        "input"
      ],
      "outputs": [],
      "dependencies": [
        "T2"
      ],
      "next_steps": [],
      "branch_conditions": null,
      "execution_order": 3,
      "component_config_hints": {
        "outputFormat": "markdown",
        "includeExecutionMetrics": true
      },
      "config": {
        "outputFormat": "markdown",
        "includeExecutionMetrics": true
      },
      "requirement_ids": []
    }
  ],
  "execution_plan": [
    {
      "task_id": "T1",
      "id": "T1",
      "step_id": "T1",
      "task_name": "Upload Input Data",
      "title": "Upload Input Data",
      "description": "Ingest user-provided source files, pasted text, or structured parameters.",
      "task_description": "Ingest user-provided source files, pasted text, or structured parameters.",
      "component": "Input",
      "component_type": "Input",
      "required_component": "Input",
      "input": "",
      "expected_output": "Validated raw input reference or text payload",
      "inputs": [],
      "outputs": [
        "output"
      ],
      "dependencies": [],
      "next_steps": [],
      "branch_conditions": null,
      "execution_order": 1,
      "component_config_hints": {
        "inputType": "text",
        "required": true
      },
      "config": {
        "inputType": "text",
        "required": true
      },
      "requirement_ids": []
    },
    {
      "task_id": "T2",
      "id": "T2",
      "step_id": "T2",
      "task_name": "Analyze and Structure Data",
      "title": "Analyze and Structure Data",
      "description": "Process input for objective: Make a bot.",
      "task_description": "Process input for objective: Make a bot.",
      "component": "LLM",
      "component_type": "LLM",
      "required_component": "LLM",
      "input": "Data from T1",
      "expected_output": "Structured analysis payload",
      "inputs": [
        "prompt",
        "context"
      ],
      "outputs": [
        "response",
        "tokens"
      ],
      "dependencies": [
        "T1"
      ],
      "next_steps": [],
      "branch_conditions": null,
      "execution_order": 2,
      "component_config_hints": {
        "model": "gemini-1.5-pro",
        "temperature": 0.3,
        "maxOutputTokens": 2048,
        "responseFormat": "text",
        "systemPrompt": "Process input for objective: Make a bot.",
        "instructions": "Process input for objective: Make a bot."
      },
      "config": {
        "model": "gemini-1.5-pro",
        "temperature": 0.3,
        "maxOutputTokens": 2048,
        "responseFormat": "text",
        "systemPrompt": "Process input for objective: Make a bot.",
        "instructions": "Process input for objective: Make a bot."
      },
      "requirement_ids": []
    },
    {
      "task_id": "T3",
      "id": "T3",
      "step_id": "T3",
      "task_name": "Generate Final Output",
      "title": "Generate Final Output",
      "description": "Format and emit final deliverable strictly in 'markdown' format.",
      "task_description": "Format and emit final deliverable strictly in 'markdown' format.",
      "component": "Output",
      "component_type": "Output",
      "required_component": "Output",
      "input": "Validated results from T2",
      "expected_output": "Final markdown deliverable",
      "inputs": [
        "input"
      ],
      "outputs": [],
      "dependencies": [
        "T2"
      ],
      "next_steps": [],
      "branch_conditions": null,
      "execution_order": 3,
      "component_config_hints": {
        "outputFormat": "markdown",
        "includeExecutionMetrics": true
      },
      "config": {
        "outputFormat": "markdown",
        "includeExecutionMetrics": true
      },
      "requirement_ids": []
    }
  ],
  "connections": [],
  "required_components": [
    "Input",
    "LLM",
    "Output"
  ],
  "components": [
    "Input",
    "LLM",
    "Output"
  ],
  "clarification_questions": [
    {
      "id": "Q1",
      "question": "What is the primary input source or document type (e.g., pasted text, uploaded PDF/CSV, API payload)?",
      "reason": "Clarification is needed to select appropriate document readers and input validation components without generating an unreliable plan.",
      "category": "input_source"
    },
    {
      "id": "Q2",
      "question": "What is the desired final output format (e.g., structured JSON with specific keys, markdown summary, or filtered CSV)?",
      "reason": "Clarification is needed to configure the terminal output sinks and formatting requirements.",
      "category": "output_format"
    }
  ],
  "acceptance_criteria": [],
  "edge_cases": [],
  "test_scenarios": [],
  "assumptions": [],
  "confidence_score": 0.55,
  "architecture_summary": null,
  "ai_provider": "deterministic_engine",
  "provider": "deterministic_engine",
  "model_used": null,
  "model": null,
  "source_mode": "deterministic_fallback",
  "provider_outcome": "missing_credentials",
  "transport_timeout": 30
}
```

---

## 6. Supported Schema Version

- **Status:** `PARTIALLY IMPLEMENTED`
- **Existence & Exact Values:**
  - `schema_version: str = Field(default="1.1.0")` defined in `backend/app/schemas/requirement_analysis.py` line 366 and populated in `output_node` (`"1.1.0"`).
  - `contract_version: str = Field(default="1.1.0")` defined at line 367.
  - `version: str = Field(default="1.0.0")` (initial workflow version) defined at line 374.
- **Validation Enforcement:** **NOT IMPLEMENTED.** Verified directly: `ExecutionPlanResponse(schema_version="99.0.0", ...)` instantiates without validation error (`schema_version` has no `Literal`, pattern regex, or `@field_validator`).
- **Version Compatibility / Negotiation:** **NOT IMPLEMENTED.** Neither Member 2 nor Member 3's `_adapt_execution_plan` implements multi-version migration or rejection based on `schema_version`.

---

## 7. Complete Task Structure

Every element in `tasks`, `steps`, and `execution_plan` is a `TaskDecompositionItem`. Top-level + per-task field matrix:

### Top-Level `ExecutionPlanResponse` Fields
| Aspect | Field Name | Data Type | Req/Opt | Actual Observed Example | M3 Adapter Consumable |
|---|---|---|---|---|---|
| Plan ID | `plan_id` | `Optional[str]` | Optional (`None`) | `"plan-7250e3dee4f2"` | Yes (`data.get("plan_id")`) |
| Baseline ID | `baseline_id` | `Optional[str]` | Optional (`None`) | `"bl-0e5ac8be107c6a62"` | Extra metadata (passed if forwarded) |
| Baseline Digest | `baseline_digest` | `Optional[str]` | Optional (`None`) | `"0e5ac8be107c..."` | No (M5/M6 integrity check) |
| Name / Desc / Goal | `name`, `description`, `goal`, `version` | `Optional[str]`, `str` | Optional / Default `"1.0.0"` | `"Summarize pasted text..."` | Yes (`_adapt_execution_plan`) |
| Plan Status | `status`, `plan_state`, `is_valid` | `Literal[...]`, `bool` | Default `"ready"`, `True` | `"ready"`, `"ready"`, `true` | **M3 must add explicit check** (not yet gated in M3) |
| Original Request | `original_text`, `source_text_digest` | `Optional[str]` | Optional (`None`) | `"Summarize pasted text..."` | Metadata |
| Objective | `project_objective` | `str` | **Required** | `"Summarize pasted text..."` | Via `name`/`goal` |
| Task Collections | `tasks`, `steps`, `execution_plan` | `List[TaskDecompositionItem]` | Default `[]` / `None` (synced) | `[T1, T2, T3]` | Yes (reads `tasks` or `steps`) |
| Connections | `connections` | `List[WorkflowConnectionSpec]` | Default `[]` | `[conn_T1_T2, conn_T2_T3]` | Available, though M3 rebuilds from `steps` |
| Component List | `required_components`, `components` | `List[str]` | Default `[]` (synced) | `["Input", "LLM", "Output"]` | Informational |
| Error Handling & Diagnostics | `validation_errors`, `corrective_actions`, `issues`, `contradictions`, `unsupported_capabilities` | `List[str]`, `List[ValidationIssueSpec]` | Default `[]` | `[]` (populated on invalid/conflict) | Should block M3 generation |
| Approvals | `required_approvals` | `List[str]` | Default `[]` | `["T4"]` (when Human Approval exists) | Informational |
| Clarifications | `clarification_questions`, `clarification_answers`, `clarification_fingerprint` | `List[...]`, `Dict[str,str]`, `str` | Default `[]` / `{}` | See Section 5 | Should block M3 if non-empty |
| Criteria & Testing | `acceptance_criteria`, `edge_cases`, `test_scenarios` | Typed lists | Default `[]` | `[AC1, AC2]`, `[EC1, EC2]`, `[TS1, TS2]` | Passed for M5/M6 |
| Subtasks | *N/A* | — | **NOT IMPLEMENTED** | Hierarchical nested `subtasks` do not exist | No |

### Per-Task `TaskDecompositionItem` Fields
| Aspect | Exact Field Name(s) | Data Type | Req/Opt | Example | M3 Adapter Consumable |
|---|---|---|---|---|---|
| Task ID | `task_id`, `id`, `step_id` | `str`, `Optional[str]` | `task_id` **Required** | `"T1"` | Yes (`s_id`) |
| Task Name / Title | `task_name`, `title` | `Optional[str]` | Optional | `"Ingest Pasted Text"` | Yes (`s_title`) |
| Task Description | `description`, `task_description` | `str` | Default `""` | `"Ingest user-provided..."` | Yes (`description`) |
| Component Type | `component`, `component_type`, `required_component` | `str` | `component` **Required** | `"LLM"` | Yes (`component_type`) |
| Text I/O Summary | `input`, `expected_output` | `str` | Default `""` | `"Data from T1"` | No (human summary) |
| Port Names | `inputs`, `outputs` | `List[str]` | Default `[]` (auto-filled) | `["prompt", "context"]`, `["response", "tokens"]` | Yes (`inputs`, `outputs` handles) |
| Dependencies | `dependencies` | `List[str]` | Default `[]` | `["T1"]` | Yes (`step.dependencies`) |
| Forward Links | `next_steps` | `List[str]` | Default `[]` | `["T2"]` | Yes (`step.next_steps`) |
| Conditional Routing | `branch_conditions` | `Optional[Dict[str, str]]` | Optional (`None`) | `{"true": "T5", "false": "T5"}` | Yes (`step.branch_conditions`) |
| Execution Ordering | `execution_order` | `int` (`>= 1`) | Default `1` | `1`, `2`, `3` | Implicit via list order |
| Config & Hints | `config`, `component_config_hints` | `Optional[Dict[str, Any]]` | Optional (synced) | `{"outputFormat": "json", ...}` | Yes — reads **`config`** (`_adapt_execution_plan` ignores `component_config_hints`!) |
| Req Links | `requirement_ids` | `List[str]` | Default `[]` | `[]` (partially populated) | Metadata |
| Explicit Data Mappings | *N/A* | — | **NOT IMPLEMENTED** | Field-level variable mapping objects do not exist | No (only handle names in `connections`) |

---

## 8. Dependencies and Execution Ordering

- **Representation (`IMPLEMENTED AND VERIFIED`):**
  1. `execution_order: int >= 1`: 1-based monotonic integer assigned sequentially in `planning_node` (`1, 2, ..., N`).
  2. `dependencies: List[str]`: Upstream prerequisite `task_id` list on each task (`T1: []`, `T2: ["T1"]`).
  3. `next_steps: List[str]`: Inverse forward adjacency list computed in `_enrich_next_steps_and_branches`.
  4. `connections: List[WorkflowConnectionSpec]`: Top-level directed edges `{"id": "conn_T1_T2", "source": "T1", "target": "T2", "source_handle": "output", "target_handle": "prompt", "condition": null}`.
- **DAG Validation Rules (`validate_workflow_plan`):** Rejects duplicate `task_id`, missing dependency targets, self-dependencies, cycles (DFS), `Input` having dependencies, or any task depending on `Output`.

---

## 9. Component Configuration Hints

- **Dual Field Sync (`IMPLEMENTED AND VERIFIED`):** Both `component_config_hints` and `config` exist on `TaskDecompositionItem` and are bi-directionally synchronized in `@model_validator(mode="after") sync_aliases` and `_enrich_next_steps_and_branches`.
- **Actual Emitted Shapes by Component (`_heuristic_task_decomposition`):**
  - `Input`: `{"inputType": "text" | "json" | "file_url", "required": True}` (weather also includes `"parameters": [...]`).
  - `Document Reader`: `{"supportedExtensions": [".csv"] | [".pdf"] | [".pdf", ".docx", ".txt"], "chunkSize": 1000, "chunkOverlap": 200, "extractTables": True}`.
  - `LLM`: `{"model": settings.GEMINI_DEFAULT_MODEL, "temperature": 0.2|0.3, "maxOutputTokens": 2048, "responseFormat": "json_object"|"text", "systemPrompt": ..., "instructions": ...}` + optional `"requiredFields"`, `"preservedReferences"`.
  - `Tool`: `{"toolName": "<registered_tool>", "timeoutSeconds": 30}` (`"method": "POST"` added for post-approval tools).
  - `Condition`: `{"operator": "<op>", "leftOperand": "<field>", "rightOperand": <val>, "true_target": "<tid>", "false_target": "<tid>"}`.
  - `Human Approval`: `{"promptMessage": ..., "timeoutMinutes": 1440, "defaultAction": "reject"}`.
  - `Output`: `{"outputFormat": "json"|"markdown"|"raw_text"|"file_download", "includeExecutionMetrics": True}` + optional `"requiredFields"`.
- **Note for Member 3:** When extra keys like `requiredFields` or `preservedReferences` are present in `step.config`, Member 3's `ComponentLibrary.validate_node_config` uses Pydantic's default `extra="ignore"`, so `validate_node_config` strips/ignores extra keys without raising validation errors.

---

## 10. Branch Conditions and Data Mappings

- **Branch Conditions (`IMPLEMENTED AND VERIFIED` for explicit rules; `PARTIALLY IMPLEMENTED` in `_build_connections_from_tasks`):**
  - Directly verified on `"Filter uploaded CSV rows where value > 120 and return the results."`:
    - `T4` (`Condition`): `branch_conditions={"true": "T5", "false": "T5"}`, `config={"operator": "greater_than", "leftOperand": "value", "rightOperand": 120, "true_target": "T5", "false_target": "T5"}`.
  - **Observed Quirk:** Because `_build_connections_from_tasks` iterates over `t["dependencies"]` and matches the first key in `src_task["branch_conditions"]`, `connections` contained only `conn_T4_T5_true` (`source_handle="true"`, `condition="true"`), omitting the `"false"` edge when both branches converge to `"T5"`. Member 3 `WorkflowGenerator.generate()` reads `step.branch_conditions` directly, so M3 still sees both `"true"` and `"false"` keys!
- **Explicit Data Mappings (`NOT IMPLEMENTED` as JSONPath/variable expressions):**
  - There is no structured `data_mappings` dictionary binding output JSON keys of step `Ti` to input fields of `Tj`. Instead, port wiring uses `CANONICAL_PORTS` (`inputs`/`outputs` arrays on steps + `source_handle`/`target_handle` in `connections`).

---

## 11. Original Requirements and Clarification Answers

| Concept | Actual Field Name(s) | Structure | Persistence / Immutability |
|---|---|---|---|
| **A. Original natural-language requirements** | `original_text`, `source_text_digest` | `Optional[str]` (`SHA-256` hex) | `IMPLEMENTED AND VERIFIED`: Captured in `requirement_input_node`, never overwritten by clarification answers, persisted in SQLite `requirement_baselines.original_text`. |
| **B. Extracted requirements** | `requirements` (`RequirementsBreakdown`) | `functional`, `non_functional`, `inputs`, `processing`, `outputs`, `expected_outputs`, `tools`, `constraints`, `requirement_records`, `typed_constraints` | `IMPLEMENTED AND VERIFIED`. |
| **C. Clarification questions** | `clarification_questions` | `List[ClarificationQuestion]` (`{id, question, reason, category}`) | `IMPLEMENTED AND VERIFIED` (`[]` when `status == "ready"`). |
| **D. User-approved clarification answers** | `clarification_answers`, `clarification_fingerprint` | `Dict[str, str]`, SHA-256 digest | `IMPLEMENTED AND VERIFIED` when supplied in `AnalysisRequest.clarification_answers`; normalized (`clean_answers`) and persisted in SQLite `requirement_baselines.clarification_answers` ONLY when `status == "ready" and is_valid` via `POST /api/v1/agents/analyze`. Unclarified intermediate turns are not persisted server-side. Note: there is no separate `"approved_by"` user metadata or approval timestamp on answers themselves. |
| **E. Updated requirements after clarification** | Combined during `requirement_analysis_node` via `_heuristic_requirement_analysis` & Gemini prompt + `clarification_answers` | Merged into `requirements`, `tasks`, `acceptance_criteria`, plus hashed into `baseline_digest` | `IMPLEMENTED AND VERIFIED` (`test_clarification_resolution_flow` & `test_original_request_immutable_across_clarifications`). |
| **F. Original preserved without overwrite?** | **YES** | Verified: submitting clarification answers updates `clarification_answers` and `requirements`, while `original_text` remains identical to the original prompt. |

---

## 12. Acceptance Criteria and Success Criteria

- **Status:** `IMPLEMENTED AND VERIFIED` (for `AcceptanceCriterion`, `EdgeCaseScenario`, `TestScenario`; `PARTIALLY IMPLEMENTED` for `"success_criteria"` naming)
- Note: There is **no** top-level field named `success_criteria`; instead, `ExecutionPlanResponse` defines:
  - `acceptance_criteria: List[AcceptanceCriterion]` — each item carries `id`, `criterion_id`, `requirement_id` (unique `REQ-*`), `criteria`, `assertion`, `description`, `pass_condition`, `expected` (structured dict `{type, required_fields, operator, value, min_value, max_value, branch, approval_state}`), plus typed M5 helper fields (`sample_input`, `expected_type`, `required_fields`, `operator`, `min_value`, `max_value`, `expected_branch`, `expected_approval_state`, `example_type`).
  - `edge_cases: List[EdgeCaseScenario]` — abnormal/boundary failure modes with `severity`.
  - `test_scenarios: List[TestScenario]` — positive/negative/edge cases with `requirement_id` linked 1-to-1 to `AC*`.

---

## 13. API Endpoint and Request Format

Inspected from `backend/app/main.py`, `backend/app/api/v1/router.py`, and `backend/app/api/v1/endpoints/agents.py`:

- **Primary Analysis Endpoint:**
  - **HTTP Method:** `POST`
  - **Exact Path:** `/api/v1/agents/analyze` (`API_V1_PREFIX="/api/v1"` + `prefix="/agents"` + `"/analyze"`). *(Note: `/api/workflows` and `/api/executions` have top-level `/api/...` aliases in `main.py`, whereas `agents` is mounted **only** at `/api/v1/agents/...`.)*
  - **Headers:** Standard `Content-Type: application/json` (no custom headers required).
  - **Authentication:** **None** (`NOT IMPLEMENTED` — no `Depends(get_current_user)` or Bearer token guard on `/api/v1/agents/*`).
  - **Request Pydantic Model:** `AnalysisRequest`:
    - Required fields: `description: str` (`min_length=3`)
    - Optional fields: `clarification_answers: Optional[Dict[str, str]] = {}`, `context: Optional[Dict[str, Any]] = {}`
  - **Response Pydantic Model:** `ExecutionPlanResponse`
  - **HTTP Status Codes & Error Formats:**
    - `200 OK`: Direct `ExecutionPlanResponse` JSON (used for `ready`, `needs_clarification`, and `invalid` plan states!).
    - `422 Unprocessable Entity`: Pydantic request validation failure (e.g. `len(description) < 3`), FastAPI standard `{"detail": [{"type": ..., "loc": ..., "msg": ...}]}`.
    - `400 Bad Request`: Whitespace-only `description` (>=3 spaces stripped `< 3`), `{"detail": "Description must contain at least 3 characters."}`.
    - `409 Conflict`: Immutable baseline mutation/digest conflict, `{"detail": "..."}`.
    - `500 Internal Server Error`: Unhandled internal exception, `{"detail": "Requirement analysis failed: ..."}`.
- **Supporting Endpoints on `/api/v1/agents`:**
  - `GET /api/v1/agents/catalog` (`200 OK`) — Component & M4 tool catalog.
  - `POST /api/v1/agents/baselines/bind` (`201 Created`, request `BaselineBindRequest`) — Bind `(workflow_id, revision_id)` to `baseline_id`.
  - `GET /api/v1/agents/baselines/{workflow_id}/{revision_id}` (`200 OK`, response `BaselineLookupResponse`) — Immutable baseline lookup.
  - `GET /api/v1/agents/baselines/{workflow_id}/{revision_id}/testing` (`200 OK`) — Member 5 `StructuredRequirementsInput` payload.

### Exact Request Example (`AnalysisRequest`)
```json
{
  "description": "Summarize pasted text as JSON with title, summary and action_items.",
  "clarification_answers": {},
  "context": {}
}
```

---

## 14. Direct Response vs Wrapper

- **Actual Implementation:** **A — Returned DIRECTLY as the response JSON (`ExecutionPlanResponse`)** — NOT wrapped inside `{"success": true, "data": {...}}`.
- Verified directly via `TestClient(app).post("/api/v1/agents/analyze", ...)` returning HTTP `200` with top-level keys `['schema_version', 'contract_version', 'plan_id', 'baseline_id', 'baseline_digest', 'name', 'description', 'goal', 'version', 'project_objective', ...]`.

---

## 15. Supported Components and Registered Tools

### Group 1 — Actually Registered and Implemented Components (M2 Validation + M3 `ComponentLibrary` on `origin/feat/member-3-workflow-generation`)
All 7 canonical components in `SUPPORTED_COMPONENTS_LIST`:
1. `Input` — Ports: `inputs=[]`, `outputs=["output"]` — Config: `inputType` (`text|json|file_url`), `required`, `defaultValue`, `placeholder`
2. `Document Reader` — Ports: `inputs=["filePath"]`, `outputs=["content", "metadata"]` — Config: `chunkSize` (`50..10000`), `chunkOverlap` (`0..<chunkSize`), `extractTables`, `supportedExtensions`
3. `LLM` — Ports: `inputs=["prompt", "context"]`, `outputs=["response", "tokens"]` — Config: `model`, `temperature` (`0.0..1.0`), `maxOutputTokens` (`1..8192`), `responseFormat` (`text|json_object`), `systemPrompt`, `instructions`
4. `Tool` — Ports: `inputs=["params"]`, `outputs=["result", "error"]` — Config: `toolName`, `method` (`GET|POST|PUT|DELETE`), `endpoint`, `timeoutSeconds` (`1..300`)
5. `Condition` — Ports: `inputs=["input"]`, `outputs=["true", "false"]` — Config: `operator` (`SUPPORTED_CONDITION_OPERATORS`), `leftOperand`, `rightOperand` (+ `true_target`/`false_target` hints)
6. `Human Approval` — Ports: `inputs=["payload"]`, `outputs=["approved", "rejected"]` — Config: `promptMessage`, `timeoutMinutes` (`1..1440`), `defaultAction` (`reject|escalate|proceed`)
7. `Output` — Ports: `inputs=["input"]`, `outputs=[]` — Config: `outputFormat` (`markdown|json|raw_text|file_download`), `includeExecutionMetrics`

### Registered Tools (`backend/app/services/tool_catalog.py` synced to Member 4 `PredefinedToolRegistry` on `origin/member-4`)
*(Note: M4's `backend/app/engine/tool_registry.py` is **not merged** onto branch `member-2`, so on `member-2` standalone, `tool_catalog.py` serves `M4_CANONICAL_TOOLS` matching M4's registered tools):*

| Tool Name | M4 Implementation Status | Description | Input Params / Outputs | Validation & Safety Rule |
|---|---|---|---|---|
| `calculator` | Implemented on `origin/member-4` (`PredefinedToolRegistry`) | Safe arithmetic expression evaluator without code execution | Hint param `expression` -> numeric result | Allowed pre-LLM (`protected_external=False`) |
| `text_formatter` | Implemented on `origin/member-4` | String transformations: upper, lower, title, strip, metrics | Hint param `text` -> formatted string | `protected_external=False` |
| `web_search` | Implemented on `origin/member-4` (DuckDuckGo API) | Live web search via DuckDuckGo Instant Answer API | Hint param `query` -> search snippets/URLs | `protected_external=False` |
| `json_parser` | Implemented on `origin/member-4` | Safe JSON parsing and serializing | Hint param `data` -> parsed dict/string | `protected_external=False` |
| `http_request` | Implemented on `origin/member-4` (with SSRF policy) | Safe external HTTP request dispatcher with SSRF protection | Hint params `endpoint`/`url`, `method` -> status/text | `protected_external=True` — **Requires dominating `Human Approval` before execution** |

### Group 2 — Registered but Partially Implemented on Branch `member-2`
- **`Tool` execution runtime (`backend/app/engine/`)**: M4's execution runtime files do not reside on `member-2`; `tool_catalog.py` provides metadata & validation parity until branches are merged.

### Group 3 — Mentioned in Legacy Artifacts / Explicit Rejections (NOT Implemented)
- `python_interpreter`, `custom` (still listed in legacy `shared/node_definitions.json` lines 142 and legacy tests, **NOT registered** in M4 `PredefinedToolRegistry`, strictly rejected by M2 `validate_workflow_plan`).
- `sql_executor`, `shell_exec`, `stripe_charge`, `send_sms`, `scientific_calculator` (explicitly trapped by M2 `_detect_tool_capabilities` -> triggers `needs_clarification` / `unsupported_capabilities`, never silently converted to `LLM`).

---

## 16. Automated Verification Results

All checks were executed non-destructively on commit `38ace92bafe335f134e51c2df09879bb71334061` with zero edits to source, shared schemas, or Member 3 files:

| Check | Command Run | Result |
|---|---|---|
| Full Backend Test Suite | `python -B -m pytest backend/tests -v -p no:cacheprovider` | **`69 passed in 10.82s`** (`exit code 0`) — covers Pydantic validation, READY & NEEDS_CLARIFICATION flows, strict DAG/port/branch/approval validation, Gemini boundary mocks, baseline SQLite persistence, and API endpoints (`test_agents.py`, `test_backend_database.py`, `test_brief2_03_04_05_regression.py`, `test_execution_and_repair.py`, `test_gemini_modern_boundary.py`, `test_health.py`, `test_requirement_analysis.py`, `test_strict_plan_validation.py`, `test_workflows.py`). |
| Live Schema & Dual Planner Execution | Scratch capture script executing `ExecutionPlanResponse.model_json_schema()`, `RequirementAnalysisAgent().analyze("Summarize pasted text as JSON...")`, and `RequirementAnalysisAgent().analyze("Make a bot")` | `exit code 0` — Pydantic `2.14.3`; `GEMINI_API_KEY_CONFIGURED=False` (fallback used); untouched `READY` (`is_valid=True`) and `NEEDS_CLARIFICATION` (`is_valid=False`, 2 questions) captured verbatim. |
| Live FastAPI `TestClient` Endpoint Check | Inline Python `TestClient(app)` check on `/api/v1/agents/analyze`, `/api/v1/agents/catalog`, `<3 char` payload, and `schema_version="99.0.0"` | `exit code 0` — Direct `200 OK` JSON response (no wrapper), `422` on `"a"`, `/catalog` returned 5 registered tools; confirmed `schema_version` has no runtime validator. |
| Multi-Constraint & Condition Serialization Check | Inline Python `RequirementAnalysisService` / `TestClient` check on CSV `value > 120` and Loan/Age prompts | `exit code 0` — Confirmed CSV `T4` `Condition` branch targets and identified `"under age 18"` NL regex gap (see Section 17). |
| GitHub Remote Synchronization Check | `git fetch origin`, `git rev-parse HEAD`, `git rev-parse origin/member-2`, `git status` | `exit code 0` — Clean working tree; local `HEAD` and `origin/member-2` both equal `38ace92bafe335f134e51c2df09879bb71334061`. |
| Live Remote Gemini Generation | `RequirementAnalysisAgent().analyze(...)` against remote Gemini endpoint | `BLOCKED` — No valid `GEMINI_API_KEY` configured in runtime environment. |
| Cross-Branch HTTP `/api/v1/workflows/generate` Integration | End-to-end HTTP POST from M2 -> M3 inside `member-2` | `BLOCKED` — M3 route lives on unmerged `origin/feat/member-3-workflow-generation`. |

---

## 17. Missing or Partially Implemented Features

Explicit accounting of gaps/quirks observed directly in source & execution:

1. **Live Gemini API Credentials in This Environment:** `BLOCKED` (`GEMINI_API_KEY` not configured; planner ran via deterministic engine). Note `.env` overrides `GEMINI_DEFAULT_MODEL` to `"gemini-1.5-pro"` even though `config.py` default is `"gemini-2.5-flash"`.
2. **`schema_version` & Compatibility Negotiation:** `PARTIALLY IMPLEMENTED` — `"1.1.0"` is emitted by default, but no validator checks allowed versions and no migration layer exists.
3. **Explicit `data_mappings` Field-Level Bindings:** `NOT IMPLEMENTED` — Only component handle/port strings (`inputs`, `outputs`, `source_handle`, `target_handle`) exist; no JSONPath/field transform mappings between tasks.
4. **Hierarchical Subtasks:** `NOT IMPLEMENTED` — Tasks are a flat ordered DAG list (`tasks` / `steps`).
5. **`success_criteria` Field Name:** `NOT IMPLEMENTED` under that exact key — Represented instead by `acceptance_criteria`, `edge_cases`, and `test_scenarios`.
6. **Per-Task `requirement_ids` Backlinks:** `PARTIALLY IMPLEMENTED` — Populated on Weather `T1`, empty `[]` on general heuristic tasks (`T1`..`T3` in Section 4).
7. **Condition `"false"` Edge in Top-Level `connections`:** `PARTIALLY IMPLEMENTED` — In `Filter uploaded CSV rows where value > 120`, `T4.branch_conditions` and `T4.config` contain both `"true": "T5"` and `"false": "T5"`, while `_build_connections_from_tasks` emits only `conn_T4_T5_true` in `connections`.
8. **Natural-Language Phrase `"reject applicants under age 18"`:** `PARTIALLY IMPLEMENTED` — Pattern matches `"under 18"` and `"age under 18"`, but missed `"under age 18"` when checking that exact phrase live (threshold remained empty in that run rather than emitting a Condition node).
9. **Legacy `PlannerAgent` & `shared/node_definitions.json` / `shared/execution_plan.schema.json`:** `PARTIALLY IMPLEMENTED` — `/api/v1/agents/plan` still serves legacy `DEFAULT_TEMPLATES`; `shared/node_definitions.json` still lists `python_interpreter`/`custom`; `shared/execution_plan.schema.json` requires 17 top-level keys whereas `ExecutionPlanResponse.model_json_schema()` only marks `project_objective` as strictly required without defaults.

---

## 18. Latest Published GitHub Commit SHA

- **Repository URL:** `https://github.com/vaishnavtt/Agent_build.git`
- **Active Local Branch:** `member-2`
- **Remote Tracking Branch:** `origin/member-2`
- **Current Local `HEAD` Commit SHA:** `38ace92bafe335f134e51c2df09879bb71334061`
- **Published `origin/member-2` Commit SHA:** `38ace92bafe335f134e51c2df09879bb71334061`
- **Synchronization Status:** `IMPLEMENTED AND VERIFIED` — `HEAD == origin/member-2`. Clean working tree prior to generating this handoff document (`MEMBER_2_EXECUTION_PLAN_CONTRACT_HANDOFF.md` is the sole new deliverable added for this request).

---

## 19. Member 3 Integration Instructions (`BRIEF-3-01`)

### Exact Rules for Member 3's Consumer Code
1. **API Endpoint to Call:** `POST /api/v1/agents/analyze` (or receive `ExecutionPlanResponse` JSON directly from the frontend Create Agent page when calling `POST /api/v1/workflows/generate`). **Do NOT call** `POST /api/v1/agents/plan`.
2. **Response Envelope:** Response is **direct JSON** (`ExecutionPlanResponse`), NOT wrapped in `{success, data}`.
3. **Gate Before Generating Workflow (`CRITICAL INCOMPATIBILITY`):**
   - Inspect `plan.status` (and `plan.plan_state`) and `plan.is_valid` **before** running `_adapt_execution_plan(plan)`!
   - If `status != "ready"` (`"needs_clarification"`, `"invalid"`, `"error"`) or `is_valid is False`, Member 3 **MUST reject workflow generation** (e.g., HTTP `422`) and surface `clarification_questions` / `validation_errors` / `contradictions` / `unsupported_capabilities` rather than converting draft `tasks` into a broken graph.
4. **Reading Steps & Tasks:** Read `plan["tasks"]` or `plan["steps"]` (both hold identical synchronized `TaskDecompositionItem` objects). Read step ID from `task_id` / `step_id` / `id`, title from `title` / `task_name`, and canonical component type strictly from `component_type` / `component` (`Input`, `Document Reader`, `LLM`, `Tool`, `Condition`, `Human Approval`, `Output`).
5. **Reading Node Config (`CRITICAL NOTE`):** Read `step["config"]` (synced with `step["component_config_hints"]` by M2). If your adapter receives an older M2 fixture lacking `step["config"]`, fall back to `step["component_config_hints"]`. Allow M3 Pydantic config models to ignore extra M2 metadata keys such as `requiredFields`, `preservedReferences`, `true_target`, `false_target`.
6. **Wiring Graph Edges & Conditional Branches:**
   - Primary truth for branching: `step["branch_conditions"]` (`{"true": "<target_task_id>", "false": "<target_task_id>"}`) on `Condition` nodes (and optional `{"approved": ..., "rejected": ...}` on `Human Approval`).
   - Primary truth for sequential/DAG edges: `step["dependencies"]` and `step["next_steps"]` (do **not** rely exclusively on top-level `plan["connections"]` when Condition branches converge to the same target task, per Section 10).
   - Port handles: use `step["inputs"]` and `step["outputs"]` matching `CANONICAL_PORTS`.
7. **Baseline Traceability Preservation:** Forward `plan["baseline_id"]`, `plan["baseline_digest"]`, and `plan["plan_id"]` so Member 1 / Member 3 can call `POST /api/v1/agents/baselines/bind` once a workflow revision is saved.

---

## 20. Proposed Final Interface Agreement (Await Dual Approval Before Editing Shared Schemas)

The following alignment items should be reviewed and explicitly approved by both Member 2 and Member 3 (plus M4/M5/M6 where noted) before touching `shared/` schemas or cross-member code:

1. **Ready-State Guard in M3:** `POST /api/v1/workflows/generate` validates `status == "ready" and is_valid is True` and returns HTTP `422` on `"needs_clarification"` / `"invalid"` plans.
2. **Version Enforcement (`schema_version: "1.1.0"`):** Both M2 and M3 enforce supported `schema_version` (`1.x`) explicitly rather than accepting arbitrary strings.
3. **Shared Registry Cleanup:** Deprecate/remove `python_interpreter`, `custom`, and add `calculator`, `text_formatter`, `json_parser`, `gemini-2.5-flash`, `gemini-2.5-pro` to `shared/node_definitions.json`, and reconcile `shared/execution_plan.schema.json` `required` fields with `ExecutionPlanResponse.model_json_schema()`.
4. **Condition Convergent Branch Wiring:** M2 keeps `branch_conditions` populated cleanly AND fixes `_build_connections_from_tasks` to emit both `"true"` and `"false"` edges cleanly; M3 deduplicates `(source, target, sourceHandle)` edges in `WorkflowGenerator`.
5. **Dual Fallback for Config & Criteria:** M3 checks `config` then `component_config_hints`; M2 populates `requirement_ids` across all heuristic task builders consistently.

### Copy-Paste Coordination Message for Member 3

> **Handoff to Member 3 (`BRIEF-3-01`) — Verified Member 2 Execution-Plan Contract (`member-2` @ `38ace92bafe335f134e51c2df09879bb71334061`)**
>
> Here are the exact verified details from the published Member 2 backend so you can wire `BRIEF-3-01` safely:
> - **Endpoint & Wrapper:** Call `POST /api/v1/agents/analyze` with `{"description": "...", "clarification_answers": {}, "context": {}}`. The response is the **direct** `ExecutionPlanResponse` JSON (no `{success, data}` wrapper). Do **not** call `/api/v1/agents/plan` (legacy templates only).
> - **Gate First (`Important`):** Always check `plan["status"] == "ready"` and `plan["is_valid"] is True` before calling `WorkflowGenerator.generate()`. When `status == "needs_clarification"`, M2 returns draft `tasks` for preview alongside `is_valid: false` and `clarification_questions` — reject generating an executable graph from those drafts.
> - **Tasks & Config:** Read `plan["tasks"]` or `plan["steps"]` (identical synced `TaskDecompositionItem[]`). Every item provides `task_id`/`id`/`step_id`, `title`/`task_name`, canonical `component_type`/`component`, `inputs`/`outputs`, `dependencies`, `next_steps`, `branch_conditions`, and **`config`** (bi-directionally synced with `component_config_hints`). Note `Output.config.outputFormat` strictly uses `"markdown" | "json" | "raw_text" | "file_download"`.
> - **Tools & Branches:** Registered tools match M4's 5 tools (`calculator`, `text_formatter`, `web_search`, `json_parser`, `http_request`). For `Condition` nodes, read `step["branch_conditions"]` (`{"true": tid, "false": tid}`) directly rather than relying solely on `connections`, because convergent branches share a target in `connections`.
> - **Proposed Agreement Needed:** Before modifying `shared/execution_plan.schema.json` or `shared/node_definitions.json`, please review Section 20 of `docs/MEMBER_2_EXECUTION_PLAN_CONTRACT_HANDOFF.md` and confirm: (1) adding the `status == "ready" && is_valid` gate in `/workflows/generate`, (2) `schema_version: "1.1.0"` enforcement, and (3) syncing `shared/node_definitions.json` to M4's 5 tools and Gemini 2.5 models.

---

## 21. Addendum — Planner Corrections & Member 3 Integration Verification (`2026-12-09`)

- **Audited Base Commits:** `ed7d205c804e6d8ae0cef02599618453b27c0c3b`, `c15769eacbcd6fe88cc1e884d163b1eb32891955` (`member-2`)
- **Verified Member 3 Consumer:** `origin/feat/member-3-workflow-generation` @ `16ef5d09b3f442c57387f40a0e835bcc89346c91`
- **Evidence Artifacts:** [`evidence/member-2/`](../evidence/member-2/) (`corrected_ready_echo.json`, `contradictory_response.json`, `needs_clarification_response.json`, `request_payloads.json`, `verification_results.md`, `published_commit.txt`)

### Summary of Producer Fixes Verified

1. **Simple / Explicit Echo (`corrected_ready_echo.json`):**
   - Prompt `"Build an echo workflow for pasted text in raw_text format with no Document Reader, no LLM, no tools, no Human Approval, and no external effects."` returns HTTP `200`, `schema_version = "1.1.0"`, `status = plan_state = "ready"`, `is_valid = true`, strictly `2` tasks (`T1` `Input` `["REQ-01"]`, `T2` `Output` with `outputFormat: "raw_text"` `["REQ-02"]`), and `1` named connection (`id: "conn_T1_T2"`, `source: "T1"`, `target: "T2"`, `source_handle: "output"`, `target_handle: "input"`, `condition: null`). Explicit exclusions (`document_reader`, `human_approval`, `llm`, `tools`) are preserved in `requirements.constraints` and `requirements.typed_constraints` (`CON-02` `restriction`) and structurally enforced in `validate_workflow_plan`.
2. **Contradictory & Ambiguous Gating (`contradictory_response.json`, `needs_clarification_response.json`):**
   - Contradictory requirements (`"Echo user text without LLM and also use LLM to summarize it."`) and underspecified requests (`"Make a bot"`) both return HTTP `200`, `schema_version = "1.1.0"`, `status = plan_state = "needs_clarification"`, `is_valid = false`, empty `tasks`/`steps`/`execution_plan`/`connections` (`[]`), and actionable `contradictions`/`validation_errors`/`corrective_actions`/`clarification_questions`.
3. **Contract `1.1.0` & Regression Verification:**
   - All three raw HTTP captures validate cleanly against `shared/execution_plan.schema.json` via `jsonschema` with zero missing contract fields.
   - Backend suite: `python -B -m pytest backend/tests -v -p no:cacheprovider` -> **`73 passed in 6.81s`**.
   - Frontend handoff suite: `node --experimental-strip-types --test tests/handoff.test.mjs` -> **`5/5 passed`**.
4. **Member 3 Generator Integration (`16ef5d0`):**
   - `member2_ingress.validate_official_plan` + `read_official_connections` accepts Test A (`output -> input`) and rejects Test B & Test C (`ValueError: Member 2 plan is not ready under contract 1.1.0.`).
   - Public `POST /api/v1/workflows/generate` returns HTTP `201` on Echo (2 nodes: `node_T1`, `node_T2` with `outputFormat: "raw_text"`; 1 edge: `edge_1_node_T1_node_T2` preserving `sourceHandle="output"`, `targetHandle="input"`, `condition=None`; `WorkflowValidator.validate` -> `(True, [])`) and HTTP `422` on both Contradictory and Needs-Clarification with zero database rows written.
   - **Remaining Cross-Team Blockers:** (a) Member 3's `member2_ingress.validate_official_plan` is standalone on `16ef5d0` and awaits binding directly inside `POST /api/v1/workflows/generate`; (b) `WorkflowGenerator` mints `edge_1_node_T1_node_T2` rather than `conn_T1_T2`; (c) Live Gemini API calls remain unexecuted without `GEMINI_API_KEY`; (d) Schema `1.1.0` has no top-level `explicit_exclusions` key (exclusions live in `requirements.constraints` & `requirements.typed_constraints`).

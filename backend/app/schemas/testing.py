from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.validation import ValidationIssueDetail

TestCategory = Literal["normal", "invalid", "edge", "boundary", "conditional", "approval"]
TestStatus = Literal["NOT_RUN"]
ExpectedOutcome = Literal["SUCCESS", "SAFE_REJECTION", "WAITING_FOR_APPROVAL", "UNVERIFIABLE_SEMANTIC"]


class TypedOutputAssertion(BaseModel):
    """Deterministic machine-checkable assertion on workflow execution output or state."""

    assertion_type: Literal[
        "execution_status",
        "output_type",
        "required_fields",
        "exact_value",
        "numeric_range",
        "length_range",
        "conditional_branch",
        "approval_state",
        "safe_rejection",
    ]
    target_field: Optional[str] = None
    expected_value: Optional[Any] = None
    min_value: Optional[float] = None
    max_value: Optional[float] = None
    required_fields: List[str] = Field(default_factory=list)
    expected_type: Optional[str] = None
    expected_branch: Optional[str] = None
    expected_approval_state: Optional[Literal["APPROVED", "REJECTED", "WAITING_FOR_APPROVAL"]] = None

    @model_validator(mode="after")
    def validate_assertion_integrity(self) -> "TypedOutputAssertion":
        atype = self.assertion_type
        if atype == "output_type" and (not self.expected_type or not self.expected_type.strip()):
            raise ValueError("'output_type' assertion requires a non-empty 'expected_type'.")
        if atype == "required_fields" and not self.required_fields:
            raise ValueError("'required_fields' assertion requires at least one field in 'required_fields'.")
        if atype == "exact_value" and self.expected_value is None:
            raise ValueError("'exact_value' assertion requires 'expected_value' to be set.")
        if atype in ("numeric_range", "length_range"):
            if self.min_value is None and self.max_value is None:
                raise ValueError(f"'{atype}' assertion requires at least one of 'min_value' or 'max_value'.")
            if self.min_value is not None and self.max_value is not None and self.min_value > self.max_value:
                raise ValueError(f"'{atype}' assertion has invalid range: min_value ({self.min_value}) > max_value ({self.max_value}).")
            if atype == "length_range":
                if (self.min_value is not None and self.min_value < 0) or (self.max_value is not None and self.max_value < 0):
                    raise ValueError("'length_range' assertion bounds must be non-negative.")
        if atype == "conditional_branch" and (not self.expected_branch or not self.expected_branch.strip()):
            raise ValueError("'conditional_branch' assertion requires a non-empty 'expected_branch'.")
        if atype == "approval_state" and self.expected_approval_state is None:
            raise ValueError("'approval_state' assertion requires 'expected_approval_state'.")
        if atype == "safe_rejection" and isinstance(self.expected_value, str) and self.expected_value.strip().upper() == "SUCCESS":
            raise ValueError("'safe_rejection' assertion cannot expect 'SUCCESS'.")
        return self


class StructuredAcceptanceCriterionInput(BaseModel):
    """Adapter schema matching Member 2's AcceptanceCriterion contract."""

    id: str = Field(..., description="Unique criterion identifier e.g. AC1, AC2")
    requirement_id: Optional[str] = Field(default=None, description="Linked requirement ID e.g. REQ-1")
    criteria: str = Field(..., description="Specific verifiable rule or condition to satisfy")
    description: Optional[str] = Field(default="")
    pass_condition: Optional[str] = Field(default=None)
    # Optional typed expectation hints when provided by caller/plan
    sample_input: Optional[Dict[str, Any]] = None
    expected_type: Optional[str] = None
    required_fields: Optional[List[str]] = None
    expected_value: Optional[Any] = None
    min_value: Optional[float] = None
    max_value: Optional[float] = None
    min_length: Optional[int] = None
    max_length: Optional[int] = None
    expected_branch: Optional[str] = None
    expected_approval_state: Optional[Literal["APPROVED", "REJECTED", "WAITING_FOR_APPROVAL"]] = None


class StructuredEdgeCaseInput(BaseModel):
    """Adapter schema matching Member 2's EdgeCaseScenario contract."""

    scenario_id: str = Field(..., description="Unique scenario ID e.g. EC1, EC2")
    description: str = Field(...)
    input_condition: str = Field(...)
    sample_input: Optional[Dict[str, Any]] = None
    expected_outcome: Optional[ExpectedOutcome] = None
    # Fields from EdgeCaseScenario preserved for M5 deterministic verification
    expected_behavior: Optional[str] = Field(
        default=None,
        description="Expected system handling (e.g. graceful error, fallback, human alert)",
    )
    expected_result: Optional[str] = Field(
        default=None,
        description="Expected outcome or error response from EdgeCaseScenario",
    )
    severity: Optional[Literal["Low", "Medium", "High", "Critical"]] = Field(
        default=None,
        description="Severity level of the edge case impact",
    )


class StructuredTestScenarioInput(BaseModel):
    """Adapter schema matching Member 2's TestScenario contract."""

    test_id: str = Field(..., description="Unique test scenario ID e.g. TS1, TS2")
    requirement_id: Optional[str] = Field(default=None, description="Linked requirement or criterion ID")
    test_description: str = Field(...)
    test_input: Any = Field(default="")
    expected_output: Any = Field(default="")
    expected_status: str = Field(default="SUCCESS")
    pass_fail_condition: str = Field(...)
    scenario_type: Literal["positive", "negative", "edge_case"] = Field(default="positive")
    assert_exact_output: Optional[bool] = Field(
        default=None,
        description="When True, expected_output is treated as a mandatory exact-value assertion rather than illustrative.",
    )
    # Field from TestScenario preserved for M5 deterministic verification
    expected_outcome: Optional[ExpectedOutcome] = Field(
        default=None,
        description="Typed expected execution outcome from TestScenario",
    )


class StructuredRequirementsInput(BaseModel):
    """Adapter contract consuming Member 2's ExecutionPlanResponse fields without cross-branch imports."""

    project_objective: Optional[str] = None
    acceptance_criteria: List[StructuredAcceptanceCriterionInput] = Field(default_factory=list)
    edge_cases: List[StructuredEdgeCaseInput] = Field(default_factory=list)
    test_scenarios: List[StructuredTestScenarioInput] = Field(default_factory=list)
    requirements: Optional[Dict[str, Any]] = None


class TestCaseSchema(BaseModel):
    """Structured representation of a single generated workflow test case."""

    test_case_id: str = Field(..., description="Unique identifier for the test case")
    name: str = Field(..., description="Short descriptive name of the test case")
    description: str = Field(..., description="Detailed explanation of what this test verifies")
    category: TestCategory = Field(..., description="Test category")
    sample_input: Dict[str, Any] = Field(
        ..., description="Sample input payload structured for the workflow's Input node"
    )
    expected_behavior: str = Field(
        ..., description="Expected workflow behavior or outcome for this input"
    )
    status: TestStatus = Field(
        default="NOT_RUN",
        description="Execution status (always NOT_RUN upon generation)",
    )
    criterion_id: Optional[str] = Field(
        default=None, description="Original AcceptanceCriterion ID when generated from structured requirements"
    )
    requirement_id: Optional[str] = Field(
        default=None, description="Linked requirement ID (e.g., REQ-1)"
    )
    source_scenario_id: Optional[str] = Field(
        default=None, description="Original TestScenario or EdgeCaseScenario ID"
    )
    generation_source: Literal["structured_requirement", "heuristic_fallback"] = Field(
        default="heuristic_fallback",
        description="Whether this test came from structured requirements or heuristic fallback",
    )
    expected_outcome: ExpectedOutcome = Field(
        default="SUCCESS",
        description="Typed expected execution outcome",
    )
    typed_assertions: List[TypedOutputAssertion] = Field(
        default_factory=list,
        description="Deterministic typed assertions to evaluate against actual execution output",
    )
    deterministic_verifiable: bool = Field(
        default=True,
        description="False when the criterion is semantic-only and cannot be verified deterministically",
    )
    verification_limitation: Optional[str] = Field(
        default=None,
        description="Explicit explanation when deterministic verification is not possible",
    )

    @model_validator(mode="after")
    def validate_outcome_consistency(self) -> "TestCaseSchema":
        has_safe_rejection = any(a.assertion_type == "safe_rejection" for a in self.typed_assertions)
        has_exec_success = any(
            a.assertion_type == "execution_status" and a.expected_value == "SUCCESS"
            for a in self.typed_assertions
        )
        if self.expected_outcome == "SUCCESS" and has_safe_rejection:
            raise ValueError("Contradictory test case: expected_outcome='SUCCESS' with 'safe_rejection' assertion.")
        if self.expected_outcome == "SAFE_REJECTION" and has_exec_success:
            raise ValueError("Contradictory test case: expected_outcome='SAFE_REJECTION' with 'execution_status=SUCCESS'.")
        return self


class TestGenerationRequest(BaseModel):
    """Optional request body for automated test case generation."""

    requirement: Optional[str] = Field(
        default=None,
        description="Optional override for the original user requirement (defaults to workflow.description)",
    )
    categories: Optional[List[TestCategory]] = Field(
        default=None,
        description="Optional subset of test categories to generate",
    )
    structured_requirements: Optional[StructuredRequirementsInput] = Field(
        default=None,
        description="Optional caller-provided structured requirements matching Member 2's ExecutionPlanResponse",
    )

    model_config = ConfigDict(json_schema_extra={"example": {}})


class TestGenerationResponse(BaseModel):
    """Response returned by POST /api/v1/workflows/{workflow_id}/tests/generate."""

    workflow_id: str
    workflow_name: str
    requirement_used: str
    requirement_source: Literal["caller_provided_structured", "heuristic_fallback"] = "heuristic_fallback"
    authoritative_requirement_binding: bool = Field(
        default=False,
        description="False until Member 2 persists structured requirements on the server workflow model",
    )
    criterion_ids_covered: List[str] = Field(default_factory=list)
    partially_verifiable_criterion_ids: List[str] = Field(default_factory=list)
    unverifiable_criterion_ids: List[str] = Field(default_factory=list)
    executed_verified_criterion_ids: List[str] = Field(
        default_factory=list,
        description="Always empty at generation time until genuine execution evidence is recorded.",
    )
    ambiguous_reference_ids: List[str] = Field(default_factory=list)
    unknown_reference_ids: List[str] = Field(default_factory=list)
    reference_warnings: List[str] = Field(default_factory=list)
    input_type_detected: str
    input_required: bool
    validation_passed: bool
    validation_readiness_score: int = Field(..., ge=0, le=100)
    validation_warnings: List[ValidationIssueDetail] = Field(default_factory=list)
    total_tests: int = Field(..., ge=0)
    test_cases: List[TestCaseSchema] = Field(default_factory=list)
    note: str = Field(
        default="Test cases generated with status NOT_RUN. Execution requires Member 4's execution engine."
    )

"""Execution contracts for Member 5 generated workflow tests.

These responses keep a generated test definition separate from its runtime
outcome: TestCaseSchema remains NOT_RUN at generation time, while this module
records only evidence returned by an approved executor.
"""
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.reliability import AssertionEvaluationResult
from app.schemas.testing import StructuredRequirementsInput, TestCaseSchema, TypedOutputAssertion


GeneratedTestStatus = Literal["PASSED", "FAILED", "BLOCKED"]


class GeneratedTestRunRequest(BaseModel):
    """Controlled request for executing deterministically generated tests."""

    requirement: Optional[str] = None
    structured_requirements: Optional[StructuredRequirementsInput] = None
    test_case_ids: Optional[List[str]] = Field(default=None, max_length=50)
    max_tests: int = Field(default=20, ge=1, le=50)
    timeout_seconds: float = Field(default=10.0, gt=0.1, le=60.0)

    model_config = ConfigDict(extra="forbid", json_schema_extra={"example": {}})


class GeneratedTestExecutionResult(BaseModel):
    """Evidence for one generated test case; no caller-supplied status is accepted."""

    test_case_id: str
    criterion_id: Optional[str] = None
    requirement_id: Optional[str] = None
    source_scenario_id: Optional[str] = None
    sample_input: Dict[str, Any]
    typed_assertions: List[TypedOutputAssertion] = Field(default_factory=list)
    deterministic_verifiable: bool
    verification_limitation: Optional[str] = None
    status: GeneratedTestStatus
    passed: Optional[bool] = None
    assertion_results: List[AssertionEvaluationResult] = Field(default_factory=list)
    actual_output: Optional[Dict[str, Any]] = None
    actual_status: Optional[str] = None
    execution_id: Optional[str] = None
    workflow_snapshot_id: Optional[str] = None
    duration_ms: Optional[float] = None
    error_message: Optional[str] = None
    error_code: Optional[str] = None
    blocked_reason: Optional[str] = None
    evidence_source: Literal["member4_engine", "injected_fixture", "none"] = "none"


class GeneratedTestRunResponse(BaseModel):
    workflow_id: str
    workflow_name: str
    generated_at: datetime
    execution_mode: Literal["member4_engine", "injected_fixture", "unavailable"]
    total_tests: int = Field(..., ge=0)
    executed_tests: int = Field(..., ge=0)
    passed_tests: int = Field(..., ge=0)
    failed_tests: int = Field(..., ge=0)
    blocked_tests: int = Field(..., ge=0)
    test_cases: List[TestCaseSchema] = Field(default_factory=list)
    results: List[GeneratedTestExecutionResult] = Field(default_factory=list)
    summary: str

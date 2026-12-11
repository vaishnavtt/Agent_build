from abc import ABC, abstractmethod
import hashlib
import json
import math
from dataclasses import dataclass
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field

from app.schemas.testing import TypedOutputAssertion


class ExecutionResult(BaseModel):
    """Structured execution contract returned by Member 4's workflow execution engine."""

    status: Literal["COMPLETED", "FAILED", "TIMEOUT", "SAFE_REJECTION", "HUMAN_APPROVAL_PAUSED"]
    output_data: Optional[Dict[str, Any]] = None
    execution_trace: list = Field(default_factory=list)
    error: Optional[str] = None
    error_code: Optional[str] = None
    execution_id: Optional[str] = None
    snapshot_id: Optional[str] = None
    duration_ms: Optional[float] = None
    case_id: Optional[str] = None
    definition_digest: Optional[str] = None
    is_provider_failure: bool = False
    is_timeout: bool = False
    approval_paused: bool = False
    # Only an engine-produced approval event can establish APPROVED or
    # REJECTED.  It is intentionally optional: absence is non-passing evidence.
    approval_state: Optional[Literal["APPROVED", "REJECTED", "WAITING_FOR_APPROVAL"]] = None
    evidence_source: Literal["member4_engine", "injected_fixture", "none"] = "none"


class ExecutorUnavailableError(Exception):
    """Raised when the execution engine is not available on the local branch."""


@dataclass(frozen=True)
class ExecutionEvidenceExpectation:
    """Internal-only evidence binding for one selected deterministic definition."""

    case_id: str
    definition_digest: str
    expected_snapshot_id: Optional[str]
    typed_assertions: List[TypedOutputAssertion]


def validate_execution_evidence(
    result: ExecutionResult,
    expectation: ExecutionEvidenceExpectation,
) -> Optional[str]:
    """Return a fail-closed reason when execution evidence cannot support evaluation.

    This establishes local controlled-boundary integrity only.  An execution ID
    and snapshot value are not treated as proof of M1 persistence or M4
    authority; those contracts remain required for integrated evidence.
    """
    if result.evidence_source == "none":
        return "No controlled execution evidence was returned."
    if not expectation.expected_snapshot_id:
        return "Expected immutable workflow snapshot identity is unavailable."
    if not isinstance(result.execution_id, str) or not result.execution_id.strip():
        return "Execution evidence is missing a non-empty execution ID."
    if result.snapshot_id != expectation.expected_snapshot_id:
        return "Execution evidence snapshot identity does not match the selected workflow snapshot."
    if result.case_id != expectation.case_id:
        return "Execution evidence is not associated with the selected test case."
    if result.definition_digest != expectation.definition_digest:
        return "Execution evidence definition digest does not match the selected input/assertions."
    if not isinstance(result.duration_ms, (int, float)) or isinstance(result.duration_ms, bool):
        return "Execution evidence is missing a measured duration."
    if not math.isfinite(float(result.duration_ms)) or result.duration_ms < 0:
        return "Execution evidence duration must be finite and non-negative."
    if result.status == "COMPLETED" and result.output_data is None:
        return "Completed execution returned no actual output evidence."
    if result.status in ("FAILED", "SAFE_REJECTION") and result.output_data is None and not result.error:
        return "Terminal failure/rejection returned neither actual output nor error evidence."
    return None


class IWorkflowExecutor(ABC):
    """Abstract adapter decoupling Member 5's Reliability Lab from Member 4's execution engine."""

    @abstractmethod
    async def execute(
        self,
        workflow_id: str,
        input_payload: Dict[str, Any],
        expectation: Optional[ExecutionEvidenceExpectation] = None,
    ) -> ExecutionResult:
        """Execute a workflow with the given input payload and return structured results."""
        raise NotImplementedError


class Member4EngineAdapter(IWorkflowExecutor):
    """Adapter for Member 4's WorkflowExecutionEngine.

    The adapter imports Member 4's engine lazily so this branch remains importable before
    their implementation is merged.  It also refuses to invoke an engine that has not
    explicitly declared a side-effect-safe candidate execution capability: reliability
    tests must never become an implicit way to call providers or tools.
    """

    def __init__(
        self,
        workflow_snapshot: Optional[Dict[str, Any]] = None,
        engine: Optional[Any] = None,
    ) -> None:
        self._workflow_snapshot = workflow_snapshot
        self._engine = engine
        self._unavailable_reason: Optional[str] = None

        if self._engine is None:
            try:
                from app.engine.runner import execution_engine  # type: ignore[import-not-found]
                self._engine = execution_engine
            except ImportError:
                self._unavailable_reason = (
                    "Member 4 execution engine is not available on the local member-5 branch."
                )

        if self._engine is not None and not getattr(
            self._engine, "supports_safe_candidate_execution", False
        ):
            self._unavailable_reason = (
                "Member 4 execution engine does not advertise side-effect-safe candidate execution; "
                "Reliability Lab will not invoke providers or tools without that guarantee."
            )

    @property
    def is_available(self) -> bool:
        return self._engine is not None and self._unavailable_reason is None

    @staticmethod
    def _snapshot_id(snapshot: Dict[str, Any]) -> str:
        canonical = json.dumps(snapshot, sort_keys=True, default=str, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def _status_value(raw_status: Any) -> str:
        return str(getattr(raw_status, "value", raw_status))

    def _unavailable(self, message: Optional[str] = None) -> ExecutionResult:
        return ExecutionResult(
            status="FAILED",
            error=message or self._unavailable_reason or "Execution engine is unavailable.",
            error_code="EXECUTOR_UNAVAILABLE",
            evidence_source="none",
        )

    async def execute(
        self,
        workflow_id: str,
        input_payload: Dict[str, Any],
        expectation: Optional[ExecutionEvidenceExpectation] = None,
    ) -> ExecutionResult:
        """Execute the exact candidate snapshot only when the engine is safety-capable."""
        if not self.is_available:
            return self._unavailable()
        if not self._workflow_snapshot:
            return self._unavailable("No immutable workflow snapshot was supplied for reliability execution.")

        snapshot_workflow_id = str(self._workflow_snapshot.get("id", ""))
        if snapshot_workflow_id != str(workflow_id):
            return self._unavailable(
                "Workflow ID does not match the immutable candidate snapshot; execution was blocked."
            )

        try:
            report = await self._engine.execute(
                workflow=self._workflow_snapshot,
                inputs=input_payload,
                candidate_mode=True,
            )
        except Exception as exc:  # The lab classifies this as BLOCKED, not a rejection.
            return ExecutionResult(
                status="FAILED",
                error=f"Member 4 engine invocation failed: {exc}",
                error_code="ENGINE_INVOCATION_FAILED",
                evidence_source="member4_engine",
            )

        engine_status = self._status_value(report.status)
        status_map = {
            "SUCCESS": "COMPLETED",
            "REJECTED": "SAFE_REJECTION",
            "WAITING_FOR_APPROVAL": "HUMAN_APPROVAL_PAUSED",
            "FAILED": "FAILED",
        }
        execution_trace = [
            item.model_dump() if hasattr(item, "model_dump") else item
            for item in getattr(report, "node_logs", [])
        ]
        approval_state = (
            "WAITING_FOR_APPROVAL" if engine_status == "WAITING_FOR_APPROVAL"
            else "REJECTED" if engine_status == "REJECTED" else None
        )
        return ExecutionResult(
            status=status_map.get(engine_status, "FAILED"),
            output_data=getattr(report, "result", None),
            execution_trace=execution_trace,
            error=getattr(report, "error_message", None),
            error_code=getattr(report, "error_code", None),
            execution_id=getattr(report, "execution_id", None),
            snapshot_id=getattr(report, "workflow_revision_id", None),
            duration_ms=getattr(report, "total_duration_ms", None),
            case_id=getattr(report, "test_case_id", None),
            definition_digest=getattr(report, "definition_digest", None),
            is_timeout="timeout" in str(getattr(report, "error_message", "")).lower(),
            approval_paused=engine_status == "WAITING_FOR_APPROVAL",
            approval_state=approval_state,
            evidence_source="member4_engine",
        )


class FixtureExecutor(IWorkflowExecutor):
    """Test-only executor that returns pre-configured injected results.

    IMPORTANT: This executor is restricted to deterministic test injection.
    It must NOT be used as a production fallback for a missing engine.
    The 'injected_fixture' evidence_source tag ensures results are traceable.
    """

    def __init__(self, responses: Dict[str, ExecutionResult]) -> None:
        """
        Args:
            responses: Mapping of workflow_id -> ExecutionResult to return.
                       If a workflow_id is not in the map, a FAILED result is returned.
        """
        self._responses = responses

    async def execute(
        self,
        workflow_id: str,
        input_payload: Dict[str, Any],
        expectation: Optional[ExecutionEvidenceExpectation] = None,
    ) -> ExecutionResult:
        result = self._responses.get(workflow_id)
        if result is None:
            return ExecutionResult(
                status="FAILED",
                error=f"No fixture response configured for workflow_id='{workflow_id}'",
                error_code="FIXTURE_NOT_CONFIGURED",
                evidence_source="injected_fixture",
            )
        # Stamp evidence_source so callers can distinguish fixture from engine results
        return result.model_copy(update={"evidence_source": "injected_fixture"})

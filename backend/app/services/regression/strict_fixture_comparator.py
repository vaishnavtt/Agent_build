"""Strict, fixture-only regression comparison for Member 5 local verification.

This module is deliberately not wired to an HTTP endpoint or persistence
layer.  It verifies bounded fixtures against the Stage 2 evidence gate and
the Stage 1 canonical definition digest.  Its results are local test evidence,
not M1/M2/M4 authority and never promotion proof.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Iterable, Literal, Tuple

from app.schemas.reliability import ReliabilityCategory
from app.schemas.testing import TypedOutputAssertion
from app.services.reliability.assertion_evaluator import AssertionEvaluator
from app.services.reliability.execution_adapter import (
    ExecutionEvidenceExpectation,
    ExecutionResult,
    validate_execution_evidence,
)
from app.services.testing import compute_definition_digest


FixtureOutcome = Literal["LOCAL_FIXTURE_SUCCESS", "LOCAL_FIXTURE_UNRESOLVED", "LOCAL_FIXTURE_REGRESSION"]
ObservationOutcome = Literal["PASSED", "FAILED"]


class StrictFixtureComparisonError(ValueError):
    """Raised whenever bounded fixture evidence is missing, changed, or inconsistent."""


@dataclass(frozen=True)
class FixtureScenarioDefinition:
    """Immutable-shaped local definition used only by the strict fixture harness."""

    scenario_id: str
    requirement_id: str
    criterion_id: str
    category: ReliabilityCategory
    sample_input: dict
    expected_behavior: str
    expected_execution_status: Literal["COMPLETED", "SAFE_REJECTION"]
    typed_assertions: Tuple[TypedOutputAssertion, ...]
    definition_digest: str

    def projection(self) -> dict:
        return {
            "schema": "agentforge.member5.strict-regression-fixture.v1",
            "scenario_id": self.scenario_id,
            "requirement_id": self.requirement_id,
            "criterion_id": self.criterion_id,
            "category": self.category,
            "sample_input": self.sample_input,
            "expected_behavior": self.expected_behavior,
            "expected_execution_status": self.expected_execution_status,
            "typed_assertions": [item.model_dump(exclude_none=False) for item in self.typed_assertions],
        }


@dataclass(frozen=True)
class FixtureExecutionObservation:
    """Fixture-only execution record supplied through the test harness boundary."""

    workflow_id: str
    revision_id: str
    definition: FixtureScenarioDefinition
    execution: ExecutionResult


@dataclass(frozen=True)
class StrictFixtureComparisonContext:
    """Controlled expected identities for a single local fixture comparison."""

    workflow_id: str
    baseline_revision_id: str
    candidate_revision_id: str
    expected_candidate_revision_id: str


@dataclass(frozen=True)
class StrictFixtureTransition:
    scenario_id: str
    requirement_id: str
    criterion_id: str
    baseline_outcome: ObservationOutcome
    candidate_outcome: ObservationOutcome
    classification: Literal["FIXED", "UNRESOLVED", "STABLE", "REGRESSION"]


@dataclass(frozen=True)
class StrictFixtureComparison:
    """Local fixture result. ``fixture_only`` is always true and never promotable."""

    outcome: FixtureOutcome
    fixture_only: bool
    transitions: Tuple[StrictFixtureTransition, ...]
    fixed_count: int
    unresolved_count: int
    stable_count: int
    regression_count: int


class StrictFixtureRegressionComparator:
    """Fail-closed comparator for complete, evidence-bound local fixtures only."""

    def __init__(self) -> None:
        self._evaluator = AssertionEvaluator()

    def compare(
        self,
        context: StrictFixtureComparisonContext,
        baseline_observations: Iterable[FixtureExecutionObservation],
        candidate_observations: Iterable[FixtureExecutionObservation],
    ) -> StrictFixtureComparison:
        self._validate_context(context)
        baseline = self._index_observations(baseline_observations, "baseline")
        candidate = self._index_observations(candidate_observations, "candidate")
        if not baseline:
            raise StrictFixtureComparisonError("Baseline fixture contains no required scenarios.")
        if set(baseline) != set(candidate):
            missing = sorted(set(baseline) - set(candidate))
            unexpected = sorted(set(candidate) - set(baseline))
            detail = []
            if missing:
                detail.append(f"missing candidate scenario IDs: {', '.join(missing)}")
            if unexpected:
                detail.append(f"unexpected candidate scenario IDs: {', '.join(unexpected)}")
            raise StrictFixtureComparisonError("Incomplete required scenario coverage; " + "; ".join(detail) + ".")

        baseline_ids: set[str] = set()
        candidate_ids: set[str] = set()
        transitions = []
        fixed_count = unresolved_count = stable_count = regression_count = 0

        for scenario_id in sorted(baseline):
            before = baseline[scenario_id]
            after = candidate[scenario_id]
            self._validate_observation(before, context.workflow_id, context.baseline_revision_id, baseline_ids, "baseline")
            self._validate_observation(after, context.workflow_id, context.candidate_revision_id, candidate_ids, "candidate")
            if before.execution.execution_id in candidate_ids or after.execution.execution_id in baseline_ids:
                raise StrictFixtureComparisonError(
                    f"Baseline and candidate observations reuse execution ID '{before.execution.execution_id}'."
                )
            self._validate_unchanged_definition(before.definition, after.definition)

            before_outcome = self._assertion_outcome(before)
            after_outcome = self._assertion_outcome(after)
            if before_outcome == "FAILED" and after_outcome == "PASSED":
                classification = "FIXED"
                fixed_count += 1
            elif before_outcome == "FAILED":
                classification = "UNRESOLVED"
                unresolved_count += 1
            elif after_outcome == "PASSED":
                classification = "STABLE"
                stable_count += 1
            else:
                classification = "REGRESSION"
                regression_count += 1
            transitions.append(
                StrictFixtureTransition(
                    scenario_id=scenario_id,
                    requirement_id=before.definition.requirement_id,
                    criterion_id=before.definition.criterion_id,
                    baseline_outcome=before_outcome,
                    candidate_outcome=after_outcome,
                    classification=classification,
                )
            )

        outcome: FixtureOutcome
        if regression_count:
            outcome = "LOCAL_FIXTURE_REGRESSION"
        elif unresolved_count:
            outcome = "LOCAL_FIXTURE_UNRESOLVED"
        else:
            outcome = "LOCAL_FIXTURE_SUCCESS"
        return StrictFixtureComparison(
            outcome=outcome,
            fixture_only=True,
            transitions=tuple(transitions),
            fixed_count=fixed_count,
            unresolved_count=unresolved_count,
            stable_count=stable_count,
            regression_count=regression_count,
        )

    @staticmethod
    def _validate_context(context: StrictFixtureComparisonContext) -> None:
        values = {
            "workflow ID": context.workflow_id,
            "baseline revision ID": context.baseline_revision_id,
            "candidate revision ID": context.candidate_revision_id,
            "expected candidate revision ID": context.expected_candidate_revision_id,
        }
        for label, value in values.items():
            if not isinstance(value, str) or not value.strip():
                raise StrictFixtureComparisonError(f"Strict fixture comparison requires a non-empty {label}.")
        if context.candidate_revision_id != context.expected_candidate_revision_id:
            raise StrictFixtureComparisonError("Candidate revision does not match the controlled expected candidate identity.")
        if context.baseline_revision_id == context.candidate_revision_id:
            raise StrictFixtureComparisonError("Baseline and candidate revision identities must be distinct.")

    @staticmethod
    def _index_observations(
        observations: Iterable[FixtureExecutionObservation],
        label: str,
    ) -> Dict[str, FixtureExecutionObservation]:
        indexed: Dict[str, FixtureExecutionObservation] = {}
        for observation in observations:
            scenario_id = observation.definition.scenario_id
            if scenario_id in indexed:
                raise StrictFixtureComparisonError(f"Duplicate {label} scenario ID '{scenario_id}'.")
            indexed[scenario_id] = observation
        return indexed

    def _validate_observation(
        self,
        observation: FixtureExecutionObservation,
        workflow_id: str,
        revision_id: str,
        execution_ids: set[str],
        label: str,
    ) -> None:
        if observation.workflow_id != workflow_id:
            raise StrictFixtureComparisonError(f"{label.title()} observation workflow ID does not match comparison workflow.")
        if observation.revision_id != revision_id:
            raise StrictFixtureComparisonError(f"{label.title()} observation revision ID does not match the required revision.")
        definition = observation.definition
        if not definition.typed_assertions:
            raise StrictFixtureComparisonError(f"{label.title()} scenario '{definition.scenario_id}' has no typed assertions.")
        if compute_definition_digest(definition.projection()) != definition.definition_digest:
            raise StrictFixtureComparisonError(f"{label.title()} scenario '{definition.scenario_id}' has an invalid definition digest.")
        if observation.execution.status != definition.expected_execution_status:
            raise StrictFixtureComparisonError(
                f"{label.title()} scenario '{definition.scenario_id}' has an unexpected execution status."
            )
        evidence_error = validate_execution_evidence(
            observation.execution,
            ExecutionEvidenceExpectation(
                case_id=definition.scenario_id,
                definition_digest=definition.definition_digest,
                expected_snapshot_id=revision_id,
                typed_assertions=list(definition.typed_assertions),
            ),
        )
        if evidence_error:
            raise StrictFixtureComparisonError(
                f"{label.title()} scenario '{definition.scenario_id}' has invalid execution evidence: {evidence_error}"
            )
        execution_id = observation.execution.execution_id
        assert execution_id is not None  # validate_execution_evidence guarantees non-empty str
        if execution_id in execution_ids:
            raise StrictFixtureComparisonError(f"Duplicate {label} execution ID '{execution_id}'.")
        execution_ids.add(execution_id)

    @staticmethod
    def _validate_unchanged_definition(
        baseline: FixtureScenarioDefinition,
        candidate: FixtureScenarioDefinition,
    ) -> None:
        identity_fields = ("scenario_id", "requirement_id", "criterion_id", "category")
        for field_name in identity_fields:
            if getattr(baseline, field_name) != getattr(candidate, field_name):
                raise StrictFixtureComparisonError(f"Candidate {field_name} differs from the original definition.")
        if baseline.sample_input != candidate.sample_input:
            raise StrictFixtureComparisonError("Candidate test input differs from the original definition.")
        if baseline.expected_behavior != candidate.expected_behavior:
            raise StrictFixtureComparisonError("Candidate expected output differs from the original definition.")
        if baseline.expected_execution_status != candidate.expected_execution_status:
            raise StrictFixtureComparisonError("Candidate expected execution status differs from the original definition.")
        baseline_assertions = [item.model_dump(exclude_none=False) for item in baseline.typed_assertions]
        candidate_assertions = [item.model_dump(exclude_none=False) for item in candidate.typed_assertions]
        if baseline_assertions != candidate_assertions:
            raise StrictFixtureComparisonError("Candidate typed assertions differ from the original definition.")
        if baseline.definition_digest != candidate.definition_digest:
            raise StrictFixtureComparisonError("Candidate definition digest differs from the original definition.")

    def _assertion_outcome(self, observation: FixtureExecutionObservation) -> ObservationOutcome:
        results = [self._evaluator.evaluate(assertion, observation.execution) for assertion in observation.definition.typed_assertions]
        return "PASSED" if all(result.passed for result in results) else "FAILED"

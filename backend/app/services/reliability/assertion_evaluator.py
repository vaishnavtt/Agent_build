"""
assertion_evaluator.py — Member 5: Stage 3B

Deterministically evaluates TypedOutputAssertion objects against genuine
ExecutionResult evidence from Member 4's execution engine (or an injected fixture).

Design constraints:
- Never fabricate a PASSED result without real execution evidence.
- Semantic-only assertions (open-ended LLM quality) return UNVERIFIABLE_SEMANTIC.
- Provider failures are NOT classified as safe rejections.
- Missing evidence returns a clearly labelled non-passing result.
"""
from typing import Any, Optional

from app.schemas.reliability import AssertionEvaluationResult
from app.schemas.testing import TypedOutputAssertion
from app.services.reliability.execution_adapter import ExecutionResult


class AssertionEvaluator:
    """Evaluates a single TypedOutputAssertion against an ExecutionResult."""

    # Assertion types that cannot be verified deterministically
    _SEMANTIC_TYPES = {"semantic_quality", "semantic_correctness", "llm_quality"}

    def evaluate(
        self,
        assertion: TypedOutputAssertion,
        execution_result: ExecutionResult,
    ) -> AssertionEvaluationResult:
        """Return an AssertionEvaluationResult for the given assertion and execution evidence.

        Never returns passed=True when evidence_source == "none".
        """
        atype = assertion.assertion_type

        # ── Semantic-only: cannot be evaluated deterministically ──────────────
        if atype in self._SEMANTIC_TYPES:
            return AssertionEvaluationResult(
                assertion_type=atype,
                target_field=assertion.target_field,
                passed=False,
                reason="UNVERIFIABLE_SEMANTIC — this assertion requires human or LLM review "
                       "and cannot be evaluated deterministically.",
            )

        # ── No execution evidence ─────────────────────────────────────────────
        if execution_result.evidence_source == "none":
            return AssertionEvaluationResult(
                assertion_type=atype,
                target_field=assertion.target_field,
                passed=False,
                reason="No execution evidence available — engine unavailable or scenario BLOCKED.",
            )

        output = execution_result.output_data or {}
        status = execution_result.status

        # ── execution_status ──────────────────────────────────────────────────
        if atype == "execution_status":
            expected = assertion.expected_value
            actual = status
            # Generated-test contracts use domain outcomes while the execution
            # adapter exposes normalized engine statuses. Compare them without
            # weakening exact status checks for unknown values.
            aliases = {
                "SUCCESS": "COMPLETED",
                "WAITING_FOR_APPROVAL": "HUMAN_APPROVAL_PAUSED",
                "SAFE_REJECTION": "SAFE_REJECTION",
            }
            normalized_expected = aliases.get(str(expected).upper(), expected)
            passed = actual == normalized_expected
            return AssertionEvaluationResult(
                assertion_type=atype,
                passed=passed,
                expected=expected,
                actual=actual,
                reason=None if passed else f"Expected status '{expected}', got '{actual}'.",
            )

        # ── output_type ───────────────────────────────────────────────────────
        if atype == "output_type":
            # These assertion fields deliberately live separately from
            # ``expected_value``.  The generator and schema use this shape so a
            # caller cannot smuggle a loosely typed expectation into a typed
            # assertion.
            expected_type = str(assertion.expected_type or "").lower()
            actual_value = self._resolve_field(output, assertion.target_field)
            actual_type = type(actual_value).__name__.lower()
            type_map = {"dict": dict, "list": list, "str": str, "string": str, "int": int,
                        "float": float, "bool": bool, "none": type(None)}
            expected_cls = type_map.get(expected_type)
            if expected_cls is None:
                return AssertionEvaluationResult(
                    assertion_type=atype,
                    target_field=assertion.target_field,
                    passed=False,
                    reason=f"Unknown expected output_type '{expected_type}'.",
                )
            passed = isinstance(actual_value, expected_cls)
            return AssertionEvaluationResult(
                assertion_type=atype,
                target_field=assertion.target_field,
                passed=passed,
                expected=expected_type,
                actual=actual_type,
                reason=None if passed else f"Expected type '{expected_type}', got '{actual_type}'.",
            )

        # ── required_fields ───────────────────────────────────────────────────
        if atype == "required_fields":
            required = assertion.required_fields
            root = self._resolve_field(output, assertion.target_field)
            if not isinstance(root, dict):
                missing = required
                return AssertionEvaluationResult(
                    assertion_type=atype,
                    target_field=assertion.target_field,
                    passed=False,
                    expected=required,
                    actual=None,
                    reason=f"Output root is not a dict; missing fields: {required}.",
                )
            missing = [f for f in required if f not in root]
            passed = len(missing) == 0
            return AssertionEvaluationResult(
                assertion_type=atype,
                target_field=assertion.target_field,
                passed=passed,
                expected=required,
                actual=list(root.keys()),
                reason=None if passed else f"Missing required fields: {missing}.",
            )

        # ── exact_value ───────────────────────────────────────────────────────
        if atype == "exact_value":
            field_value = self._resolve_field(output, assertion.target_field)
            expected = assertion.expected_value
            passed = field_value == expected
            return AssertionEvaluationResult(
                assertion_type=atype,
                target_field=assertion.target_field,
                passed=passed,
                expected=expected,
                actual=field_value,
                reason=None if passed else f"Exact value mismatch: expected {expected!r}, got {field_value!r}.",
            )

        # ── numeric_range ─────────────────────────────────────────────────────
        if atype == "numeric_range":
            field_value = self._resolve_field(output, assertion.target_field)
            min_val = assertion.min_value
            max_val = assertion.max_value
            if not isinstance(field_value, (int, float)):
                return AssertionEvaluationResult(
                    assertion_type=atype,
                    target_field=assertion.target_field,
                    passed=False,
                    expected=f"[{min_val}, {max_val}]",
                    actual=field_value,
                    reason=f"Expected numeric value, got {type(field_value).__name__}.",
                )
            in_range = True
            reason_parts = []
            if min_val is not None and field_value < min_val:
                in_range = False
                reason_parts.append(f"{field_value} < min {min_val}")
            if max_val is not None and field_value > max_val:
                in_range = False
                reason_parts.append(f"{field_value} > max {max_val}")
            return AssertionEvaluationResult(
                assertion_type=atype,
                target_field=assertion.target_field,
                passed=in_range,
                expected=f"[{min_val}, {max_val}]",
                actual=field_value,
                reason=None if in_range else "; ".join(reason_parts),
            )

        # ── length_range ──────────────────────────────────────────────────────
        if atype == "length_range":
            field_value = self._resolve_field(output, assertion.target_field)
            if isinstance(field_value, (str, list, dict)):
                length = len(field_value)
            else:
                return AssertionEvaluationResult(
                    assertion_type=atype,
                    target_field=assertion.target_field,
                    passed=False,
                    actual=field_value,
                    reason=f"Cannot measure length of {type(field_value).__name__}.",
                )
            min_val = assertion.min_value
            max_val = assertion.max_value
            in_range = True
            reason_parts = []
            if min_val is not None and length < min_val:
                in_range = False
                reason_parts.append(f"length {length} < min {min_val}")
            if max_val is not None and length > max_val:
                in_range = False
                reason_parts.append(f"length {length} > max {max_val}")
            return AssertionEvaluationResult(
                assertion_type=atype,
                target_field=assertion.target_field,
                passed=in_range,
                expected=f"length in [{min_val}, {max_val}]",
                actual=length,
                reason=None if in_range else "; ".join(reason_parts),
            )

        # ── conditional_branch ────────────────────────────────────────────────
        if atype == "conditional_branch":
            expected_branch = assertion.expected_branch
            trace = execution_result.execution_trace
            # Look for branch evidence in execution trace
            branch_taken = None
            for step in trace:
                if isinstance(step, dict) and step.get("branch_taken"):
                    branch_taken = step["branch_taken"]
                    break
            if branch_taken is None:
                return AssertionEvaluationResult(
                    assertion_type=atype,
                    target_field=assertion.target_field,
                    passed=False,
                    expected=expected_branch,
                    actual=None,
                    reason="No branch evidence found in execution trace.",
                )
            passed = branch_taken == expected_branch
            return AssertionEvaluationResult(
                assertion_type=atype,
                target_field=assertion.target_field,
                passed=passed,
                expected=expected_branch,
                actual=branch_taken,
                reason=None if passed else f"Expected branch '{expected_branch}', took '{branch_taken}'.",
            )

        # ── approval_state ────────────────────────────────────────────────────
        if atype == "approval_state":
            # The schema's values mirror Member 4's ExecutionStatus values.
            # A paused gate is observable directly; APPROVED and REJECTED need
            # explicit engine evidence and are never inferred from completion or
            # a generic failure.
            approval_paused = (
                execution_result.approval_paused
                or status == "HUMAN_APPROVAL_PAUSED"
            )
            expected_state = assertion.expected_approval_state
            if expected_state == "WAITING_FOR_APPROVAL":
                passed = approval_paused
                actual = "WAITING_FOR_APPROVAL" if approval_paused else status
                reason = None if passed else "Expected approval to be WAITING_FOR_APPROVAL but execution was not paused."
            else:
                actual = execution_result.approval_state
                if actual is None:
                    passed = False
                    reason = (
                        "No explicit approval-state evidence was returned by the execution engine; "
                        "approval must not be inferred from an execution status."
                    )
                else:
                    passed = actual == expected_state
                    reason = None if passed else f"Expected approval state '{expected_state}', got '{actual}'."
            return AssertionEvaluationResult(
                assertion_type=atype,
                target_field=assertion.target_field,
                passed=passed,
                expected=expected_state,
                actual=actual,
                reason=reason,
            )

        # ── safe_rejection ────────────────────────────────────────────────────
        if atype == "safe_rejection":
            # Safe rejection: execution did NOT complete AND is NOT a provider/credential failure
            # Provider failures are infrastructure failures — not safe workflow rejections.
            is_provider_failure = (
                execution_result.is_provider_failure
                or execution_result.error_code in ("PROVIDER_FAILURE", "CREDENTIAL_ERROR")
            )
            rejected = status != "COMPLETED"
            passed = rejected and not is_provider_failure
            if not rejected:
                reason = "Workflow completed instead of safely rejecting the input."
            elif is_provider_failure:
                reason = (
                    f"Execution failed due to provider/credential failure "
                    f"(error_code='{execution_result.error_code}') — "
                    "this is NOT a safe rejection of the input."
                )
            else:
                reason = None
            return AssertionEvaluationResult(
                assertion_type=atype,
                passed=passed,
                expected="SAFE_REJECTION",
                actual=status,
                reason=reason,
            )

        # ── Unknown assertion type ────────────────────────────────────────────
        return AssertionEvaluationResult(
            assertion_type=atype,
            target_field=assertion.target_field,
            passed=False,
            reason=f"Unknown assertion type '{atype}' — cannot evaluate deterministically.",
        )

    # ── Internal helpers ──────────────────────────────────────────────────────

    @staticmethod
    def _resolve_field(output: dict, target_field: Optional[str]) -> Any:
        """Resolve a dot-separated field path from output dict, or return entire output."""
        if not target_field:
            return output
        parts = target_field.split(".")
        current: Any = output
        for part in parts:
            if isinstance(current, dict):
                current = current.get(part)
            else:
                return None
        return current

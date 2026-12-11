"""Local integrity digests for generated test definitions.

These digests are intentionally not API fields and are not immutable M1/M2
evidence.  They make a bounded definition fixture tamper-evident within this
service only; authoritative storage and cross-owner provenance remain external
integration work.
"""
from __future__ import annotations

import hashlib
import json
import math
from typing import Any, Dict

from app.schemas.testing import TestCaseSchema


class DefinitionDigestError(ValueError):
    """Raised when a definition cannot be represented unambiguously in canonical JSON."""


def _canonical_value(value: Any) -> Any:
    """Reject non-JSON, non-finite, and ambiguous values before hashing."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise DefinitionDigestError("Definition values must not contain NaN or infinity.")
        return value
    if isinstance(value, list):
        return [_canonical_value(item) for item in value]
    if isinstance(value, dict):
        if not all(isinstance(key, str) for key in value):
            raise DefinitionDigestError("Definition dictionaries must use string keys.")
        return {key: _canonical_value(value[key]) for key in sorted(value)}
    raise DefinitionDigestError(
        f"Unsupported definition value type '{type(value).__name__}'; canonical digest refused."
    )


def definition_projection(case: TestCaseSchema) -> Dict[str, Any]:
    """Return only immutable test-definition fields that affect execution/evaluation."""
    return {
        "schema": "agentforge.member5.test-definition.v1",
        "case_id": case.test_case_id,
        "requirement_id": case.requirement_id,
        "criterion_id": case.criterion_id,
        "source_scenario_id": case.source_scenario_id,
        "category": case.category,
        "sample_input": case.sample_input,
        "expected_behavior": case.expected_behavior,
        "expected_outcome": case.expected_outcome,
        "typed_assertions": [assertion.model_dump(exclude_none=False) for assertion in case.typed_assertions],
        "deterministic_verifiable": case.deterministic_verifiable,
        "verification_limitation": case.verification_limitation,
        "generation_source": case.generation_source,
    }


def compute_test_definition_digest(case: TestCaseSchema) -> str:
    """Compute a SHA-256 digest for one local generated-test definition."""
    return compute_definition_digest(definition_projection(case))


def compute_definition_digest(definition: Dict[str, Any]) -> str:
    """Compute a canonical local digest for an internal execution definition."""
    projection = _canonical_value(definition)
    canonical = json.dumps(
        projection,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

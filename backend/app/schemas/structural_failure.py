"""Shared structural failure evidence declarations (proposed M1/M4/M6 contract).

These declarations are owned by M4 and are shared with M1 for typed single
ledger persistence/readback and with M6 for repair eligibility.  Evidence is
only produced by authoritative M4 validator findings; it is never derived from
error text and never grants repair permission by itself.

Version history:
- ``member4.structural_failure.v2``: single finding, no severity, no original
  error code, no ambiguity representation.
- ``member4.structural_failure.v3``: adds the stable original execution error
  code, error severity, validator/runner provenance, explicit handle side and
  observed public handle, explicit absence fields for missing connections, a
  strict findings list and an ambiguity state that withholds targeted
  correction.  The v3 declaration is the reconciliation target for the
  supplied M6 handoff.
"""

from __future__ import annotations

from enum import Enum
from typing import Annotated, Literal, Optional, Sequence, Union

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

Identifier = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)
]
Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]

STRUCTURAL_EVIDENCE_VERSION = "member4.structural_failure.v3"


class StructuralClassification(str, Enum):
    INVALID_SOURCE_HANDLE = "INVALID_SOURCE_HANDLE"
    INVALID_TARGET_HANDLE = "INVALID_TARGET_HANDLE"
    MISSING_REQUIRED_CONNECTION = "MISSING_REQUIRED_CONNECTION"


class HandleSide(str, Enum):
    SOURCE = "source"
    TARGET = "target"


class ConnectionDirection(str, Enum):
    INCOMING = "incoming"
    OUTGOING = "outgoing"


class StructuralSeverity(str, Enum):
    ERROR = "error"


class FindingAmbiguity(str, Enum):
    """Whether the findings support one unique targeted correction."""

    NONE = "none"
    MULTIPLE_FINDINGS = "multiple_findings"
    CONTRADICTORY_FINDINGS = "contradictory_findings"


class _FrozenModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, populate_by_name=True
    )


class InvalidSourceHandleFinding(_FrozenModel):
    classification: Literal[StructuralClassification.INVALID_SOURCE_HANDLE] = (
        StructuralClassification.INVALID_SOURCE_HANDLE
    )
    failed_node_id: Identifier
    edge_id: Identifier
    source_node_id: Identifier
    target_node_id: Identifier
    source_port: Identifier
    target_port: Optional[Identifier] = None
    handle_side: Literal[HandleSide.SOURCE] = HandleSide.SOURCE
    observed_handle: Identifier

    @model_validator(mode="after")
    def _same_source_identity(self) -> "InvalidSourceHandleFinding":
        if self.failed_node_id != self.source_node_id:
            raise ValueError("A source-handle finding must fail on the source node.")
        if self.observed_handle != self.source_port:
            raise ValueError("The observed source handle must equal source_port.")
        return self


class InvalidTargetHandleFinding(_FrozenModel):
    classification: Literal[StructuralClassification.INVALID_TARGET_HANDLE] = (
        StructuralClassification.INVALID_TARGET_HANDLE
    )
    failed_node_id: Identifier
    edge_id: Identifier
    source_node_id: Identifier
    target_node_id: Identifier
    source_port: Optional[Identifier] = None
    target_port: Identifier
    handle_side: Literal[HandleSide.TARGET] = HandleSide.TARGET
    observed_handle: Identifier

    @model_validator(mode="after")
    def _same_target_identity(self) -> "InvalidTargetHandleFinding":
        if self.failed_node_id != self.target_node_id:
            raise ValueError("A target-handle finding must fail on the target node.")
        if self.observed_handle != self.target_port:
            raise ValueError("The observed target handle must equal target_port.")
        return self


class MissingRequiredConnectionFinding(_FrozenModel):
    """A missing connection never fabricates an edge or a handle."""

    classification: Literal[
        StructuralClassification.MISSING_REQUIRED_CONNECTION
    ] = StructuralClassification.MISSING_REQUIRED_CONNECTION
    failed_node_id: Identifier
    connection_direction: ConnectionDirection
    required_port: Optional[Identifier] = None
    edge_id: Literal[None] = None
    source_node_id: Literal[None] = None
    target_node_id: Literal[None] = None
    handle_side: Literal[None] = None
    observed_handle: Literal[None] = None


StructuralFailureFinding = Annotated[
    Union[
        InvalidSourceHandleFinding,
        InvalidTargetHandleFinding,
        MissingRequiredConnectionFinding,
    ],
    Field(discriminator="classification"),
]


def finding_target_key(finding: StructuralFailureFinding) -> tuple:
    """Return the exact correction target named by one finding."""
    if isinstance(finding, InvalidSourceHandleFinding):
        return ("edge", finding.edge_id, finding.handle_side.value)
    if isinstance(finding, InvalidTargetHandleFinding):
        return ("edge", finding.edge_id, finding.handle_side.value)
    return (
        "missing_connection",
        finding.failed_node_id,
        finding.connection_direction.value,
    )


def findings_are_contradictory(
    findings: Sequence[StructuralFailureFinding],
) -> bool:
    """True when findings conflict or repeat the same correction target."""
    keys = [finding_target_key(finding) for finding in findings]
    if len(set(keys)) != len(keys):
        return True
    classes_by_node: dict[str, set[str]] = {}
    for finding in findings:
        classes_by_node.setdefault(finding.failed_node_id, set()).add(
            finding.classification.value
        )
    return any(len(classes) > 1 for classes in classes_by_node.values())


def expected_ambiguity(
    findings: Sequence[StructuralFailureFinding],
) -> FindingAmbiguity:
    if len(findings) == 1:
        return FindingAmbiguity.NONE
    if findings_are_contradictory(findings):
        return FindingAmbiguity.CONTRADICTORY_FINDINGS
    return FindingAmbiguity.MULTIPLE_FINDINGS


class StructuralEvidenceProvenance(_FrozenModel):
    producer: Literal["member4.engine.structural_validation"] = (
        "member4.engine.structural_validation"
    )
    stage: Literal["validation"] = "validation"
    schema_version: Literal[STRUCTURAL_EVIDENCE_VERSION] = Field(
        default=STRUCTURAL_EVIDENCE_VERSION, alias="schema"
    )
    source: Literal["authoritative_engine_graph_validator"] = (
        "authoritative_engine_graph_validator"
    )
    validator: Literal["app.engine.graph.WorkflowGraph._validate_structure"] = (
        "app.engine.graph.WorkflowGraph._validate_structure"
    )
    runner: Literal["app.engine.runner.WorkflowExecutionEngine"] = (
        "app.engine.runner.WorkflowExecutionEngine"
    )


class StructuralFailureEvidence(_FrozenModel):
    schema_version: Literal[STRUCTURAL_EVIDENCE_VERSION] = Field(
        default=STRUCTURAL_EVIDENCE_VERSION, alias="schema"
    )
    workflow_id: Identifier
    workflow_revision_id: Identifier
    execution_id: Identifier
    original_error_code: Literal["CONFIG_ERROR"]
    severity: Literal[StructuralSeverity.ERROR] = StructuralSeverity.ERROR
    failed_graph_fingerprint: Digest
    findings: tuple[StructuralFailureFinding, ...] = Field(min_length=1)
    ambiguity: FindingAmbiguity
    provenance: StructuralEvidenceProvenance

    @model_validator(mode="after")
    def _ambiguity_matches_findings(self) -> "StructuralFailureEvidence":
        expected = expected_ambiguity(self.findings)
        if self.ambiguity != expected:
            raise ValueError(
                "The ambiguity state does not match the supplied findings."
            )
        return self

    @property
    def allows_targeted_correction(self) -> bool:
        """Unique handle correction target only; this never authorizes repair.

        A missing-connection finding is diagnostic evidence only: no edge or
        handle is invented and it is never eligible for automatic repair.
        """
        if (
            self.ambiguity is not FindingAmbiguity.NONE
            or len(self.findings) != 1
        ):
            return False
        return isinstance(
            self.findings[0],
            (InvalidSourceHandleFinding, InvalidTargetHandleFinding),
        )


class StructuralFindingDiagnostic(_FrozenModel):
    classification: StructuralClassification
    failed_node_id: Identifier
    edge_id: Optional[Identifier] = None
    source_node_id: Optional[Identifier] = None
    target_node_id: Optional[Identifier] = None
    source_port: Optional[Identifier] = None
    target_port: Optional[Identifier] = None
    handle_side: Optional[HandleSide] = None
    observed_handle: Optional[Identifier] = None
    connection_direction: Optional[ConnectionDirection] = None
    required_port: Optional[Identifier] = None


class StructuralFailureDiagnostic(_FrozenModel):
    """Sanitized public diagnostic fields for WorkflowExecutionRead."""

    schema_version: Literal[STRUCTURAL_EVIDENCE_VERSION] = Field(
        default=STRUCTURAL_EVIDENCE_VERSION, alias="schema"
    )
    original_error_code: Literal["CONFIG_ERROR"]
    severity: StructuralSeverity
    ambiguity: FindingAmbiguity
    failed_graph_fingerprint: Digest
    findings: tuple[StructuralFindingDiagnostic, ...] = Field(min_length=1)


def _finding_diagnostic(
    finding: StructuralFailureFinding,
) -> StructuralFindingDiagnostic:
    values = {
        "classification": finding.classification,
        "failed_node_id": finding.failed_node_id,
    }
    if isinstance(finding, InvalidSourceHandleFinding):
        values.update(
            edge_id=finding.edge_id,
            source_node_id=finding.source_node_id,
            target_node_id=finding.target_node_id,
            source_port=finding.source_port,
            target_port=finding.target_port,
            handle_side=finding.handle_side,
            observed_handle=finding.observed_handle,
        )
    elif isinstance(finding, InvalidTargetHandleFinding):
        values.update(
            edge_id=finding.edge_id,
            source_node_id=finding.source_node_id,
            target_node_id=finding.target_node_id,
            source_port=finding.source_port,
            target_port=finding.target_port,
            handle_side=finding.handle_side,
            observed_handle=finding.observed_handle,
        )
    elif isinstance(finding, MissingRequiredConnectionFinding):
        values.update(
            connection_direction=finding.connection_direction,
            required_port=finding.required_port,
        )
    return StructuralFindingDiagnostic(**values)


def diagnostic_from_evidence(
    evidence: StructuralFailureEvidence,
) -> StructuralFailureDiagnostic:
    """Project validated evidence into sanitized public diagnostic fields."""
    return StructuralFailureDiagnostic(
        original_error_code=evidence.original_error_code,
        severity=evidence.severity,
        ambiguity=evidence.ambiguity,
        failed_graph_fingerprint=evidence.failed_graph_fingerprint,
        findings=tuple(
            _finding_diagnostic(finding) for finding in evidence.findings
        ),
    )

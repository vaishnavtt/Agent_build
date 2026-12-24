"""Shared structural failure evidence declarations (proposed M1/M4/M6 contract).

These declarations are owned by M4 and are shared with M1 for typed single
ledger persistence/readback and with M6 for repair eligibility.  Evidence is
only produced by authoritative M4 validator findings; it is never derived from
error text and never grants repair permission by itself.
"""

from __future__ import annotations

from enum import Enum
from typing import Annotated, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Identifier = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)
]
Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]

STRUCTURAL_EVIDENCE_VERSION = "member4.structural_failure.v2"


class StructuralClassification(str, Enum):
    INVALID_SOURCE_HANDLE = "INVALID_SOURCE_HANDLE"
    INVALID_TARGET_HANDLE = "INVALID_TARGET_HANDLE"
    MISSING_REQUIRED_CONNECTION = "MISSING_REQUIRED_CONNECTION"


class ConnectionDirection(str, Enum):
    INCOMING = "incoming"
    OUTGOING = "outgoing"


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


class MissingRequiredConnectionFinding(_FrozenModel):
    classification: Literal[
        StructuralClassification.MISSING_REQUIRED_CONNECTION
    ] = StructuralClassification.MISSING_REQUIRED_CONNECTION
    failed_node_id: Identifier
    connection_direction: ConnectionDirection
    required_port: Identifier


StructuralFailureFinding = Annotated[
    Union[
        InvalidSourceHandleFinding,
        InvalidTargetHandleFinding,
        MissingRequiredConnectionFinding,
    ],
    Field(discriminator="classification"),
]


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


class StructuralFailureEvidence(_FrozenModel):
    schema_version: Literal[STRUCTURAL_EVIDENCE_VERSION] = Field(
        default=STRUCTURAL_EVIDENCE_VERSION, alias="schema"
    )
    workflow_id: Identifier
    workflow_revision_id: Identifier
    execution_id: Identifier
    failed_graph_fingerprint: Digest
    finding: StructuralFailureFinding
    provenance: StructuralEvidenceProvenance


class StructuralFailureDiagnostic(_FrozenModel):
    """Sanitized public diagnostic fields for WorkflowExecutionRead."""

    schema_version: Literal[STRUCTURAL_EVIDENCE_VERSION] = Field(
        default=STRUCTURAL_EVIDENCE_VERSION, alias="schema"
    )
    classification: StructuralClassification
    failed_node_id: Identifier
    failed_graph_fingerprint: Digest
    edge_id: Optional[Identifier] = None
    source_node_id: Optional[Identifier] = None
    target_node_id: Optional[Identifier] = None
    source_port: Optional[Identifier] = None
    target_port: Optional[Identifier] = None
    connection_direction: Optional[ConnectionDirection] = None
    required_port: Optional[Identifier] = None


def diagnostic_from_evidence(
    evidence: StructuralFailureEvidence,
) -> StructuralFailureDiagnostic:
    """Project validated evidence into sanitized public diagnostic fields."""
    finding = evidence.finding
    values = {
        "classification": finding.classification,
        "failed_node_id": finding.failed_node_id,
        "failed_graph_fingerprint": evidence.failed_graph_fingerprint,
    }
    if isinstance(finding, InvalidSourceHandleFinding):
        values.update(
            edge_id=finding.edge_id,
            source_node_id=finding.source_node_id,
            target_node_id=finding.target_node_id,
            source_port=finding.source_port,
            target_port=finding.target_port,
        )
    elif isinstance(finding, InvalidTargetHandleFinding):
        values.update(
            edge_id=finding.edge_id,
            source_node_id=finding.source_node_id,
            target_node_id=finding.target_node_id,
            source_port=finding.source_port,
            target_port=finding.target_port,
        )
    elif isinstance(finding, MissingRequiredConnectionFinding):
        values.update(
            connection_direction=finding.connection_direction,
            required_port=finding.required_port,
        )
    return StructuralFailureDiagnostic(**values)

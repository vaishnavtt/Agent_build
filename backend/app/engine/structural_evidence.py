"""Authoritative Member 4 structural failure evidence.

Evidence is built only from the engine validator's typed finding(s) and checked
against the actual workflow graph being executed.  It is never inferred from
error text, never taken from caller input, and never fabricates repair
permission (no GraphPermit fields).

Persistence status remains provisional until Member 1 provides the agreed
typed trusted-only write, immutable terminal persistence and authorized typed
readback for the dedicated field.  Until then the evidence is carried in
generic execution ``metrics`` JSON and does not authorize automatic repair.
"""

from __future__ import annotations

import re
from typing import Any, Mapping, Optional, Sequence

from pydantic import TypeAdapter, ValidationError

from app.schemas.structural_failure import (
    STRUCTURAL_EVIDENCE_VERSION,
    ConnectionDirection,
    FindingAmbiguity,
    HandleSide,
    InvalidSourceHandleFinding,
    InvalidTargetHandleFinding,
    MissingRequiredConnectionFinding,
    StructuralClassification,
    StructuralEvidenceProvenance,
    StructuralFailureEvidence,
    StructuralFailureFinding,
    expected_ambiguity,
)
from app.services.repair.graph_policy import fingerprint as canonical_fingerprint

STRUCTURAL_SCHEMA = STRUCTURAL_EVIDENCE_VERSION
STRUCTURAL_PRODUCER = "member4.engine.structural_validation"
STRUCTURAL_SOURCE = "authoritative_engine_graph_validator"
STRUCTURAL_STAGE = "validation"

# Persistence is provisional in generic ``metrics`` JSON. Automatic repair must
# stay withheld until Member 1 provides an approved typed trusted-only
# persistence and readback contract and tests exercise it.
STRUCTURAL_EVIDENCE_PERSISTENCE = "provisional"
STRUCTURAL_EVIDENCE_ALLOWS_AUTOMATIC_REPAIR = False

STRUCTURAL_CLASSIFICATIONS = frozenset(
    classification.value for classification in StructuralClassification
)

_FINDING_ADAPTER = TypeAdapter(StructuralFailureFinding)
_DIGEST_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_TOP_LEVEL_KEYS = frozenset(
    {
        "schema",
        "workflow_id",
        "workflow_revision_id",
        "execution_id",
        "original_error_code",
        "severity",
        "failed_graph_fingerprint",
        "findings",
        "ambiguity",
        "provenance",
    }
)
_PROVENANCE_KEYS = frozenset(
    {"producer", "stage", "schema", "source", "validator", "runner"}
)


def _identifier(value: Any) -> bool:
    return (
        isinstance(value, str)
        and bool(value)
        and len(value) <= 128
        and value == value.strip()
    )


def _named_port(value: Any) -> Optional[str]:
    if _identifier(value):
        return value
    return None


def _declared_handles(node: Mapping[str, Any], key: str) -> Optional[list[str]]:
    handles = node.get(key)
    if not isinstance(handles, list) or not handles:
        data = node.get("data")
        if isinstance(data, Mapping):
            handles = data.get(key)
    if isinstance(handles, list) and len(handles) > 0:
        return [str(handle) for handle in handles]
    return None


def _effective_node_type(node: Mapping[str, Any]) -> Any:
    """Resolve node type with the same semantics as the engine normalizer."""
    raw_type = node.get("type")
    if not raw_type or raw_type == "customWorkflow":
        data = node.get("data")
        if isinstance(data, Mapping) and data.get("componentType"):
            return data.get("componentType")
        return raw_type or "Unknown"
    return raw_type


def _required_ports(
    node: Mapping[str, Any], handles_key: str, defaults_key: str
) -> list[str]:
    declared = _declared_handles(node, handles_key)
    if declared:
        return declared
    node_type = _effective_node_type(node)
    try:
        from app.services.validation.node_catalog import get_node_definition

        definition = get_node_definition(node_type if isinstance(node_type, str) else None)
    except Exception:
        definition = None
    if isinstance(definition, Mapping):
        defaults = definition.get(defaults_key)
        if isinstance(defaults, list):
            return [
                str(item)
                for item in defaults
                if isinstance(item, str) and item.strip()
            ]
    return []


def _workflow_identity(workflow: Mapping[str, Any]) -> Any:
    workflow_id = workflow.get("id")
    if not workflow_id:
        metadata = workflow.get("metadata")
        if isinstance(metadata, Mapping):
            workflow_id = metadata.get("id")
    return workflow_id


def _node_map(workflow: Mapping[str, Any]) -> Optional[dict[str, Mapping[str, Any]]]:
    nodes = workflow.get("nodes")
    if not isinstance(nodes, list):
        return None
    node_by_id: dict[str, Mapping[str, Any]] = {}
    for node in nodes:
        if isinstance(node, Mapping) and _identifier(node.get("id")):
            node_by_id[node["id"]] = node
    return node_by_id


def _edges(workflow: Mapping[str, Any]) -> Optional[list[Mapping[str, Any]]]:
    edges = workflow.get("edges")
    if not isinstance(edges, list):
        return None
    if not all(isinstance(edge, Mapping) for edge in edges):
        return None
    return edges


def _verify_finding_against_graph(
    finding: Any, workflow: Mapping[str, Any]
) -> bool:
    node_by_id = _node_map(workflow)
    edges = _edges(workflow)
    if node_by_id is None or edges is None:
        return False
    failed_node_id = finding.failed_node_id
    if failed_node_id not in node_by_id:
        return False

    if isinstance(finding, (InvalidSourceHandleFinding, InvalidTargetHandleFinding)):
        edge = next(
            (
                item
                for item in edges
                if _identifier(item.get("id")) and item.get("id") == finding.edge_id
            ),
            None,
        )
        if edge is None:
            return False
        if (
            edge.get("source") != finding.source_node_id
            or edge.get("target") != finding.target_node_id
        ):
            return False
        if (
            finding.source_node_id not in node_by_id
            or finding.target_node_id not in node_by_id
        ):
            return False
        if _named_port(edge.get("sourceHandle")) != finding.source_port:
            return False
        if _named_port(edge.get("targetHandle")) != finding.target_port:
            return False
        if isinstance(finding, InvalidSourceHandleFinding):
            if (
                finding.handle_side is not HandleSide.SOURCE
                or finding.observed_handle != finding.source_port
                or failed_node_id != finding.source_node_id
            ):
                return False
            declared = _declared_handles(
                node_by_id[finding.source_node_id], "outputHandles"
            )
            if declared is None or finding.observed_handle in declared:
                return False
        else:
            if (
                finding.handle_side is not HandleSide.TARGET
                or finding.observed_handle != finding.target_port
                or failed_node_id != finding.target_node_id
            ):
                return False
            declared = _declared_handles(
                node_by_id[finding.target_node_id], "inputHandles"
            )
            if declared is None or finding.observed_handle in declared:
                return False
        return True

    if isinstance(finding, MissingRequiredConnectionFinding):
        if len(node_by_id) <= 1:
            return False
        # The engine emits missing-connection evidence only for completely
        # disconnected nodes (neither an incoming nor an outgoing edge).
        if any(
            edge.get("source") == failed_node_id
            or edge.get("target") == failed_node_id
            for edge in edges
        ):
            return False
        if finding.required_port is None:
            # M4 emits evidence only with one authoritative public port;
            # ambiguous required ports remain a plain CONFIG_ERROR.
            return False
        direction = finding.connection_direction
        if direction == ConnectionDirection.INCOMING:
            required = _required_ports(
                node_by_id[failed_node_id], "inputHandles", "defaultInputs"
            )
        else:
            required = _required_ports(
                node_by_id[failed_node_id], "outputHandles", "defaultOutputs"
            )
        return len(required) == 1 and required[0] == finding.required_port

    return False


def _parse_finding(value: Any) -> Optional[Any]:
    if not isinstance(value, Mapping):
        return None
    try:
        finding = _FINDING_ADAPTER.validate_python(dict(value))
    except (ValidationError, TypeError, ValueError):
        return None
    return finding


def _parse_findings(value: Any) -> Optional[list[Any]]:
    """Accept one authoritative finding mapping or a non-empty list of them."""
    if isinstance(value, Mapping):
        raw = [value]
    elif isinstance(value, (list, tuple)) and value:
        raw = list(value)
    else:
        return None
    findings = []
    for item in raw:
        finding = _parse_finding(item)
        if finding is None:
            return None
        findings.append(finding)
    return findings


def _parse_evidence(value: Any) -> Optional[StructuralFailureEvidence]:
    if not isinstance(value, Mapping):
        return None
    if set(value.keys()) != _TOP_LEVEL_KEYS:
        return None
    if not isinstance(value.get("findings"), (list, tuple)):
        return None
    if not isinstance(value.get("provenance"), Mapping):
        return None
    if set(value["provenance"].keys()) != _PROVENANCE_KEYS:
        return None
    try:
        evidence = StructuralFailureEvidence.model_validate(dict(value))
    except (ValidationError, TypeError, ValueError):
        return None
    return evidence


def build_authoritative_structural_failure(
    workflow: Any,
    exc: Any,
    *,
    workflow_id: Any,
    workflow_revision_id: Any,
    execution_id: Any,
) -> Optional[dict[str, Any]]:
    """Return canonical typed structural evidence, or None when unverifiable.

    The exception supplies only the authoritative validator finding(s). Every
    value is checked against the actual graph snapshot and the graph
    fingerprint is recomputed from that snapshot. Any mismatch or unsupported
    classification fails closed (returns None).  The original execution error
    code is preserved; generic CONFIG_ERROR never implies a classification.
    """
    from app.engine.types import WorkflowValidationError

    if not isinstance(exc, WorkflowValidationError):
        return None
    structural = getattr(exc, "structural", None)
    findings = _parse_findings(structural)
    if not findings:
        return None
    if not isinstance(workflow, Mapping):
        return None
    if not all(
        _identifier(value)
        for value in (workflow_id, workflow_revision_id, execution_id)
    ):
        return None
    if _workflow_identity(workflow) != workflow_id:
        return None

    error_code = getattr(exc, "error_code", None)
    error_code_value = getattr(error_code, "value", error_code)
    if error_code_value != "CONFIG_ERROR":
        return None

    failed_node_ids = {finding.failed_node_id for finding in findings}
    exception_node_id = getattr(exc, "node_id", None)
    if exception_node_id not in failed_node_ids:
        return None
    exception_edge_id = getattr(exc, "edge_id", None)
    handle_findings = [
        finding
        for finding in findings
        if isinstance(
            finding, (InvalidSourceHandleFinding, InvalidTargetHandleFinding)
        )
    ]
    if handle_findings:
        if exception_edge_id is None or not any(
            finding.edge_id == exception_edge_id for finding in handle_findings
        ):
            return None
    elif exception_edge_id is not None:
        return None
    if not all(
        _verify_finding_against_graph(finding, workflow) for finding in findings
    ):
        return None

    try:
        failed_graph_fingerprint = canonical_fingerprint(dict(workflow))
    except (TypeError, ValueError, RecursionError):
        return None
    if not isinstance(failed_graph_fingerprint, str) or not _DIGEST_PATTERN.match(
        failed_graph_fingerprint
    ):
        return None

    try:
        evidence = StructuralFailureEvidence(
            workflow_id=workflow_id,
            workflow_revision_id=workflow_revision_id,
            execution_id=execution_id,
            original_error_code=error_code_value,
            failed_graph_fingerprint=failed_graph_fingerprint,
            findings=tuple(findings),
            ambiguity=expected_ambiguity(findings),
            provenance=StructuralEvidenceProvenance(),
        )
    except (ValidationError, TypeError, ValueError):
        return None
    return evidence.model_dump(mode="json", by_alias=True)


def verify_structural_failure_against_snapshot(
    value: Any, snapshot: Any
) -> bool:
    """Verify persisted structural evidence against an authoritative snapshot.

    Recomputes the failed graph fingerprint and re-checks every edge, node and
    public-port identity against the actual graph. Any mismatch fails closed.
    """
    evidence = _parse_evidence(value)
    if evidence is None:
        return False
    if not isinstance(snapshot, Mapping):
        return False
    if _workflow_identity(snapshot) != evidence.workflow_id:
        return False
    try:
        fingerprint = canonical_fingerprint(dict(snapshot))
    except (TypeError, ValueError, RecursionError):
        return False
    if not isinstance(fingerprint, str) or not _DIGEST_PATTERN.match(fingerprint):
        return False
    if evidence.failed_graph_fingerprint != fingerprint:
        return False
    return all(
        _verify_finding_against_graph(finding, snapshot)
        for finding in evidence.findings
    )


def validate_persisted_structural_failure(value: Any, receipt: Any) -> bool:
    """Check one persisted structural evidence record against its receipt.

    This verifies shape, identity binding, allowed values and provenance. The
    graph fingerprint is recomputed authoritatively before persistence and
    verified against the revision snapshot during readback; here it is bound
    into the protected receipt evidence digest.
    """
    evidence = _parse_evidence(value)
    if evidence is None:
        return False
    if (
        evidence.workflow_id != getattr(receipt, "workflow_id", None)
        or evidence.workflow_revision_id
        != getattr(receipt, "workflow_revision_id", None)
        or evidence.execution_id != getattr(receipt, "execution_id", None)
    ):
        return False
    receipt_error_code = getattr(receipt, "error_code", None)
    if receipt_error_code != evidence.original_error_code:
        return False
    failed_node_id = getattr(receipt, "failed_node_id", None)
    if failed_node_id not in {
        finding.failed_node_id for finding in evidence.findings
    }:
        return False
    return True


def strip_untrusted_report_structural_failure(report: Any) -> None:
    """Remove structural evidence supplied by a non-authoritative report.

    Structural evidence is produced only by
    :func:`build_authoritative_structural_failure` from an actual validator
    exception. Metrics attached to an engine-returned report are untrusted and
    cannot introduce or override that evidence.
    """
    metrics = getattr(report, "metrics", None)
    if metrics is None:
        return
    if isinstance(metrics, Mapping):
        if metrics.get("structural_failure") is None:
            return
        sanitized = dict(metrics)
        sanitized["structural_failure"] = None
        try:
            setattr(report, "metrics", sanitized)
        except (AttributeError, TypeError, ValueError):
            raise ValueError(
                "Untrusted report metrics cannot carry structural failure evidence."
            ) from None
        return
    if getattr(metrics, "structural_failure", None) is None:
        return
    try:
        setattr(metrics, "structural_failure", None)
    except (AttributeError, TypeError, ValueError):
        raise ValueError(
            "Untrusted report metrics cannot carry structural failure evidence."
        ) from None


def structural_failure_failed_node_ids(value: Any) -> tuple[str, ...]:
    """Return all failed node ids from validated structural evidence."""
    evidence = _parse_evidence(value)
    if evidence is None:
        return ()
    return tuple(finding.failed_node_id for finding in evidence.findings)


def structural_failure_failed_node_id(value: Any) -> Optional[str]:
    """Return the failed node id only when there is one unique finding."""
    evidence = _parse_evidence(value)
    if evidence is None or len(evidence.findings) != 1:
        return None
    return evidence.findings[0].failed_node_id


def structural_failure_edge_id(value: Any) -> Optional[str]:
    """Return the failed edge id only for one unambiguous handle finding."""
    evidence = _parse_evidence(value)
    if evidence is None or evidence.ambiguity is not FindingAmbiguity.NONE:
        return None
    finding = evidence.findings[0]
    if isinstance(finding, (InvalidSourceHandleFinding, InvalidTargetHandleFinding)):
        return finding.edge_id
    return None


def structural_failure_classification(value: Any) -> Optional[str]:
    """Return the classification only when the evidence has a unique target."""
    evidence = _parse_evidence(value)
    if evidence is None or evidence.ambiguity is not FindingAmbiguity.NONE:
        return None
    return evidence.findings[0].classification.value


def structural_failure_allows_targeted_correction(value: Any) -> bool:
    """True only for one unambiguous finding.

    This reports an evidence property. It never authorizes repair; M6 still
    requires its own GraphPermit and independent scope/policy validation.
    """
    evidence = _parse_evidence(value)
    return bool(evidence is not None and evidence.allows_targeted_correction)

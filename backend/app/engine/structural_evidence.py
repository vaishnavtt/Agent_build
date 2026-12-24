"""Authoritative Member 4 structural failure evidence.

Evidence is built only from the engine validator's typed failure record and
checked against the actual workflow graph being executed. It is never inferred
from error text, never taken from caller input, and never fabricates repair
permission (no GraphPermit fields).

Persistence status is provisional: the checkpoint carries this evidence in
generic execution ``metrics`` JSON. M1 has no approved typed trusted-only
write, persisted receipt digest binding, or authorized typed readback for it.
Until that contract is implemented and tested, this evidence is provisional
and does not authorize automatic repair.
"""

from __future__ import annotations

import re
from typing import Any, Mapping, Optional

from app.services.repair.graph_policy import fingerprint as canonical_fingerprint

STRUCTURAL_SCHEMA = "member4.structural_failure.v1"
STRUCTURAL_PRODUCER = "member4.engine.structural_validation"
STRUCTURAL_SOURCE = "authoritative_engine_graph_validator"
STRUCTURAL_STAGE = "validation"

# Persistence is provisional in generic ``metrics`` JSON. Automatic repair must
# stay withheld until Member 1 provides an approved typed trusted-only
# persistence and readback contract and tests exercise it.
STRUCTURAL_EVIDENCE_PERSISTENCE = "provisional"
STRUCTURAL_EVIDENCE_ALLOWS_AUTOMATIC_REPAIR = False

STRUCTURAL_CLASSIFICATIONS = frozenset(
    {
        "INVALID_SOURCE_HANDLE",
        "INVALID_TARGET_HANDLE",
        "DISCONNECTED_NODE",
    }
)

_PROVENANCE = {
    "producer": STRUCTURAL_PRODUCER,
    "stage": STRUCTURAL_STAGE,
    "schema": STRUCTURAL_SCHEMA,
    "source": STRUCTURAL_SOURCE,
}

_REQUIRED_KEYS = frozenset(
    {
        "schema",
        "workflow_id",
        "workflow_revision_id",
        "execution_id",
        "failed_node_id",
        "classification",
        "failed_graph_fingerprint",
        "edge_id",
        "source_node_id",
        "target_node_id",
        "source_port",
        "target_port",
        "provenance",
    }
)

_DIGEST_PATTERN = re.compile(r"^[0-9a-f]{64}$")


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


def _workflow_identity(workflow: Mapping[str, Any]) -> Any:
    workflow_id = workflow.get("id")
    if not workflow_id:
        metadata = workflow.get("metadata")
        if isinstance(metadata, Mapping):
            workflow_id = metadata.get("id")
    return workflow_id


def build_authoritative_structural_failure(
    workflow: Any,
    exc: Any,
    *,
    workflow_id: Any,
    workflow_revision_id: Any,
    execution_id: Any,
) -> Optional[dict[str, Any]]:
    """Return typed structural evidence, or None when it cannot be verified.

    The exception supplies only the validator's classification and the
    identity of the failed node/edge/ports. Every value is checked against the
    actual graph snapshot. The graph fingerprint is recomputed from that
    snapshot. Any mismatch fails closed (returns None).
    """
    structural = getattr(exc, "structural", None)
    if not isinstance(structural, Mapping):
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

    classification = structural.get("classification")
    if classification not in STRUCTURAL_CLASSIFICATIONS:
        return None

    failed_node_id = getattr(exc, "node_id", None)
    if not _identifier(failed_node_id):
        return None
    if structural.get("failed_node_id") != failed_node_id:
        return None

    nodes = workflow.get("nodes")
    edges = workflow.get("edges")
    if not isinstance(nodes, list) or not isinstance(edges, list):
        return None
    node_by_id: dict[str, Mapping[str, Any]] = {}
    for node in nodes:
        if isinstance(node, Mapping) and _identifier(node.get("id")):
            node_by_id[node["id"]] = node
    if failed_node_id not in node_by_id:
        return None

    edge_id = structural.get("edge_id")
    source_node_id = structural.get("source_node_id")
    target_node_id = structural.get("target_node_id")
    source_port = structural.get("source_port")
    target_port = structural.get("target_port")

    if classification in ("INVALID_SOURCE_HANDLE", "INVALID_TARGET_HANDLE"):
        if not _identifier(edge_id):
            return None
        edge = next(
            (
                item
                for item in edges
                if isinstance(item, Mapping) and item.get("id") == edge_id
            ),
            None,
        )
        if edge is None:
            return None
        if edge.get("source") != source_node_id or edge.get("target") != target_node_id:
            return None
        if source_node_id not in node_by_id or target_node_id not in node_by_id:
            return None
        if _named_port(edge.get("sourceHandle")) != _named_port(source_port):
            return None
        if _named_port(edge.get("targetHandle")) != _named_port(target_port):
            return None
        if classification == "INVALID_SOURCE_HANDLE":
            if failed_node_id != source_node_id or _named_port(source_port) is None:
                return None
            declared = _declared_handles(
                node_by_id[source_node_id], "outputHandles"
            )
            if declared is None or _named_port(source_port) in declared:
                return None
        else:
            if failed_node_id != target_node_id or _named_port(target_port) is None:
                return None
            declared = _declared_handles(node_by_id[target_node_id], "inputHandles")
            if declared is None or _named_port(target_port) in declared:
                return None
    else:
        # DISCONNECTED_NODE: no edge exists for the failed node.
        if len(node_by_id) <= 1:
            return None
        if any(
            value is not None
            for value in (edge_id, source_node_id, target_node_id, source_port, target_port)
        ):
            return None
        for edge in edges:
            if not isinstance(edge, Mapping):
                return None
            if edge.get("source") == failed_node_id or edge.get("target") == failed_node_id:
                return None

    try:
        failed_graph_fingerprint = canonical_fingerprint(dict(workflow))
    except (TypeError, ValueError, RecursionError):
        return None
    if not _DIGEST_PATTERN.match(failed_graph_fingerprint):
        return None

    return {
        "schema": STRUCTURAL_SCHEMA,
        "workflow_id": workflow_id,
        "workflow_revision_id": workflow_revision_id,
        "execution_id": execution_id,
        "failed_node_id": failed_node_id,
        "classification": classification,
        "failed_graph_fingerprint": failed_graph_fingerprint,
        "edge_id": edge_id,
        "source_node_id": source_node_id,
        "target_node_id": target_node_id,
        "source_port": _named_port(source_port),
        "target_port": _named_port(target_port),
        "provenance": dict(_PROVENANCE),
    }


def verify_structural_failure_against_snapshot(
    value: Any, snapshot: Any
) -> bool:
    """Verify a persisted structural record against an authoritative snapshot.

    Recomputes the failed graph fingerprint and re-checks edge, node and
    named-port identity against the actual graph. Any mismatch fails closed.
    """
    if not isinstance(value, Mapping) or not isinstance(snapshot, Mapping):
        return False
    if not all(key in value for key in _REQUIRED_KEYS):
        return False
    if _workflow_identity(snapshot) != value.get("workflow_id"):
        return False
    classification = value.get("classification")
    if classification not in STRUCTURAL_CLASSIFICATIONS:
        return False
    failed_node_id = value.get("failed_node_id")
    if not _identifier(failed_node_id):
        return False
    try:
        fingerprint = canonical_fingerprint(dict(snapshot))
    except (TypeError, ValueError, RecursionError):
        return False
    if value.get("failed_graph_fingerprint") != fingerprint:
        return False

    nodes = snapshot.get("nodes")
    edges = snapshot.get("edges")
    if not isinstance(nodes, list) or not isinstance(edges, list):
        return False
    node_by_id: dict[str, Mapping[str, Any]] = {}
    for node in nodes:
        if isinstance(node, Mapping) and _identifier(node.get("id")):
            node_by_id[node["id"]] = node
    if failed_node_id not in node_by_id:
        return False

    edge_id = value.get("edge_id")
    source_node_id = value.get("source_node_id")
    target_node_id = value.get("target_node_id")
    source_port = value.get("source_port")
    target_port = value.get("target_port")

    if classification in ("INVALID_SOURCE_HANDLE", "INVALID_TARGET_HANDLE"):
        if not _identifier(edge_id):
            return False
        edge = next(
            (
                item
                for item in edges
                if isinstance(item, Mapping) and item.get("id") == edge_id
            ),
            None,
        )
        if edge is None:
            return False
        if edge.get("source") != source_node_id or edge.get("target") != target_node_id:
            return False
        if source_node_id not in node_by_id or target_node_id not in node_by_id:
            return False
        if _named_port(edge.get("sourceHandle")) != _named_port(source_port):
            return False
        if _named_port(edge.get("targetHandle")) != _named_port(target_port):
            return False
        if classification == "INVALID_SOURCE_HANDLE":
            if failed_node_id != source_node_id or _named_port(source_port) is None:
                return False
            declared = _declared_handles(node_by_id[source_node_id], "outputHandles")
            if declared is None or _named_port(source_port) in declared:
                return False
        else:
            if failed_node_id != target_node_id or _named_port(target_port) is None:
                return False
            declared = _declared_handles(node_by_id[target_node_id], "inputHandles")
            if declared is None or _named_port(target_port) in declared:
                return False
        return True

    if len(node_by_id) <= 1:
        return False
    if any(
        item is not None
        for item in (edge_id, source_node_id, target_node_id, source_port, target_port)
    ):
        return False
    for edge in edges:
        if not isinstance(edge, Mapping):
            return False
        if edge.get("source") == failed_node_id or edge.get("target") == failed_node_id:
            return False
    return True


def validate_persisted_structural_failure(
    value: Any, receipt: Any
) -> bool:
    """Check one persisted structural evidence record against its receipt.

    This verifies shape, identity binding, allowed values and provenance. The
    graph fingerprint itself is recomputed authoritatively before persistence;
    here it is bound into the protected receipt evidence digest.
    """
    if not isinstance(value, Mapping):
        return False
    if set(value.keys()) != _REQUIRED_KEYS:
        return False
    if value.get("schema") != STRUCTURAL_SCHEMA:
        return False
    if value.get("provenance") != _PROVENANCE:
        return False
    if not all(
        _identifier(value.get(key))
        for key in ("workflow_id", "workflow_revision_id", "execution_id", "failed_node_id")
    ):
        return False
    if (
        value.get("workflow_id") != getattr(receipt, "workflow_id", None)
        or value.get("workflow_revision_id")
        != getattr(receipt, "workflow_revision_id", None)
        or value.get("execution_id") != getattr(receipt, "execution_id", None)
        or value.get("failed_node_id") != getattr(receipt, "failed_node_id", None)
    ):
        return False
    classification = value.get("classification")
    if classification not in STRUCTURAL_CLASSIFICATIONS:
        return False
    fingerprint = value.get("failed_graph_fingerprint")
    if not isinstance(fingerprint, str) or not _DIGEST_PATTERN.match(fingerprint):
        return False

    edge_id = value.get("edge_id")
    source_node_id = value.get("source_node_id")
    target_node_id = value.get("target_node_id")
    source_port = value.get("source_port")
    target_port = value.get("target_port")

    if classification in ("INVALID_SOURCE_HANDLE", "INVALID_TARGET_HANDLE"):
        if not all(
            _identifier(item)
            for item in (edge_id, source_node_id, target_node_id, value["failed_node_id"])
        ):
            return False
        if source_port is not None and not _identifier(source_port):
            return False
        if target_port is not None and not _identifier(target_port):
            return False
        if classification == "INVALID_SOURCE_HANDLE":
            if source_port is None or value["failed_node_id"] != source_node_id:
                return False
        else:
            if target_port is None or value["failed_node_id"] != target_node_id:
                return False
        return True

    # DISCONNECTED_NODE has no edge or named ports.
    return all(
        item is None
        for item in (edge_id, source_node_id, target_node_id, source_port, target_port)
    )

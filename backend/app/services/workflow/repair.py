"""
Repair utilities for Member 3 workflows.
Provides an allow-list of safe repair operations and a validator that can be used by
Member 6 (or any external caller) before applying a self-repair patch.
The validator is deliberately strict - only operations listed in `ALLOWED_REPAIR_OPERATIONS`
are permitted.
"""

from copy import deepcopy
import hashlib
import json
from typing import Any, Dict, List

from app.schemas.workflow import WorkflowBase, WorkflowEdgeSchema, WorkflowNodeSchema
from app.services.workflow.modifier import workflow_modifier
from app.services.workflow.versioning import increment_version

# ---------------------------------------------------------------------------
# Allow-list of permitted repair operations (must stay in sync with WorkflowModifier.apply_patch)
# ---------------------------------------------------------------------------
ALLOWED_REPAIR_OPERATIONS: List[str] = [
    "update_configs",
    "add_nodes",
    "remove_nodes",
    "add_edges",
    "remove_edges",
    "bump_version",
]

_PATCH_METADATA_KEYS = {"base_workflow", "expected_digest", "approved_policy", "provenance"}


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------

def _extract_added_node_spec(item: Any) -> Dict[str, Any]:
    """Extract the inner node dictionary from an `add_nodes` patch entry."""
    if not isinstance(item, dict):
        raise ValueError("Each 'add_nodes' entry must be a dict.")
    if "node" in item:
        if not isinstance(item["node"], dict):
            raise ValueError("Each 'add_nodes' entry 'node' value must be a dict.")
        return item["node"]
    return item


def _validate_structure(patch: Dict[str, Any]) -> None:
    """Validate the high-level structure of a repair patch.

    Raises:
        ValueError: If the patch contains disallowed keys or malformed values.
    """
    if not isinstance(patch, dict):
        raise ValueError("Repair patch must be a dictionary.")

    for key, value in patch.items():
        if key not in ALLOWED_REPAIR_OPERATIONS and key not in _PATCH_METADATA_KEYS:
            raise ValueError(
                f"Repair operation '{key}' is not allowed. Allowed operations are: {ALLOWED_REPAIR_OPERATIONS}."
            )

        if key in {"update_configs", "add_nodes", "remove_nodes", "add_edges", "remove_edges"}:
            if not isinstance(value, list):
                raise ValueError(f"Value for '{key}' must be a list of specifications.")

        if key == "update_configs":
            for item in value:
                if not isinstance(item, dict) or "node_id" not in item or "config" not in item:
                    raise ValueError(
                        "Each 'update_configs' entry must contain 'node_id' and 'config' keys."
                    )
                if not isinstance(item["node_id"], str) or not item["node_id"]:
                    raise ValueError("'node_id' in 'update_configs' must be a non-empty string.")
                if not isinstance(item["config"], dict):
                    raise ValueError("'config' value in 'update_configs' must be a dict.")

        elif key == "add_nodes":
            for item in value:
                node_spec = _extract_added_node_spec(item)
                if "config" in node_spec and node_spec["config"] is not None and not isinstance(node_spec["config"], dict):
                    raise ValueError("'config' value in 'add_nodes' must be a dict.")

        elif key == "remove_nodes":
            for node_id in value:
                if not isinstance(node_id, str) or not node_id:
                    raise ValueError("Each 'remove_nodes' entry must be a non-empty node_id string.")

        elif key == "add_edges":
            for item in value:
                if not isinstance(item, dict) or "source" not in item or "target" not in item:
                    raise ValueError("Each 'add_edges' entry must be a dict containing 'source' and 'target'.")

        elif key == "remove_edges":
            for edge_id in value:
                if not isinstance(edge_id, str) or not edge_id:
                    raise ValueError("Each 'remove_edges' entry must be a non-empty edge_id string.")

        elif key == "bump_version":
            if value not in ("major", "minor", "patch"):
                raise ValueError("'bump_version' must be one of 'major', 'minor', 'patch'.")


def validate_repair_patch(patch: Dict[str, Any]) -> None:
    """Compatibility wrapper for legacy callers.

    Historically callers imported ``validate_repair_patch`` which performed the same
    structural checks as ``_validate_structure``.
    """
    _validate_structure(patch)


def _validate_approved_policy(approved_policy: Any) -> Dict[str, Any]:
    """Validate approved_policy structure and return normalized components."""
    if approved_policy is None:
        raise ValueError("An approved_policy dict must be supplied in the repair patch.")
    if not isinstance(approved_policy, dict):
        raise ValueError("approved_policy must be a dict containing 'operations' and 'config_fields'.")

    if "operations" not in approved_policy:
        raise ValueError("approved_policy must be a dict containing an 'operations' list.")
    operations = approved_policy["operations"]
    if not isinstance(operations, list):
        raise ValueError("approved_policy['operations'] must be a list of permitted operation names.")
    for op in operations:
        if not isinstance(op, str) or op not in ALLOWED_REPAIR_OPERATIONS:
            raise ValueError(
                f"approved_policy['operations'] contains invalid operation '{op}'. "
                f"Allowed operations are: {ALLOWED_REPAIR_OPERATIONS}."
            )

    if "config_fields" not in approved_policy:
        raise ValueError("approved_policy must be a dict containing a 'config_fields' dict.")
    config_fields = approved_policy["config_fields"]
    if not isinstance(config_fields, dict):
        raise ValueError("approved_policy['config_fields'] must be a dict mapping node types to field lists.")
    for node_type, fields in config_fields.items():
        if not isinstance(node_type, str) or not node_type:
            raise ValueError("approved_policy['config_fields'] keys must be non-empty node type strings.")
        if not isinstance(fields, list) or not all(isinstance(f, str) and f for f in fields):
            raise ValueError(
                f"approved_policy['config_fields']['{node_type}'] must be a list of non-empty field names."
            )

    return {
        "operations": set(operations),
        "config_fields": {k: set(v) for k, v in config_fields.items()},
    }


def _config_to_dict(cfg: Any) -> Dict[str, Any]:
    """Normalize a workflow configuration object or dict for invariance comparison."""
    if cfg is None:
        return {}
    if hasattr(cfg, "model_dump"):
        return cfg.model_dump()
    if hasattr(cfg, "dict"):
        return cfg.dict()
    if isinstance(cfg, dict):
        return dict(cfg)
    raise ValueError("Workflow configuration must be a valid configuration schema or dict.")


def _validate_protected_workflow_metadata(base_wf: Any, updated_wf: Any) -> None:
    """Reject unauthorized modifications to protected workflow-level metadata and configuration."""
    for attr in ("name", "description", "id", "is_active", "created_at", "updated_at", "requirements_baseline"):
        if getattr(updated_wf, attr, None) != getattr(base_wf, attr, None):
            raise ValueError(f"Protected workflow field '{attr}' cannot be modified by repair.")

    base_tags = list(getattr(base_wf, "tags", None) or [])
    updated_tags = list(getattr(updated_wf, "tags", None) or [])
    if updated_tags != base_tags:
        raise ValueError("Protected workflow field 'tags' cannot be modified by repair.")

    base_cfg = _config_to_dict(getattr(base_wf, "configuration", None))
    updated_cfg = _config_to_dict(getattr(updated_wf, "configuration", None))
    if updated_cfg != base_cfg:
        changed_cfg_keys = [
            k for k in sorted(set(base_cfg) | set(updated_cfg)) if base_cfg.get(k) != updated_cfg.get(k)
        ]
        raise ValueError(
            f"Protected workflow configuration field(s) {changed_cfg_keys} cannot be modified by repair."
        )


def _compute_digest(workflow: Any) -> str:
    """Compute a deterministic SHA-256 digest of a workflow."""
    payload = workflow.model_dump() if hasattr(workflow, "model_dump") else workflow.dict()
    serialized = json.dumps(payload, sort_keys=True)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Public API - apply_repair
# ---------------------------------------------------------------------------

def apply_repair(patch: Dict[str, Any], modifier: Any) -> Any:
    """Validate and apply a repair patch safely.

    Required keys in ``patch``:
        - ``base_workflow``: the immutable workflow to be repaired.
        - ``approved_policy``: policy dict with ``operations`` (list) and ``config_fields`` (dict).
        - ``provenance``: non-empty string describing the source of the repair request.
        - any of the allowed repair operations (see ``ALLOWED_REPAIR_OPERATIONS``).
    Optional keys:
        - ``expected_digest``: SHA-256 digest of ``base_workflow`` for stale-check protection.

    Returns a *candidate* workflow (deep-copied and patched) without persisting it.
    """
    # ---- 1. Structural validation of the patch itself ----
    _validate_structure(patch)

    # ---- 2. Mandatory fields and policy enforcement ----
    base_wf = patch.get("base_workflow")
    if base_wf is None:
        raise ValueError("A base workflow must be explicitly provided via the 'base_workflow' key.")
    if not isinstance(base_wf, WorkflowBase):
        raise ValueError("base_workflow must be a WorkflowBase instance.")

    policy = _validate_approved_policy(patch.get("approved_policy"))
    allowed_ops_by_policy = policy["operations"]
    policy_config_fields = policy["config_fields"]

    requested_ops = {k for k in ALLOWED_REPAIR_OPERATIONS if patch.get(k)}
    if not requested_ops.issubset(allowed_ops_by_policy):
        unauthorized = requested_ops - allowed_ops_by_policy
        raise ValueError(f"Repair operation(s) {unauthorized} not authorized by approved_policy.")

    provenance = patch.get("provenance")
    if not isinstance(provenance, str) or not provenance.strip():
        raise ValueError("Patch must include a non-empty 'provenance' string for audit purposes.")

    # ---- 3. Optional digest verification (stale-check) ----
    expected_digest = patch.get("expected_digest")
    if expected_digest is not None:
        actual_digest = _compute_digest(base_wf)
        if actual_digest != expected_digest:
            raise ValueError(
                f"Base workflow digest mismatch: expected {expected_digest}, got {actual_digest}."
            )

    # ---- 4. Pre-validate node/edge references and supplied config keys ----
    base_nodes_by_id = {n.id: n for n in getattr(base_wf, "nodes", [])}
    existing_node_ids = set(base_nodes_by_id.keys())
    base_edges_by_id = {e.id: e for e in getattr(base_wf, "edges", [])}
    existing_edge_ids = set(base_edges_by_id.keys())

    added_node_specs: dict[str, WorkflowNodeSchema] = {}
    for item in patch.get("add_nodes", []):
        node_spec = _extract_added_node_spec(item)
        node_id = node_spec.get("id")
        if not isinstance(node_id, str) or not node_id:
            raise ValueError("Each 'add_nodes' entry must contain a non-empty 'id' field.")
        if node_id in existing_node_ids or node_id in added_node_specs:
            raise ValueError(f"Duplicate or conflicting node id '{node_id}' in 'add_nodes'.")

        supplied_cfg = node_spec.get("config") or {}
        node_type = node_spec.get("type")
        allowed_fields = policy_config_fields.get(node_type, set()) if isinstance(node_type, str) else set()
        for key in supplied_cfg:
            if key not in allowed_fields:
                raise ValueError(f"Config field '{key}' on new node '{node_id}' not authorized by policy")
        added_node_specs[node_id] = WorkflowNodeSchema.model_validate(node_spec)

    for entry in patch.get("update_configs", []):
        node_id = entry.get("node_id")
        if node_id not in existing_node_ids:
            raise ValueError(f"Patch references unknown node_id '{node_id}'.")
        base_node = base_nodes_by_id[node_id]
        allowed_fields = policy_config_fields.get(getattr(base_node, "type", None), set())
        for key in entry["config"]:
            if key not in allowed_fields:
                raise ValueError(f"Config field '{key}' on node '{node_id}' not authorized by policy")

    for node_id in patch.get("remove_nodes", []):
        if node_id not in existing_node_ids:
            raise ValueError(f"Patch references unknown node_id '{node_id}'.")

    known_nodes = {**base_nodes_by_id, **added_node_specs}
    requested_edges = []
    for entry in patch.get("add_edges", []):
        for endpoint in ("source", "target"):
            node_id = entry[endpoint]
            if not isinstance(node_id, str) or node_id not in known_nodes:
                raise ValueError(f"Edge {endpoint} '{node_id}' does not exist in base workflow or added nodes.")
        edge = WorkflowEdgeSchema.model_validate(entry)
        for field, handle, declared in (
            ("sourceHandle", edge.sourceHandle, known_nodes[edge.source].outputHandles),
            ("targetHandle", edge.targetHandle, known_nodes[edge.target].inputHandles),
        ):
            if handle is not None and (not handle or handle not in (declared or [])):
                raise ValueError(f"Edge '{edge.id}' has unknown {field} '{handle}'.")
        requested_edges.append(edge)

    for edge_id in patch.get("remove_edges", []):
        if edge_id not in existing_edge_ids:
            raise ValueError(f"Patch references unknown edge_id '{edge_id}'.")

    # Pass only operations, isolated from the caller and the authorization evidence.
    operations = deepcopy({key: patch[key] for key in ALLOWED_REPAIR_OPERATIONS if key in patch})
    try:
        updated_wf, _ = modifier.apply_patch(deepcopy(base_wf), operations)
    except Exception as e:
        raise ValueError(str(e)) from e

    if not isinstance(updated_wf, WorkflowBase):
        raise ValueError("Repair modifier must return a WorkflowBase candidate.")

    # Inspect the candidate itself rather than trusting a modifier's diff report.
    updated_node_ids = {n.id for n in getattr(updated_wf, "nodes", [])}
    actual_added_nodes = updated_node_ids - existing_node_ids
    actual_removed_nodes = existing_node_ids - updated_node_ids
    allowed_removed_nodes = set(patch.get("remove_nodes", []))

    unexpected_added = actual_added_nodes - added_node_specs.keys()
    unexpected_removed = actual_removed_nodes - allowed_removed_nodes
    if unexpected_added:
        raise ValueError(f"Unexpected nodes added: {sorted(unexpected_added)}")
    if unexpected_removed:
        raise ValueError(f"Unexpected nodes removed: {sorted(unexpected_removed)}")

    def edge_key(e: Any):
        return (
            e.id,
            getattr(e, "source", None),
            getattr(e, "target", None),
            getattr(e, "sourceHandle", None),
            getattr(e, "targetHandle", None),
            getattr(e, "condition", None),
        )

    base_edge_keys = {edge_key(e) for e in getattr(base_wf, "edges", [])}
    updated_edge_keys = {edge_key(e) for e in getattr(updated_wf, "edges", [])}
    added_edge_keys = updated_edge_keys - base_edge_keys
    removed_edge_keys = base_edge_keys - updated_edge_keys

    allowed_added_edges = {edge_key(edge) for edge in requested_edges}
    explicitly_removed_edge_ids = set(patch.get("remove_edges", []))
    cascade_removed_edge_ids = {
        e.id
        for e in getattr(base_wf, "edges", [])
        if e.source in allowed_removed_nodes or e.target in allowed_removed_nodes
    }
    allowed_removed_edges = {
        edge_key(base_edges_by_id[eid])
        for eid in (explicitly_removed_edge_ids | cascade_removed_edge_ids)
        if eid in base_edges_by_id
    }

    unexpected_added_edges = added_edge_keys - allowed_added_edges
    unexpected_removed_edges = removed_edge_keys - allowed_removed_edges
    if unexpected_added_edges:
        raise ValueError(f"Unexpected edges added: {unexpected_added_edges}")
    if unexpected_removed_edges:
        raise ValueError(f"Unexpected edges removed: {unexpected_removed_edges}")
    if allowed_added_edges - updated_edge_keys:
        raise ValueError("Repair candidate is missing a requested connection.")

    _validate_protected_workflow_metadata(base_wf, updated_wf)
    if updated_wf.version != increment_version(base_wf.version, bump=patch.get("bump_version", "patch")):
        raise ValueError("Unexpected workflow version after repair.")

    # Validate existing-node structure and resulting node configurations against policy whitelist
    for node in getattr(updated_wf, "nodes", []):
        base_node = base_nodes_by_id.get(node.id)
        node_type = getattr(node, "type", None)
        if not isinstance(node_type, str) or not node_type:
            raise ValueError(f"Node '{node.id}' has invalid or missing type '{node_type}'.")

        raw_cfg = getattr(node, "config", {})
        if raw_cfg is None:
            updated_cfg: Dict[str, Any] = {}
        elif isinstance(raw_cfg, dict):
            updated_cfg = raw_cfg
        else:
            raise ValueError(f"Node '{node.id}' config must be a dict.")

        allowed_fields = policy_config_fields.get(node_type, set())
        if base_node is None:
            if node.model_dump(exclude={"config"}) != added_node_specs[node.id].model_dump(exclude={"config"}):
                raise ValueError(f"Unexpected structure on new node '{node.id}'.")
            for key in updated_cfg:
                if key not in allowed_fields:
                    raise ValueError(f"Config field '{key}' on new node '{node.id}' not authorized by policy")
            continue

        if node_type != getattr(base_node, "type", None):
            raise ValueError(f"Protected field 'type' on existing node '{node.id}' cannot be modified by repair.")
        for attr in ("name", "position"):
            if getattr(node, attr) != getattr(base_node, attr):
                raise ValueError(f"Protected field '{attr}' on existing node '{node.id}' cannot be modified by repair.")
        if list(getattr(node, "inputHandles", None) or []) != list(getattr(base_node, "inputHandles", None) or []):
            raise ValueError(
                f"Protected field 'inputHandles' on existing node '{node.id}' cannot be modified by repair."
            )
        if list(getattr(node, "outputHandles", None) or []) != list(getattr(base_node, "outputHandles", None) or []):
            raise ValueError(
                f"Protected field 'outputHandles' on existing node '{node.id}' cannot be modified by repair."
            )

        base_cfg = getattr(base_node, "config", {}) or {}
        changed_keys = {
            k for k in updated_cfg
            if k not in base_cfg
            or json.dumps(base_cfg[k], sort_keys=True) != json.dumps(updated_cfg[k], sort_keys=True)
        }
        removed_keys = {k for k in base_cfg if k not in updated_cfg}
        for key in changed_keys | removed_keys:
            if key not in allowed_fields:
                raise ValueError(f"Config field '{key}' on node '{node.id}' not authorized by policy")

    workflow_modifier.validate_modification(updated_wf)
    retained_nodes = existing_node_ids & updated_node_ids
    if [n.id for n in base_wf.nodes if n.id in retained_nodes] != [
        n.id for n in updated_wf.nodes if n.id in retained_nodes
    ]:
        raise ValueError("Unexpected order change for existing nodes.")
    retained_edges = base_edge_keys & updated_edge_keys
    if [edge_key(e) for e in base_wf.edges if edge_key(e) in retained_edges] != [
        edge_key(e) for e in updated_wf.edges if edge_key(e) in retained_edges
    ]:
        raise ValueError("Unexpected order change for existing connections.")
    return updated_wf

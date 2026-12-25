from collections import defaultdict, deque
from typing import Dict, Any, List, Set, Optional, Tuple
from app.engine.types import (
    WorkflowValidationError,
    CycleDetectedError,
)


def normalize_node(node: Dict[str, Any]) -> Dict[str, Any]:
    """Normalizes both canonical and React Flow (Member 3/Frontend) node payloads."""
    data = node.get("data") if isinstance(node.get("data"), dict) else {}
    raw_type = node.get("type")
    if not raw_type or raw_type == "customWorkflow":
        node_type = data.get("componentType") or raw_type or "Unknown"
    else:
        node_type = raw_type

    node_name = node.get("name") or data.get("label") or node.get("id", "")
    config = node.get("config")
    if not isinstance(config, dict) or not config:
        config = data.get("config") if isinstance(data.get("config"), dict) else {}

    return {
        **node,
        "type": node_type,
        "name": node_name,
        "config": config,
    }


def _declared_handles(node: Dict[str, Any], key: str) -> Optional[List[str]]:
    """Return non-empty declared handles from top-level node or React Flow data, or None."""
    handles = node.get(key)
    if not isinstance(handles, list) or not handles:
        data = node.get("data")
        if isinstance(data, dict):
            handles = data.get(key)
    if isinstance(handles, list) and len(handles) > 0:
        return [str(h) for h in handles]
    return None


def _required_ports(
    node: Dict[str, Any], handles_key: str, defaults_key: str
) -> List[str]:
    """Return authoritative required public ports for one connection direction."""
    declared = _declared_handles(node, handles_key)
    if declared:
        return declared
    node_type = node.get("type")
    try:
        from app.services.validation.node_catalog import get_node_definition

        definition = get_node_definition(node_type if isinstance(node_type, str) else None)
    except Exception:
        definition = None
    if isinstance(definition, dict):
        defaults = definition.get(defaults_key)
        if isinstance(defaults, list):
            return [str(item) for item in defaults if isinstance(item, str) and item.strip()]
    return []


def _structural_edge_id(edge: Dict[str, Any]) -> Optional[str]:
    """Return a public identifier only for a real stable edge id, else None."""
    edge_id = edge.get("id")
    if (
        isinstance(edge_id, str)
        and edge_id
        and edge_id == edge_id.strip()
        and len(edge_id) <= 128
    ):
        return edge_id
    return None


class WorkflowGraph:
    """Interprets workflow graph topology, detects cycles, and determines execution order."""

    def __init__(self, nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]]):
        self.nodes = {n["id"]: normalize_node(n) for n in nodes if "id" in n}
        self.edges = edges
        self._validate_structure(nodes, edges)
        self.in_edges: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        self.out_edges: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        self._build_adjacency()

    def _validate_structure(self, nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]]) -> None:
        if not nodes:
            raise WorkflowValidationError("Workflow must contain at least one node.")

        node_ids = set()
        for node in nodes:
            node_id = node.get("id")
            if not node_id:
                raise WorkflowValidationError("Every node in the workflow must have a valid 'id'.")
            if node_id in node_ids:
                raise WorkflowValidationError(f"Duplicate node id '{node_id}' found in workflow.")
            node_ids.add(node_id)

        seen_edge_ids: Set[str] = set()
        for edge in edges:
            edge_id = edge.get("id")
            structural_edge_id = _structural_edge_id(edge)
            if edge_id is not None and str(edge_id).strip():
                edge_id_str = str(edge_id)
                if edge_id_str in seen_edge_ids:
                    raise WorkflowValidationError(
                        f"Duplicate edge id '{edge_id_str}' found in workflow.",
                        edge_id=edge_id_str,
                    )
                seen_edge_ids.add(edge_id_str)

            source = edge.get("source")
            target = edge.get("target")
            if not source or not target:
                raise WorkflowValidationError(f"Edge '{edge.get('id', 'unknown')}' missing source or target.")
            if source not in self.nodes:
                raise WorkflowValidationError(
                    f"Edge source '{source}' does not exist in workflow nodes."
                )
            if target not in self.nodes:
                raise WorkflowValidationError(
                    f"Edge target '{target}' does not exist in workflow nodes."
                )

            source_handle = edge.get("sourceHandle")
            if source_handle is not None and str(source_handle).strip():
                declared_out = _declared_handles(self.nodes[source], "outputHandles")
                if declared_out is not None and str(source_handle) not in declared_out:
                    structural = None
                    if structural_edge_id is not None:
                        structural = {
                            "classification": "INVALID_SOURCE_HANDLE",
                            "failed_node_id": source,
                            "edge_id": structural_edge_id,
                            "source_node_id": source,
                            "target_node_id": target,
                            "source_port": str(source_handle),
                            "target_port": str(edge.get("targetHandle"))
                            if edge.get("targetHandle") is not None
                            and str(edge.get("targetHandle")).strip()
                            else None,
                            "handle_side": "source",
                            "observed_handle": str(source_handle),
                        }
                    raise WorkflowValidationError(
                        f"Edge '{edge.get('id', 'unknown')}' references unknown sourceHandle "
                        f"'{source_handle}' on node '{source}'. Valid outputHandles: {declared_out}.",
                        node_id=source,
                        edge_id=str(edge_id) if edge_id is not None else None,
                        structural=structural,
                    )

            target_handle = edge.get("targetHandle")
            if target_handle is not None and str(target_handle).strip():
                declared_in = _declared_handles(self.nodes[target], "inputHandles")
                if declared_in is not None and str(target_handle) not in declared_in:
                    structural = None
                    if structural_edge_id is not None:
                        structural = {
                            "classification": "INVALID_TARGET_HANDLE",
                            "failed_node_id": target,
                            "edge_id": structural_edge_id,
                            "source_node_id": source,
                            "target_node_id": target,
                            "source_port": str(source_handle)
                            if source_handle is not None and str(source_handle).strip()
                            else None,
                            "target_port": str(target_handle),
                            "handle_side": "target",
                            "observed_handle": str(target_handle),
                        }
                    raise WorkflowValidationError(
                        f"Edge '{edge.get('id', 'unknown')}' references unknown targetHandle "
                        f"'{target_handle}' on node '{target}'. Valid inputHandles: {declared_in}.",
                        node_id=target,
                        edge_id=str(edge_id) if edge_id is not None else None,
                        structural=structural,
                    )

        if len(self.nodes) > 1:
            incoming_nodes: Set[str] = set()
            outgoing_nodes: Set[str] = set()
            for edge in edges:
                outgoing_nodes.add(edge["source"])
                incoming_nodes.add(edge["target"])
            disconnected_nodes = [
                node_id
                for node_id in self.nodes
                if node_id not in incoming_nodes and node_id not in outgoing_nodes
            ]
            if disconnected_nodes:
                # A missing connection is reported only when the validator can
                # establish one authoritative public required port for the
                # direction. Incoming (target-side) requirements take priority
                # over outgoing requirements for deterministic diagnostics.
                candidates = []
                for direction, handles_key, defaults_key, side_nodes in (
                    ("incoming", "inputHandles", "defaultInputs", incoming_nodes),
                    ("outgoing", "outputHandles", "defaultOutputs", outgoing_nodes),
                ):
                    for node_id in disconnected_nodes:
                        if node_id in side_nodes:
                            continue
                        required = _required_ports(
                            self.nodes[node_id], handles_key, defaults_key
                        )
                        if len(required) == 1:
                            candidates.append((node_id, direction, required[0]))
                    if candidates:
                        break
                if candidates:
                    node_id, direction, required_port = candidates[0]
                    raise WorkflowValidationError(
                        f"Node '{node_id}' is missing a required {direction} "
                        f"connection on public port '{required_port}' in multi-node workflow.",
                        node_id=node_id,
                        structural={
                            "classification": "MISSING_REQUIRED_CONNECTION",
                            "failed_node_id": node_id,
                            "connection_direction": direction,
                            "required_port": required_port,
                        },
                    )
                # No unambiguous required-port identity: keep the existing
                # CONFIG_ERROR failure, but do not invent structural evidence.
                node_id = disconnected_nodes[0]
                raise WorkflowValidationError(
                    f"Disconnected / orphaned node '{node_id}' has no incoming or outgoing "
                    "connections in multi-node workflow.",
                    node_id=node_id,
                )

    def _build_adjacency(self) -> None:
        for edge in self.edges:
            src = edge["source"]
            tgt = edge["target"]
            self.out_edges[src].append(edge)
            self.in_edges[tgt].append(edge)

    def get_topological_order(self) -> List[str]:
        """Kahn's algorithm for topological sorting and cycle detection."""
        in_degree: Dict[str, int] = {node_id: 0 for node_id in self.nodes}
        for edge in self.edges:
            in_degree[edge["target"]] += 1

        queue = deque([node_id for node_id, degree in in_degree.items() if degree == 0])
        order = []

        while queue:
            node_id = queue.popleft()
            order.append(node_id)

            for edge in self.out_edges[node_id]:
                target = edge["target"]
                in_degree[target] -= 1
                if in_degree[target] == 0:
                    queue.append(target)

        if len(order) < len(self.nodes):
            unprocessed = [nid for nid, deg in in_degree.items() if deg > 0]
            raise CycleDetectedError(
                f"Cyclic workflow dependencies detected. Involved nodes: {unprocessed}"
            )

        return order

    def get_incoming_data(
        self,
        node_id: str,
        node_outputs: Dict[str, Any],
        skipped_nodes: Optional[Set[str]] = None,
    ) -> Dict[str, Any]:
        """Maps output data from active (non-skipped) upstream nodes to the current node's input payload."""
        incoming = self.in_edges.get(node_id, [])
        combined: Dict[str, Any] = {}
        skipped = skipped_nodes or set()

        for edge in incoming:
            src = edge["source"]
            if src in skipped or src not in node_outputs:
                continue

            source_output = node_outputs[src]
            source_handle = edge.get("sourceHandle")
            target_handle = edge.get("targetHandle")

            if source_handle and isinstance(source_output, dict) and source_handle in source_output:
                val = source_output[source_handle]
            else:
                val = source_output

            if target_handle:
                combined[target_handle] = val
                if isinstance(val, dict):
                    for k, v in val.items():
                        if k not in combined:
                            combined[k] = v
                elif "output" not in combined and target_handle in ("input", "prompt", "context", "params"):
                    combined["output"] = val
            elif isinstance(val, dict):
                for k, v in val.items():
                    if k not in combined:
                        combined[k] = v
                combined[src] = val
            else:
                combined[src] = val
                if "input" not in combined:
                    combined["input"] = val
                if "output" not in combined:
                    combined["output"] = val

        return combined

    def determine_skipped_nodes_for_condition(
        self,
        condition_node_id: str,
        taken_branch: str,
        existing_skipped: Optional[Set[str]] = None,
        untaken_edges_registry: Optional[Set[Tuple[str, str, Optional[str]]]] = None,
    ) -> Set[str]:
        """Identifies downstream nodes that must be SKIPPED because an untaken branch was chosen.

        Properly preserves join (diamond) nodes that remain reachable via at least one active/taken edge.
        """
        untaken_keys: Set[Tuple[str, str, Optional[str]]] = set(untaken_edges_registry or set())
        for edge in self.out_edges.get(condition_node_id, []):
            edge_branch = edge.get("sourceHandle") or edge.get("condition")
            if edge_branch is not None and str(edge_branch).lower() != str(taken_branch).lower():
                edge_key = (edge["source"], edge["target"], edge.get("id"))
                untaken_keys.add(edge_key)
                if untaken_edges_registry is not None:
                    untaken_edges_registry.add(edge_key)

        skipped: Set[str] = set(existing_skipped or set())
        topo_order = self.get_topological_order()
        cond_idx = topo_order.index(condition_node_id)

        for node_id in topo_order[cond_idx + 1 :]:
            if node_id in skipped:
                continue
            in_edges = self.in_edges.get(node_id, [])
            if not in_edges:
                continue

            all_incoming_inactive = True
            for edge in in_edges:
                edge_key = (edge["source"], edge["target"], edge.get("id"))
                if edge_key not in untaken_keys and edge["source"] not in skipped:
                    all_incoming_inactive = False
                    break

            if all_incoming_inactive:
                skipped.add(node_id)

        return skipped

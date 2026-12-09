"""Preflight for explicitly identified Member 2 execution-plan responses.

The caller must select the official producer ingress before invoking this
helper. Legacy plans use the existing generator path. This module does not
dispatch requests, instantiate a workflow, or write to storage.
"""

from typing import Any

from app.services.workflow.components import component_library


def validate_official_plan(plan: dict[str, Any]) -> None:
    """Validate raw readiness and the declared task and connection references."""
    if not (
        plan.get("schema_version") == plan.get("contract_version") == "1.1.0"
        and plan.get("status") == plan.get("plan_state") == "ready"
        and plan.get("is_valid") is True
    ):
        raise ValueError("Member 2 plan is not ready under contract 1.1.0.")

    tasks = plan.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        raise ValueError("Ready plan requires a nonempty tasks array.")
    by_id = {}
    for task in tasks:
        if not isinstance(task, dict):
            raise ValueError("Each task must be an object.")
        task_id = task.get("task_id")
        if not isinstance(task_id, str) or not task_id.strip() or task_id in by_id:
            raise ValueError("Tasks must have unique, nonempty task IDs.")
        component = task.get("component")
        if (
            not isinstance(component, str)
            or not component_library.is_supported(component)
            or task.get("component_type") != component
        ):
            raise ValueError(f"Task '{task_id}' has an unsupported or contradictory component.")
        config = task.get("config")
        if config is not None:
            if not isinstance(config, dict):
                raise ValueError(f"Task '{task_id}' has invalid config.")
            component_library.validate_node_config(component, config)
        by_id[task_id] = task

    for task_id, task in by_id.items():
        for field in ("dependencies", "next_steps"):
            references = task.get(field, [])
            if not isinstance(references, list):
                raise ValueError(f"Task '{task_id}' has invalid {field}.")
            _check_references(references, task_id, by_id)
        branches = task.get("branch_conditions")
        if branches is not None:
            if not isinstance(branches, dict):
                raise ValueError(f"Task '{task_id}' has invalid branch_conditions.")
            _check_references(branches.values(), task_id, by_id)

    connections = plan.get("connections")
    if not isinstance(connections, list):
        raise ValueError("Ready plan requires a connections array.")
    connection_ids = set()
    for connection in connections:
        if not isinstance(connection, dict):
            raise ValueError("Each connection must be an object.")
        connection_id = connection.get("id")
        if not isinstance(connection_id, str) or not connection_id.strip() or connection_id in connection_ids:
            raise ValueError("Connections must have unique, nonempty IDs.")
        connection_ids.add(connection_id)
        source = connection.get("source")
        target = connection.get("target")
        if not isinstance(source, str) or source not in by_id:
            raise ValueError(f"Connection '{connection_id}' has an unknown source.")
        _check_references([target], source, by_id)
        for endpoint, field, ports in (
            (source, "source_handle", "outputs"),
            (target, "target_handle", "inputs"),
        ):
            handle = connection.get(field)
            if handle is None:
                continue
            task = by_id[endpoint]
            component = component_library.get(task["component"])
            catalogue_ports = component.defaultOutputs if ports == "outputs" else component.defaultInputs
            declared = task.get(ports, catalogue_ports)
            if not isinstance(declared, list) or handle not in declared or handle not in catalogue_ports:
                raise ValueError(f"Connection '{connection_id}' has an unknown {field}.")
        condition = connection.get("condition")
        if condition is not None and not isinstance(condition, str):
            raise ValueError(f"Connection '{connection_id}' has an invalid condition.")


def _check_references(references, source: str, tasks: dict) -> None:
    for target in references:
        if not isinstance(target, str) or target not in tasks or target == source:
            raise ValueError(f"Task '{source}' has an unknown or self-referencing task reference.")


def read_official_connections(plan: dict[str, Any]) -> list[dict[str, Any]]:
    """Return explicit connections in M3 field spelling with producer task IDs.

    This conversion does not choose between explicit connections and task
    routing aliases. It can be used once that binding is approved.
    """
    validate_official_plan(plan)
    return [
        {
            "id": edge["id"],
            "source": edge["source"],
            "target": edge["target"],
            "sourceHandle": edge.get("source_handle"),
            "targetHandle": edge.get("target_handle"),
            "condition": edge.get("condition"),
        }
        for edge in plan["connections"]
    ]

"""Preflight for explicitly identified Member 2 execution-plan responses.

The caller must select the official producer ingress before invoking this
helper. Legacy plans use the existing generator path. This module does not
dispatch requests, instantiate a workflow, or write to storage.
"""

from graphlib import CycleError, TopologicalSorter
import json
from pathlib import Path
from typing import Any

from jsonschema import Draft7Validator

from app.schemas.canonical_workflow import RequirementsBaselineReference, WorkflowConfigurationSchema

from app.services.workflow.components import component_library


_schema = Draft7Validator(json.loads(
    Path(__file__).with_name("member2_execution_plan.schema.json").read_text(encoding="utf-8-sig")
))


def official_schema_errors(plan: dict[str, Any]) -> list[dict]:
    """Return structural error locations without reflecting submitted values."""
    return [
        {"loc": ["body", *issue.absolute_path], "type": str(issue.validator)}
        for issue in _schema.iter_errors(plan)
    ][:20]


def validate_official_plan(plan: dict[str, Any]) -> None:
    """Validate raw readiness and the declared task and connection references."""
    if not (
        plan.get("schema_version") == plan.get("contract_version") == "1.1.0"
        and plan.get("status") == plan.get("plan_state") == "ready"
        and plan.get("is_valid") is True
    ):
        raise ValueError("Member 2 plan is not ready under contract 1.1.0.")

    _baseline_reference(plan)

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


def _baseline_reference(plan: dict[str, Any]) -> RequirementsBaselineReference:
    return RequirementsBaselineReference(
        baseline_id=plan.get("baseline_id"),
        baseline_digest=plan.get("baseline_digest"),
    )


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


def prepare_official_plan(plan: dict[str, Any]) -> tuple[dict, list[dict]]:
    """Select official fields and check executable semantics before generation."""
    edges = read_official_connections(plan)
    tasks = plan["tasks"]
    for alias in ("steps", "execution_plan"):
        if alias in plan and plan[alias] != tasks:
            raise ValueError("Contradictory task aliases.")
    if any(plan.get(field) for field in ("contradictions", "validation_errors", "unsupported_capabilities")):
        raise ValueError("Ready plan contains blocking diagnostics.")
    if any(issue["severity"] == "error" for issue in plan.get("issues", [])):
        raise ValueError("Ready plan contains blocking issues.")

    explicit_pairs = {(edge["source"], edge["target"]) for edge in edges}
    explicit_branches = {(edge["source"], edge["condition"], edge["target"]) for edge in edges}
    routing = TopologicalSorter()
    by_id = {task["task_id"]: task for task in tasks}
    node_ids = set()
    prepared = []
    for task_id, task in by_id.items():
        node_id = task_id.strip()
        node_id = node_id if node_id.startswith("node_") else f"node_{node_id}"
        if node_id in node_ids or any(task.get(key) not in (None, task_id) for key in ("id", "step_id")):
            raise ValueError("Conflicting task identifiers.")
        node_ids.add(node_id)
        for alias in ("required_component", "task_type", "node_type", "type"):
            if task.get(alias) not in (None, task["component"]):
                raise ValueError("Conflicting component aliases.")
        component = component_library.get(task["component"])
        for field, allowed in (("inputs", component.defaultInputs), ("outputs", component.defaultOutputs)):
            if not set(task.get(field, allowed)) <= set(allowed):
                raise ValueError("Unknown task port.")
        config = task.get("config")
        hints = task.get("component_config_hints")
        if config is not None and hints is not None and config != hints:
            raise ValueError("Conflicting component configuration aliases.")
        config = config if config is not None else hints or {}
        component_library.validate_node_config(component.type, {**component.defaultConfig, **config})
        if (
            any((parent, task_id) not in explicit_pairs for parent in task["dependencies"])
            or any((task_id, child) not in explicit_pairs for child in task.get("next_steps", []))
            or any((task_id, label, child) not in explicit_branches
                   for label, child in (task.get("branch_conditions") or {}).items())
        ):
            raise ValueError("Task routing contradicts explicit connections.")
        routing.add(task_id)
        prepared.append({
            "task_id": task_id, "component_type": component.type,
            "title": task.get("title") or task.get("task_name") or task_id,
            "inputs": task.get("inputs", component.defaultInputs),
            "outputs": task.get("outputs", component.defaultOutputs), "config": config,
        })

    for edge in edges:
        source, target = edge["source"], edge["target"]
        if not edge["sourceHandle"] or not edge["targetHandle"]:
            raise ValueError("Executable connections require both named handles.")
        source_type = by_id[source]["component"]
        if source_type in ("Condition", "Human Approval"):
            if edge["condition"] != edge["sourceHandle"]:
                raise ValueError("Branch condition conflicts with the source handle.")
        if source_type == "Output" or by_id[target]["component"] == "Input":
            raise ValueError("Invalid connection direction.")
        routing.add(target, source)

    if len({(e["source"], e["target"], e["sourceHandle"], e["targetHandle"], e["condition"]) for e in edges}) != len(edges):
        raise ValueError("Duplicate connection mapping.")
    if len(tasks) > 1 and set(by_id) != {vertex for edge in explicit_pairs for vertex in edge}:
        raise ValueError("An executable task is disconnected.")
    try:
        tuple(routing.static_order())
    except CycleError as exc:
        raise ValueError("Executable connections contain a cycle.") from exc

    configuration = WorkflowConfigurationSchema.model_validate(plan.get("configuration", {}))
    name = plan.get("name") or plan["project_objective"] or "Generated Agent Workflow"
    if not isinstance(name, str) or not 1 <= len(name) <= 120:
        raise ValueError("Invalid workflow name.")
    return {
        "name": name,
        "description": plan.get("description"),
        "version": plan.get("version", "1.0.0"),
        "configuration": configuration.model_dump(),
        "tasks": prepared,
        "requirements_baseline": _baseline_reference(plan).model_dump(),
    }, edges

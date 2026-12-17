"""
AgentForge AI - Workflow Generation Engine (Member 3)
Transforms structured execution plans from Member 2 into executable,
React Flow-ready workflow JSON conforming to shared/workflow.schema.json.
"""

import uuid
from datetime import datetime, timezone
from typing import Dict, List, Any, Optional, Union
from pydantic import BaseModel, Field

from app.schemas.canonical_workflow import (
    NodeType,
    NodePosition,
    WorkflowNodeSchema,
    WorkflowEdgeSchema,
    WorkflowConfigurationSchema,
    WorkflowBase,
    WorkflowCreate,
    WorkflowBaselineCarrier,
)
from app.services.workflow.components import component_library


class ExecutionPlanStep(BaseModel):
    """A step or task within Member 2's structured AI execution plan."""
    id: Optional[str] = None
    step_id: Optional[str] = None
    task_id: Optional[str] = None
    title: str = Field(..., min_length=1)
    description: Optional[str] = ""
    component_type: str = Field(..., description="One of the 7 supported NodeType strings")
    inputs: List[str] = Field(default_factory=list)
    outputs: List[str] = Field(default_factory=list)
    config: Dict[str, Any] = Field(default_factory=dict)
    dependencies: List[Union[str, Dict[str, Any]]] = Field(
        default_factory=list,
        description="IDs or dependency specs of upstream steps/tasks this step depends on"
    )
    next_steps: List[str] = Field(
        default_factory=list,
        description="IDs or titles of subsequent steps to connect to"
    )
    branch_conditions: Optional[Dict[str, str]] = Field(
        default=None,
        description="For Condition or branching nodes, mapping condition value (e.g. 'true', 'false') to target step identifier"
    )

    def get_identifier(self) -> str:
        return self.task_id or self.step_id or self.id or self.title


class ExecutionPlan(BaseModel):
    """The structured execution plan contract produced by Member 2."""
    plan_id: Optional[str] = None
    name: str = Field(default="Generated Agent Workflow", min_length=1)
    description: Optional[str] = "Workflow generated from AI execution plan."
    goal: Optional[str] = None
    version: str = "1.0.0"
    steps: List[ExecutionPlanStep] = Field(default_factory=list)
    tasks: List[ExecutionPlanStep] = Field(default_factory=list)
    tags: List[str] = Field(default_factory=list)
    configuration: Optional[Union[Dict[str, Any], Any]] = None
    execution_plan: Optional[Any] = None

    def __init__(self, **data):
        super().__init__(**data)
        if not self.steps and self.tasks:
            self.steps = list(self.tasks)
        elif not self.tasks and self.steps:
            self.tasks = list(self.steps)


class WorkflowGenerator:
    """Core Workflow Generation Engine for Member 3."""

    def __init__(self):
        self.library = component_library

    def generate(
        self, plan: Union[ExecutionPlan, Any, Dict[str, Any]], *,
        explicit_connections: Optional[List[Dict[str, Any]]] = None,
    ) -> WorkflowCreate:
        """
        Convert a Member 2 ExecutionPlan or ArchitectExecutionPlan into an executable WorkflowCreate object.
        Supports both Member 2's published response format (tasks, execution_plan) and direct execution plans (steps).
        Validates against duplicate step identifiers, unresolved references, unsupported task types, and validates the output workflow.
        """
        baseline = WorkflowBaselineCarrier.model_validate(
            {"requirements_baseline": plan["requirements_baseline"]}
            if explicit_connections is not None and isinstance(plan, dict) and "requirements_baseline" in plan
            else {}
        )
        parsed_plan = self._adapt_execution_plan(plan)

        # 0. Reject duplicate step/task identifiers
        seen_step_ids = set()
        for idx, step in enumerate(parsed_plan.steps):
            sid = step.task_id or step.step_id or step.id
            if sid:
                if sid in seen_step_ids:
                    raise ValueError(f"Duplicate step identifier '{sid}' found in execution plan.")
                seen_step_ids.add(sid)

        nodes: List[WorkflowNodeSchema] = []
        edges: List[WorkflowEdgeSchema] = []

        step_to_node_id: Dict[str, str] = {}
        explicit_references: Dict[str, str] = {}
        generated_node_ids = set()
        node_type_counts: Dict[str, int] = {}

        # 1. First pass: Assign stable, unique node IDs and instantiate nodes
        for idx, step in enumerate(parsed_plan.steps):
            raw_type = step.component_type.strip()
            # Normalize casing if needed
            matched_type = self._normalize_component_type(raw_type)

            # Validate component type is one of the 7 canonical types
            if not self.library.is_supported(matched_type):
                supported_list = ", ".join(c.type for c in self.library.list_components())
                raise ValueError(
                    f"Unsupported task/component type '{raw_type}' in task '{step.title}'. Supported types are: {supported_list}."
                )

            node_type_counts[matched_type] = node_type_counts.get(matched_type, 0) + 1
            node_slug = matched_type.lower().replace(" ", "_")

            # Preserve stable node identifier if task_id / step_id / id provided
            raw_id = step.task_id or step.step_id or step.id
            if raw_id and str(raw_id).strip():
                clean_id = str(raw_id).strip()
                node_id = clean_id if clean_id.startswith("node_") else f"node_{clean_id}"
            else:
                node_id = f"node_{node_slug}_{node_type_counts[matched_type]}"

            if node_id in generated_node_ids:
                raise ValueError(f"Duplicate generated node ID '{node_id}' after normalization.")
            generated_node_ids.add(node_id)

            # Keep explicit references separate from legacy title and index aliases.
            explicit_references[node_id] = node_id
            for identifier in (step.id, step.step_id, step.task_id):
                if identifier:
                    explicit_references[identifier] = node_id
            step_to_node_id[step.title] = node_id
            step_to_node_id[str(idx)] = node_id

            # Layout positioning for React Flow (horizontal flow with vertical branching)
            pos_x = 80.0 + (idx * 260.0)
            pos_y = 150.0 + ((idx % 2) * 40.0)
            position = NodePosition(x=pos_x, y=pos_y)

            # Retrieve default config and handles from ComponentLibrary
            comp_def = self.library.get(matched_type)
            merged_config: Dict[str, Any] = {}
            default_inputs: List[str] = []
            default_outputs: List[str] = []

            if comp_def:
                merged_config.update(comp_def.defaultConfig)
                default_inputs = list(comp_def.defaultInputs)
                default_outputs = list(comp_def.defaultOutputs)

            # Override with step-specific config
            if step.config:
                merged_config.update(step.config)

            # Determine handles
            input_handles = step.inputs if step.inputs else default_inputs
            output_handles = step.outputs if step.outputs else default_outputs

            # Preserve input and output mappings in config as well
            if step.inputs:
                merged_config["inputs"] = list(step.inputs)
            if step.outputs:
                merged_config["outputs"] = list(step.outputs)

            node = WorkflowNodeSchema(
                id=node_id,
                type=matched_type,  # type: ignore
                name=step.title,
                position=position,
                config=merged_config,
                inputHandles=input_handles,
                outputHandles=output_handles,
            )
            nodes.append(node)

        step_to_node_id.update(explicit_references)

        if explicit_connections is not None:
            task_nodes = {step.task_id: node.id for step, node in zip(parsed_plan.steps, nodes)}
            for connection in explicit_connections:
                edges.append(WorkflowEdgeSchema(
                    **{**connection, "source": task_nodes[connection["source"]],
                       "target": task_nodes[connection["target"]]}
                ))

        # 2. Second pass: Validate step references and generate directed edges/connections
        edge_counter = 1
        seen_edges = set()

        def add_edge(src_id: str, tgt_id: str, cond: Optional[str] = None, src_h: Optional[str] = None, tgt_h: Optional[str] = None):
            nonlocal edge_counter
            edge_key = (src_id, tgt_id, cond, src_h, tgt_h)
            if edge_key in seen_edges:
                return
            seen_edges.add(edge_key)
            edge_id = f"edge_{edge_counter}_{src_id}_{tgt_id}"
            edge_counter += 1
            edges.append(
                WorkflowEdgeSchema(
                    id=edge_id,
                    source=src_id,
                    target=tgt_id,
                    sourceHandle=src_h,
                    targetHandle=tgt_h,
                    condition=cond,
                )
            )

        # Check if the plan contains task dependencies
        has_plan_dependencies = any(s.dependencies for s in parsed_plan.steps)

        legacy_steps = parsed_plan.steps if explicit_connections is None else []
        for idx, step in enumerate(legacy_steps):
            src_node = nodes[idx]
            src_node_id = src_node.id
            src_outputs = src_node.outputHandles

            # 2a. Conditional branching from branches / branch_conditions
            if step.branch_conditions:
                for cond_key, target_ref in step.branch_conditions.items():
                    target_ref_str = str(target_ref)
                    if target_ref_str not in step_to_node_id:
                        raise ValueError(
                            f"Unresolved step reference in branch '{cond_key}' of step '{step.title}': target '{target_ref}' does not exist in plan."
                        )
                    target_node_id = step_to_node_id[target_ref_str]
                    if target_node_id == src_node_id:
                        raise ValueError(f"Malformed connection: Step '{step.title}' cannot conditionally branch to itself.")

                    target_node = next((n for n in nodes if n.id == target_node_id), None)
                    tgt_inputs = target_node.inputHandles if target_node else []
                    tgt_handle = tgt_inputs[0] if tgt_inputs else None

                    # Match handle to condition key if available
                    cond_clean = str(cond_key).lower().strip()
                    if cond_clean in ("true", "false"):
                        src_handle = cond_clean
                    elif cond_key in src_outputs:
                        src_handle = cond_key
                    else:
                        src_handle = "true" if "true" in src_outputs else (src_outputs[0] if src_outputs else None)

                    add_edge(src_node_id, target_node_id, cond=str(cond_key), src_h=src_handle, tgt_h=tgt_handle)

            # 2b. Explicit next_steps / targets
            if step.next_steps:
                for target_ref in step.next_steps:
                    target_ref_str = str(target_ref)
                    if target_ref_str not in step_to_node_id:
                        raise ValueError(
                            f"Unresolved step reference in next_steps of step '{step.title}': target '{target_ref}' does not exist in plan."
                        )
                    target_node_id = step_to_node_id[target_ref_str]
                    if target_node_id == src_node_id:
                        raise ValueError(f"Malformed connection: Step '{step.title}' cannot connect to itself.")

                    target_node = next((n for n in nodes if n.id == target_node_id), None)
                    tgt_inputs = target_node.inputHandles if target_node else []
                    tgt_handle = tgt_inputs[0] if tgt_inputs else None

                    # For Human Approval branching or standard outputs
                    if src_node and src_node.type == "Human Approval":
                        src_handle = "approved" if "approved" in src_outputs else (src_outputs[0] if src_outputs else None)
                    elif src_node and src_node.type == "Condition":
                        src_handle = "true" if "true" in src_outputs else (src_outputs[0] if src_outputs else None)
                    else:
                        src_handle = src_outputs[0] if src_outputs else None

                    add_edge(src_node_id, target_node_id, cond=None, src_h=src_handle, tgt_h=tgt_handle)

            # 2c. Dependencies (upstream tasks/steps that current step depends on)
            if step.dependencies:
                for dep in step.dependencies:
                    if isinstance(dep, dict):
                        dep_ref = dep.get("task_id") or dep.get("id") or dep.get("step_id")
                        dep_cond = dep.get("condition")
                    else:
                        dep_ref = str(dep)
                        dep_cond = None

                    dep_ref_str = str(dep_ref) if dep_ref is not None else ""
                    if not dep_ref_str or dep_ref_str not in step_to_node_id:
                        raise ValueError(
                            f"Unresolved step reference in dependencies of task/step '{step.title}': dependency '{dep_ref}' does not exist in plan."
                        )
                    upstream_node_id = step_to_node_id[dep_ref_str]
                    if upstream_node_id == src_node_id:
                        raise ValueError(f"Malformed connection: Task/step '{step.title}' cannot depend on itself.")

                    upstream_node = next((n for n in nodes if n.id == upstream_node_id), None)
                    current_node = next((n for n in nodes if n.id == src_node_id), None)
                    u_outputs = upstream_node.outputHandles if upstream_node else []
                    c_inputs = current_node.inputHandles if current_node else []
                    tgt_handle = c_inputs[0] if c_inputs else None

                    if dep_cond is not None:
                        cond_clean = str(dep_cond).lower().strip()
                        if cond_clean in ("true", "false"):
                            src_handle = cond_clean
                        elif str(dep_cond) in u_outputs:
                            src_handle = str(dep_cond)
                        else:
                            src_handle = u_outputs[0] if u_outputs else None
                    elif upstream_node and upstream_node.type == "Condition":
                        src_handle = "true" if "true" in u_outputs else (u_outputs[0] if u_outputs else None)
                    elif upstream_node and upstream_node.type == "Human Approval":
                        src_handle = "approved" if "approved" in u_outputs else (u_outputs[0] if u_outputs else None)
                    else:
                        src_handle = u_outputs[0] if u_outputs else None

                    add_edge(upstream_node_id, src_node_id, cond=str(dep_cond) if dep_cond is not None else None, src_h=src_handle, tgt_h=tgt_handle)

            # 2d. Fallback sequential connections when no dependencies exist and this step has no explicit outgoing links
            if not has_plan_dependencies and not step.branch_conditions and not step.next_steps and (idx + 1 < len(nodes)):
                target_node_id = nodes[idx + 1].id
                target_node = nodes[idx + 1]
                tgt_inputs = target_node.inputHandles if target_node else []
                tgt_handle = tgt_inputs[0] if tgt_inputs else None
                src_handle = src_outputs[0] if src_outputs else None
                add_edge(src_node_id, target_node_id, cond=None, src_h=src_handle, tgt_h=tgt_handle)

        # 3. Build workflow-level configuration
        config_dict: Dict[str, Any] = {}
        if isinstance(parsed_plan.configuration, BaseModel):
            config_dict.update(parsed_plan.configuration.model_dump())
        elif isinstance(parsed_plan.configuration, dict):
            config_dict.update(parsed_plan.configuration)

        if isinstance(parsed_plan.execution_plan, BaseModel):
            config_dict.update(parsed_plan.execution_plan.model_dump())
        elif isinstance(parsed_plan.execution_plan, dict):
            config_dict.update(parsed_plan.execution_plan)

        # Parse collectMetrics safely: preserve explicit False vs default True
        raw_metrics = config_dict.get("collectMetrics", None)
        if raw_metrics is None:
            collect_metrics = True
        elif isinstance(raw_metrics, bool):
            collect_metrics = raw_metrics
        elif isinstance(raw_metrics, str):
            collect_metrics = raw_metrics.strip().lower() not in ("false", "0", "no", "off")
        else:
            collect_metrics = bool(raw_metrics)

        # Parse autoRepairEnabled safely: preserve explicit False vs default True
        raw_repair = config_dict.get("autoRepairEnabled", None)
        if raw_repair is None:
            auto_repair = True
        elif isinstance(raw_repair, bool):
            auto_repair = raw_repair
        elif isinstance(raw_repair, str):
            auto_repair = raw_repair.strip().lower() not in ("false", "0", "no", "off")
        else:
            auto_repair = bool(raw_repair)

        workflow_config = WorkflowConfigurationSchema(
            timeoutSeconds=int(config_dict.get("timeoutSeconds", 300)),
            maxRetries=int(config_dict.get("maxRetries", 2)),
            autoRepairEnabled=auto_repair,
            executionMode=config_dict.get("executionMode", "langgraph"),
            collectMetrics=collect_metrics,
        )

        # 4. Construct complete WorkflowCreate
        description = parsed_plan.description or (f"Goal: {parsed_plan.goal}" if parsed_plan.goal else "Generated visual workflow")
        tags = list(parsed_plan.tags)
        if "generated" not in tags:
            tags.append("generated")

        wf = WorkflowCreate(
            name=parsed_plan.name,
            description=description,
            version=parsed_plan.version or "1.0.0",
            configuration=workflow_config,
            nodes=nodes,
            edges=edges,
            tags=tags,
            **baseline.model_dump(),
        )

        # 5. Validate generated workflow before returning it
        from app.services.workflow.validator import workflow_validator
        validation_res = workflow_validator.validate(wf)
        if not validation_res.is_valid:
            err_summary = "; ".join(f"[{i.severity.value}] {i.node_id or 'workflow'}: {i.description}" for i in validation_res.errors)
            raise ValueError(f"Generated workflow failed validation: {err_summary}")

        return wf

    def to_workflow_definition(
        self,
        workflow: WorkflowBase,
        workflow_id: Optional[str] = None,
        author: str = "Member 2 / AI Architect",
    ) -> Dict[str, Any]:
        """
        Export a WorkflowBase/WorkflowCreate instance into the canonical
        shared/workflow.schema.json format with schemaVersion and metadata object.
        """
        now_iso = datetime.now(timezone.utc).isoformat()
        return {
            "schemaVersion": "1.0.0",
            "metadata": {
                "id": workflow_id or str(uuid.uuid4()),
                "name": workflow.name,
                "description": workflow.description or "",
                "version": workflow.version,
                "tags": workflow.tags or [],
                "author": author,
                "createdAt": now_iso,
                "updatedAt": now_iso,
                **workflow.model_dump(include={"requirements_baseline"}),
            },
            "configuration": workflow.configuration.model_dump(),
            "nodes": [n.model_dump() for n in workflow.nodes],
            "edges": [e.model_dump() for e in workflow.edges],
        }

    def from_workflow_definition(self, definition: Dict[str, Any]) -> WorkflowCreate:
        """
        Convert a canonical shared/workflow.schema.json dictionary back into
        WorkflowCreate for persistence and execution.
        """
        if "requirements_baseline" in definition:
            raise ValueError("Canonical workflow baseline must appear only in metadata.")
        metadata = definition.get("metadata", {})
        config_dict = definition.get("configuration", {})
        return WorkflowCreate(
            name=metadata.get("name", "Untitled Workflow"),
            description=metadata.get("description"),
            version=metadata.get("version", "1.0.0"),
            tags=metadata.get("tags", []),
            **{key: metadata[key] for key in ("requirements_baseline",) if key in metadata},
            configuration=WorkflowConfigurationSchema(**config_dict),
            nodes=[WorkflowNodeSchema(**n) for n in definition.get("nodes", [])],
            edges=[WorkflowEdgeSchema(**e) for e in definition.get("edges", [])],
        )

    def to_react_flow(self, workflow: Union[WorkflowBase, Dict[str, Any]]) -> Dict[str, Any]:
        """
        Convert canonical Workflow into React Flow node and edge definitions
        compatible with @xyflow/react canvas editor while preserving metadata/configuration.
        """
        if isinstance(workflow, dict):
            wf_nodes = workflow.get("nodes", [])
            wf_edges = workflow.get("edges", [])
            metadata = workflow.get("metadata")
            if not isinstance(metadata, dict):
                metadata = workflow
            baseline = WorkflowBaselineCarrier.model_validate(metadata)
            if metadata is not workflow and "requirements_baseline" in workflow:
                raise ValueError("Canonical workflow baseline must appear only in metadata.")
            wf_name = metadata.get("name", "Workflow")
            wf_description = metadata.get("description")
            wf_version = metadata.get("version", "1.0.0")
            wf_tags = list(metadata.get("tags", []) or [])
            raw_config = workflow.get("configuration")
            wf_config = (
                raw_config.model_dump()
                if isinstance(raw_config, BaseModel)
                else dict(raw_config)
                if isinstance(raw_config, dict)
                else WorkflowConfigurationSchema().model_dump()
            )
        else:
            wf_nodes = [n.model_dump() for n in workflow.nodes]
            wf_edges = [e.model_dump() for e in workflow.edges]
            baseline = workflow
            wf_name = workflow.name
            wf_description = workflow.description
            wf_version = workflow.version
            wf_tags = list(workflow.tags or [])
            wf_config = (
                workflow.configuration.model_dump()
                if workflow.configuration is not None
                else WorkflowConfigurationSchema().model_dump()
            )

        rf_nodes = []
        for n in wf_nodes:
            rf_nodes.append({
                "id": n["id"],
                "type": "custom",
                "position": n.get("position", {"x": 100.0, "y": 100.0}),
                "data": {
                    "label": n.get("name", n["id"]),
                    "componentType": n.get("type", "LLM"),
                    "description": n.get("description", f"{n.get('type')} step"),
                    "status": "ready",
                    "config": n.get("config", {}),
                    "inputHandles": n.get("inputHandles", []),
                    "outputHandles": n.get("outputHandles", []),
                }
            })

        rf_edges = []
        for e in wf_edges:
            rf_edges.append({
                "id": e["id"],
                "source": e["source"],
                "target": e["target"],
                "sourceHandle": e.get("sourceHandle"),
                "targetHandle": e.get("targetHandle"),
                "condition": e.get("condition"),
                "animated": True,
            })

        return {
            "name": wf_name,
            "description": wf_description,
            "version": wf_version,
            "tags": wf_tags,
            "configuration": wf_config,
            **baseline.model_dump(include={"requirements_baseline"}),
            "nodes": rf_nodes,
            "edges": rf_edges,
        }

    def from_react_flow(
        self,
        payload: Dict[str, Any],
        name: Optional[str] = None,
        description: Optional[str] = None,
    ) -> WorkflowCreate:
        """
        Convert React Flow nodes and edges back into an executable WorkflowCreate definition.
        """
        metadata = payload.get("metadata")
        if isinstance(metadata, dict) and "requirements_baseline" in metadata:
            raise ValueError("React Flow baseline must appear only at the top level.")
        baseline = WorkflowBaselineCarrier.model_validate(payload)
        rf_nodes = payload.get("nodes", [])
        rf_edges = payload.get("edges", [])

        nodes = []
        for n in rf_nodes:
            data = n.get("data", {})
            comp_type = data.get("componentType") or n.get("type") or "LLM"
            comp_type = self._normalize_component_type(comp_type)
            name_label = data.get("label") or n.get("name") or n.get("id")
            pos = n.get("position", {"x": 0.0, "y": 0.0})

            raw_node_config = data.get("config")
            node_config = {} if raw_node_config is None else raw_node_config

            nodes.append(
                WorkflowNodeSchema(
                    id=n["id"],
                    type=comp_type,
                    name=name_label,
                    position=NodePosition(x=float(pos.get("x", 0.0)), y=float(pos.get("y", 0.0))),
                    config=node_config,
                    inputHandles=data.get("inputHandles", []),
                    outputHandles=data.get("outputHandles", []),
                )
            )

        edges = []
        for e in rf_edges:
            edges.append(
                WorkflowEdgeSchema(
                    id=e["id"],
                    source=e["source"],
                    target=e["target"],
                    sourceHandle=e.get("sourceHandle"),
                    targetHandle=e.get("targetHandle"),
                    condition=e.get("condition"),
                )
            )

        raw_config = payload.get("configuration")
        if isinstance(raw_config, WorkflowConfigurationSchema):
            wf_config = raw_config
        elif isinstance(raw_config, dict):
            wf_config = WorkflowConfigurationSchema(**raw_config)
        else:
            wf_config = WorkflowConfigurationSchema()

        wf_name = name or payload.get("name") or "Visual Studio Workflow"
        wf_description = (
            description
            if description is not None
            else payload.get("description", "Created in React Flow visual editor")
        )
        wf_version = payload.get("version") or "1.0.0"
        wf_tags = list(payload.get("tags") or [])

        wf = WorkflowCreate(
            name=wf_name,
            description=wf_description,
            version=wf_version,
            configuration=wf_config,
            nodes=nodes,
            edges=edges,
            tags=wf_tags,
            **baseline.model_dump(include={"requirements_baseline"}),
        )

        from app.services.workflow.validator import workflow_validator
        validation_res = workflow_validator.validate(wf)
        if not validation_res.is_valid:
            err_summary = "; ".join(f"[{i.severity.value}] {i.node_id or 'workflow'}: {i.description}" for i in validation_res.errors)
            raise ValueError(f"React Flow workflow failed validation: {err_summary}")

        return wf

    def _adapt_execution_plan(self, plan: Any) -> ExecutionPlan:
        """
        Coordinates the data contract between Member 2 (AI Architect) and Member 3 (Generator).
        Converts ArchitectExecutionPlan, ExecutionPlan, or raw dictionaries into canonical ExecutionPlan.
        Seamlessly adapts Member 2's published response containing `tasks` and `execution_plan`,
        while maintaining full backward compatibility with direct execution plans containing `steps`.
        """
        if isinstance(plan, ExecutionPlan):
            if not plan.steps and plan.tasks:
                plan.steps = list(plan.tasks)
            elif not plan.tasks and plan.steps:
                plan.tasks = list(plan.steps)
            return plan

        if hasattr(plan, "model_dump"):
            data = plan.model_dump()
        elif isinstance(plan, dict):
            data = dict(plan)
        else:
            raise TypeError(f"Unsupported execution plan type: {type(plan)}")

        # Extract execution_plan object if present
        ep_obj = data.get("execution_plan")
        ep_dict = ep_obj if isinstance(ep_obj, dict) else {}

        # 1. Determine raw tasks / steps list
        raw_items: List[Any] = []
        if data.get("tasks"):
            raw_items = data["tasks"]
        elif data.get("steps"):
            raw_items = data["steps"]
        elif ep_dict.get("tasks"):
            raw_items = ep_dict["tasks"]
        elif ep_dict.get("steps"):
            raw_items = ep_dict["steps"]
        elif isinstance(ep_obj, list):
            raw_items = ep_obj
        elif data.get("plan") and isinstance(data["plan"], dict):
            raw_items = data["plan"].get("tasks") or data["plan"].get("steps") or []

        if not raw_items:
            raise ValueError("Execution plan contains no steps or tasks to generate a workflow.")

        # 2. Extract top-level attributes
        name = (
            data.get("agent_name")
            or data.get("name")
            or ep_dict.get("agent_name")
            or ep_dict.get("name")
            or data.get("title")
            or "Synthesized Agent Workflow"
        )
        goal = data.get("goal") or ep_dict.get("goal")
        description = (
            data.get("description")
            or ep_dict.get("description")
            or (f"Goal: {goal}" if goal else "Workflow generated from AI execution plan.")
        )
        version = data.get("version") or ep_dict.get("version") or "1.0.0"
        tags = data.get("tags") or ep_dict.get("tags") or []
        plan_id = data.get("plan_id") or ep_dict.get("plan_id")

        # Configuration merging
        merged_config: Dict[str, Any] = {}
        if isinstance(data.get("configuration"), BaseModel):
            merged_config.update(data["configuration"].model_dump())
        elif isinstance(data.get("configuration"), dict):
            merged_config.update(data["configuration"])

        if isinstance(ep_dict.get("configuration"), BaseModel):
            merged_config.update(ep_dict["configuration"].model_dump())
        elif isinstance(ep_dict.get("configuration"), dict):
            merged_config.update(ep_dict["configuration"])

        for k in ("timeoutSeconds", "maxRetries", "autoRepairEnabled", "executionMode", "collectMetrics"):
            if k in ep_dict:
                merged_config[k] = ep_dict[k]
            elif k in data:
                merged_config[k] = data[k]

        # 3. Adapt each step / task
        adapted_steps: List[ExecutionPlanStep] = []
        for item in raw_items:
            if hasattr(item, "model_dump"):
                s_data = item.model_dump()
            elif isinstance(item, dict):
                s_data = dict(item)
            else:
                continue

            s_id = s_data.get("task_id") or s_data.get("step_id") or s_data.get("id")
            s_title = (
                s_data.get("name")
                or s_data.get("title")
                or s_data.get("task_name")
                or s_data.get("step_name")
                or f"Task {s_id or ''}".strip()
            )
            s_raw_type = (
                s_data.get("task_type")
                or s_data.get("node_type")
                or s_data.get("component_type")
                or s_data.get("type")
                or s_data.get("component")
            )
            if not s_raw_type or not str(s_raw_type).strip():
                raise ValueError(f"Task or step '{s_title}' is missing a component/task type.")

            s_config = (
                s_data.get("config")
                or s_data.get("parameters")
                or s_data.get("params")
                or s_data.get("settings")
                or {}
            )
            s_deps = (
                s_data.get("dependencies")
                or s_data.get("depends_on")
                or []
            )
            s_next = (
                s_data.get("next_steps")
                or s_data.get("targets")
                or s_data.get("next")
                or []
            )
            s_branches = (
                s_data.get("branch_conditions")
                or s_data.get("branches")
                or s_data.get("conditional_routing")
            )

            adapted_steps.append(
                ExecutionPlanStep(
                    id=s_id,
                    step_id=s_id,
                    task_id=s_id,
                    title=s_title,
                    description=s_data.get("description", ""),
                    component_type=str(s_raw_type).strip(),
                    inputs=s_data.get("inputs", []) or [],
                    outputs=s_data.get("outputs", []) or [],
                    config=s_config if isinstance(s_config, dict) else {},
                    dependencies=s_deps if isinstance(s_deps, list) else [s_deps],
                    next_steps=s_next if isinstance(s_next, list) else [s_next],
                    branch_conditions=s_branches if isinstance(s_branches, dict) else None,
                )
            )

        return ExecutionPlan(
            plan_id=plan_id,
            name=name,
            description=description,
            goal=goal,
            version=version,
            steps=adapted_steps,
            tasks=adapted_steps,
            tags=tags,
            configuration=merged_config if merged_config else None,
            execution_plan=ep_obj,
        )

    def _normalize_component_type(self, raw_type: str) -> str:
        """Resolve case-insensitive or partial type strings to canonical 7 node types."""
        type_mapping = {
            "input": "Input",
            "user_input": "Input",
            "user input": "Input",
            "ingestion": "Input",
            "prompt": "Input",
            "trigger": "Input",
            "llm": "LLM",
            "gemini": "LLM",
            "ai": "LLM",
            "model": "LLM",
            "assistant": "LLM",
            "summarizer": "LLM",
            "evaluator": "LLM",
            "generator": "LLM",
            "openai": "LLM",
            "document reader": "Document Reader",
            "document_reader": "Document Reader",
            "documentreader": "Document Reader",
            "docreader": "Document Reader",
            "doc_reader": "Document Reader",
            "reader": "Document Reader",
            "pdf_reader": "Document Reader",
            "pdf reader": "Document Reader",
            "file_reader": "Document Reader",
            "tool": "Tool",
            "api": "Tool",
            "web_search": "Tool",
            "web search": "Tool",
            "search": "Tool",
            "function": "Tool",
            "action": "Tool",
            "condition": "Condition",
            "branch": "Condition",
            "decision": "Condition",
            "router": "Condition",
            "check": "Condition",
            "conditional": "Condition",
            "gateway": "Condition",
            "human approval": "Human Approval",
            "human_approval": "Human Approval",
            "humanapproval": "Human Approval",
            "approval": "Human Approval",
            "human": "Human Approval",
            "review": "Human Approval",
            "human_review": "Human Approval",
            "signoff": "Human Approval",
            "output": "Output",
            "result": "Output",
            "delivery": "Output",
            "response": "Output",
            "end": "Output",
            "final_output": "Output",
        }
        normalized = type_mapping.get(raw_type.lower().strip())
        if normalized and self.library.is_supported(normalized):
            return normalized

        # If already exactly matches a registered type
        if self.library.is_supported(raw_type):
            return raw_type

        # Return as-is so validator will report clean unsupported error
        return raw_type


# Global singleton instance
workflow_generator = WorkflowGenerator()

"""Run pinned M4 engine code against M3 graphs without either app's database.

Use an installed pypdf, or set MEMBER4_PYPDF_PATH to an existing package
directory containing pypdf. Only the Gemini HTTP boundary is mocked below.
"""

import asyncio
import importlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import httpx
import pytest

import app
import app.schemas
from app.services.workflow.fixtures import (
    create_branch_joins_workflow,
    create_conditional_branching_workflow,
    create_human_approval_workflow,
    create_simple_execution_workflow,
)
from app.services.workflow.generator import workflow_generator
from app.services.workflow.validator import workflow_validator


MEMBER4_REVISION = "c46fb9e18e449ab66d5a1261ef9ffea10965bc91"
REPO_ROOT = Path(__file__).resolve().parents[2]


def git(*args):
    return subprocess.check_output(["git", *args], cwd=REPO_ROOT)


@pytest.fixture(scope="module")
def member4(tmp_path_factory):
    with pytest.MonkeyPatch.context() as patch:
        pdf_path = os.environ.get("MEMBER4_PYPDF_PATH")
        if pdf_path and importlib.util.find_spec("pypdf") is None:
            # Load only the pure Python package, keeping other bundled packages
            # and native extensions out of the backend interpreter's path.
            package = Path(pdf_path) / "pypdf"
            spec = importlib.util.spec_from_file_location("pypdf", package / "__init__.py")
            module = importlib.util.module_from_spec(spec)
            patch.setitem(sys.modules, "pypdf", module)
            spec.loader.exec_module(module)
        pytest.importorskip("pypdf", reason="M4 imports the PDF reader at engine startup")
        root = tmp_path_factory.mktemp("member4-pinned")
        engine_files = git("ls-tree", "-r", "--name-only", MEMBER4_REVISION, "backend/app/engine")
        paths = engine_files.decode().splitlines() + ["backend/app/schemas/execution.py"]
        for path in paths:
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(git("show", f"{MEMBER4_REVISION}:{path}"))

        source = root / "backend" / "app"
        patch.setattr(app, "__path__", [str(source), *app.__path__])
        patch.setattr(app.schemas, "__path__", [str(source / "schemas"), *app.schemas.__path__])
        existing_modules = set(sys.modules)
        assert "app.engine" not in existing_modules
        assert "app.schemas.execution" not in existing_modules
        try:
            yield importlib.import_module("app.engine")
        finally:
            for name in set(sys.modules) - existing_modules:
                if name == "app.schemas.execution" or name == "app.engine" or name.startswith("app.engine."):
                    sys.modules.pop(name)
            for parent, attribute in [(app, "engine"), (app.schemas, "execution")]:
                if f"{parent.__name__}.{attribute}" not in existing_modules and hasattr(parent, attribute):
                    delattr(parent, attribute)


def step(id, component, **fields):
    return {"id": id, "title": id, "component_type": component, **fields}


def generate(*steps, **configuration):
    workflow = workflow_generator.generate({"steps": steps, "configuration": configuration})
    return workflow_generator.to_workflow_definition(workflow)


def execute(engine, workflow, **inputs):
    return asyncio.run(engine.execute(workflow, inputs))


@pytest.mark.parametrize("fixture", [
    create_simple_execution_workflow,
    create_conditional_branching_workflow,
    create_branch_joins_workflow,
    create_human_approval_workflow,
])
def test_published_graph_accepts_existing_member3_fixtures(member4, fixture):
    graph = fixture().model_dump()
    assert len(member4.WorkflowGraph(graph["nodes"], graph["edges"]).get_topological_order()) == len(graph["nodes"])


@pytest.mark.parametrize("collect_metrics", [True, False])
def test_sequential_named_handles_and_metrics(member4, collect_metrics):
    workflow = generate(
        step("start", "Input", outputs=["sample"]),
        step("end", "Output", config={"outputFormat": "json"}),
        executionMode="sequential",
        timeoutSeconds=3,
        collectMetrics=collect_metrics,
    )
    edge, = workflow["edges"]
    assert (edge["sourceHandle"], edge["targetHandle"]) == ("sample", "input")
    assert workflow["configuration"]["collectMetrics"] is collect_metrics
    assert workflow["configuration"]["timeoutSeconds"] == 3

    report = execute(member4.WorkflowExecutionEngine(), workflow, input="named payload")

    assert report.status == "SUCCESS"
    assert report.result["raw"]["input"] == "named payload"
    assert report.result["result"] == "named payload"
    assert report.result["format"] == "json"
    assert report.metrics.nodes_executed == 2
    assert len(report.node_logs) == 2


@pytest.mark.parametrize(("value", "branch", "skipped", "expected"), [
    ("MiXeD", "true", "node_lower", "MIXED"),
    ("OtHeR", "false", "node_upper", "other"),
])
def test_condition_paths_converge_in_real_runner(member4, value, branch, skipped, expected):
    workflow = generate(
        step("start", "Input"),
        step("check", "Condition", dependencies=["start"],
             config={"operator": "equals", "leftOperand": "input", "rightOperand": "MiXeD"},
             branch_conditions={"true": "upper", "false": "lower"}),
        step("upper", "Tool", config={"toolName": "text_formatter", "operation": "upper"}),
        step("lower", "Tool", config={"toolName": "text_formatter", "operation": "lower"}),
        step("join", "Output", dependencies=["upper", "lower"], config={"outputFormat": "json"}),
        executionMode="dag",
    )

    engine = member4.WorkflowExecutionEngine()
    report = execute(engine, workflow, input=value)
    context = engine.get_context(report.execution_id)

    assert report.status == "SUCCESS"
    assert context.node_outputs["node_check"]["branch"] == branch
    assert context.skipped_nodes == {skipped}
    assert context.node_states["node_join"] == "SUCCESS"
    assert report.result["result"] == expected


@pytest.mark.parametrize(("action", "status"), [("approve", "SUCCESS"), ("reject", "REJECTED")])
def test_approval_pause_and_decision(member4, action, status):
    workflow = generate(
        step("start", "Input"),
        step("gate", "Human Approval", dependencies=["start"], config={"prompt": "Review this test"},
             branch_conditions={"approved": "accepted", "rejected": "declined"}),
        step("accepted", "Output", config={"outputFormat": "json"}),
        step("declined", "Output", config={"outputFormat": "json"}),
    )
    engine = member4.WorkflowExecutionEngine()
    paused = execute(engine, workflow, input="review me")
    context = engine.get_context(paused.execution_id)

    assert paused.status == "WAITING_FOR_APPROVAL"
    assert paused.waiting_node_id == "node_gate"
    assert context.completed_nodes == {"node_start"}
    report = asyncio.run(engine.resume_after_approval(workflow, context, action, comment="test decision"))

    assert report.status == status
    assert report.execution_id == paused.execution_id
    assert sum(log.node_id == "node_start" for log in report.node_logs) == 1
    if action == "approve":
        # The pinned runner only performs edge selection for Condition nodes.
        assert {"node_accepted", "node_declined"} <= context.completed_nodes
    else:
        assert report.failed_node_id == "node_gate"
        assert context.completed_nodes == {"node_start"}


def test_real_llm_handler_with_mocked_gemini_http(member4, monkeypatch):
    seen = []

    def respond(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={
            "candidates": [{"content": {"parts": [{"text": '{"summary":"offline"}'}]}}],
            "usageMetadata": {"promptTokenCount": 2, "candidatesTokenCount": 3, "totalTokenCount": 5},
        })

    real_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: real_client(
        transport=httpx.MockTransport(respond), **kwargs
    ))
    workflow = generate(
        step("start", "Input"),
        step("model", "LLM", config={
            "apiKey": "offline-test", "responseFormat": "json_object", "temperature": 0.2,
        }),
        step("end", "Output", config={"outputFormat": "json"}),
    )
    report = execute(member4.WorkflowExecutionEngine(), workflow, input="Include this text")

    assert report.status == "SUCCESS"
    request, = seen
    assert "Include this text" in request["contents"][0]["parts"][0]["text"]
    assert request["generationConfig"]["temperature"] == 0.2
    assert request["generationConfig"]["responseMimeType"] == "application/json"


@pytest.mark.parametrize("mode", ["dag", "sequential"])
def test_cycle_warns_in_member3_but_is_rejected_by_member4(member4, mode):
    workflow = create_simple_execution_workflow().model_dump()
    workflow["configuration"]["executionMode"] = mode
    edge, = workflow["edges"]
    workflow["edges"].append({"id": "return", "source": edge["target"], "target": edge["source"]})
    validation = workflow_validator.validate(workflow)

    assert validation.is_valid and validation.metrics.has_cycles
    assert any(issue.id == "cycle_in_dag_mode" for issue in validation.warnings)
    with pytest.raises(member4.CycleDetectedError):
        execute(member4.WorkflowExecutionEngine(), workflow)


def test_duplicate_edge_identity_can_skip_a_convergent_target(member4):
    workflow = generate(
        step("start", "Input"),
        step("check", "Condition", dependencies=["start"],
             config={"operator": "equals", "leftOperand": "input", "rightOperand": "yes"},
             branch_conditions={"true": "end", "false": "end"}),
        step("end", "Output"),
    )
    parallel = [edge for edge in workflow["edges"] if edge["source"] == "node_check"]
    assert len(parallel) == 2
    assert parallel[0]["id"] != parallel[1]["id"]
    clean = execute(member4.WorkflowExecutionEngine(), workflow, input="yes")
    assert clean.status == "SUCCESS"
    assert next(log for log in clean.node_logs if log.node_id == "node_end").status == "SUCCESS"

    parallel[1]["id"] = parallel[0]["id"]
    validation = workflow_validator.validate(workflow)
    assert validation.is_valid
    assert any(issue.id.startswith("duplicate_edge_id_") for issue in validation.warnings)
    report = execute(member4.WorkflowExecutionEngine(), workflow, input="yes")
    assert next(log for log in report.node_logs if log.node_id == "node_end").status == "SKIPPED"


def test_unknown_handles_warn_and_runtime_falls_back(member4):
    workflow = create_simple_execution_workflow().model_dump()
    edge, = workflow["edges"]
    edge.update(sourceHandle="unknown_source", targetHandle="unknown_target")
    validation = workflow_validator.validate(workflow)
    assert validation.is_valid
    assert {issue.id for issue in validation.warnings} >= {
        f"unknown_source_handle_{edge['id']}", f"unknown_target_handle_{edge['id']}",
    }

    report = execute(member4.WorkflowExecutionEngine(), workflow, input="fallback")

    assert report.status == "SUCCESS"
    assert report.result["raw"]["unknown_target"]["output"] == "fallback"


def test_regex_match_passes_member3_but_runtime_requires_regex(member4):
    workflow = generate(
        step("start", "Input"),
        step("check", "Condition",
             config={"operator": "regex_match", "leftOperand": "input", "rightOperand": "^pass$"}),
        step("end", "Output"),
    )
    report = execute(member4.WorkflowExecutionEngine(), workflow, input="pass")
    assert report.status == "FAILED"
    assert "Unsupported condition operator 'regex_match'" in report.error_message

    condition = next(node for node in workflow["nodes"] if node["id"] == "node_check")
    condition["config"]["operator"] = "regex"
    engine = member4.WorkflowExecutionEngine()
    report = execute(engine, workflow, input="pass")
    assert report.status == "SUCCESS"
    assert engine.get_context(report.execution_id).node_outputs["node_check"]["branch"] == "true"

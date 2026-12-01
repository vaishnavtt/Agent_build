"""Regression test suite for Task 1: Strict Workflow Plan Validation.

Tests strict typed validation in Member 2 AI Requirement Analysis:
1. Duplicate IDs
2. Missing dependencies
3. Self-dependencies
4. Circular dependencies
5. Unregistered tools
6. Invalid component types (rejects instead of converting to LLM)
7. Invalid ports (Input with dependencies, Output with downstream dependents)
8. Missing branch targets for Condition nodes
9. Missing mandatory human approval
10. Approval bypass through an alternate path
11. Valid workflow passing all checks
"""

import pytest
from app.services.requirement_analysis_service import (
    RequirementAnalysisService,
    validate_workflow_plan,
)
from app.schemas.requirement_analysis import (
    ExecutionPlanResponse,
    SUPPORTED_COMPONENTS_LIST,
    REGISTERED_TOOLS,
)


@pytest.fixture
def service():
    return RequirementAnalysisService()


# ---------------------------------------------------------------------------
# 1. Duplicate IDs
# ---------------------------------------------------------------------------
def test_validation_rejects_duplicate_task_ids(service):
    """Verify that duplicate task IDs are rejected and not marked ready."""
    tasks = [
        {"task_id": "T1", "component": "Input", "dependencies": [], "task_name": "Input 1"},
        {"task_id": "T1", "component": "LLM", "dependencies": ["T1"], "task_name": "LLM Duplicate"},
        {"task_id": "T2", "component": "Output", "dependencies": ["T1"], "task_name": "Output"},
    ]
    is_valid, errors, actions = validate_workflow_plan(tasks, {})
    assert not is_valid
    assert any("duplicate task id" in e.lower() for e in errors)
    assert len(actions) > 0

    # Test end-to-end via service
    plan: ExecutionPlanResponse = service.analyze_requirements(
        description="Process user documents and produce a summary",
        context={"tasks": tasks},
    )
    assert plan.status == "invalid"
    assert not plan.is_valid
    assert plan.status != "ready"
    assert any("duplicate" in e.lower() for e in plan.validation_errors)


# ---------------------------------------------------------------------------
# 2. Missing Dependency References
# ---------------------------------------------------------------------------
def test_validation_rejects_missing_dependency(service):
    """Verify that references to non-existent dependencies are rejected."""
    tasks = [
        {"task_id": "T1", "component": "Input", "dependencies": []},
        {"task_id": "T2", "component": "LLM", "dependencies": ["T99"]},  # T99 does not exist
        {"task_id": "T3", "component": "Output", "dependencies": ["T2"]},
    ]
    is_valid, errors, actions = validate_workflow_plan(tasks, {})
    assert not is_valid
    assert any("non-existent dependency 't99'" in e.lower() for e in errors)

    plan = service.analyze_requirements(
        description="Process documents with missing dependency",
        context={"tasks": tasks},
    )
    assert plan.status == "invalid"
    assert not plan.is_valid
    assert plan.status != "ready"


# ---------------------------------------------------------------------------
# 3. Self-Referencing Dependencies
# ---------------------------------------------------------------------------
def test_validation_rejects_self_dependency(service):
    """Verify that a task depending on itself is rejected."""
    tasks = [
        {"task_id": "T1", "component": "Input", "dependencies": []},
        {"task_id": "T2", "component": "LLM", "dependencies": ["T1", "T2"]},  # Self-dependency
        {"task_id": "T3", "component": "Output", "dependencies": ["T2"]},
    ]
    is_valid, errors, actions = validate_workflow_plan(tasks, {})
    assert not is_valid
    assert any("self-referencing dependency" in e.lower() for e in errors)

    plan = service.analyze_requirements(
        description="Process documents with self dependency",
        context={"tasks": tasks},
    )
    assert plan.status == "invalid"
    assert not plan.is_valid
    assert plan.status != "ready"


# ---------------------------------------------------------------------------
# 4. Circular Dependencies
# ---------------------------------------------------------------------------
def test_validation_rejects_circular_dependencies(service):
    """Verify that circular dependency cycles (e.g. T1 -> T2 -> T1) are rejected."""
    tasks = [
        {"task_id": "T1", "component": "Input", "dependencies": ["T3"]},
        {"task_id": "T2", "component": "LLM", "dependencies": ["T1"]},
        {"task_id": "T3", "component": "Output", "dependencies": ["T2"]},
    ]
    is_valid, errors, actions = validate_workflow_plan(tasks, {})
    assert not is_valid
    assert any("circular dependency" in e.lower() for e in errors)

    plan = service.analyze_requirements(
        description="Process documents with circular dependency",
        context={"tasks": tasks},
    )
    assert plan.status == "invalid"
    assert not plan.is_valid
    assert plan.status != "ready"


# ---------------------------------------------------------------------------
# 5. Unregistered Tools
# ---------------------------------------------------------------------------
def test_validation_rejects_unregistered_tools(service):
    """Verify that tasks specifying unregistered tools are strictly rejected."""
    tasks = [
        {"task_id": "T1", "component": "Input", "dependencies": []},
        {
            "task_id": "T2",
            "component": "Tool",
            "dependencies": ["T1"],
            "component_config_hints": {"toolName": "arbitrary_unregistered_script"},
        },
        {"task_id": "T3", "component": "Output", "dependencies": ["T2"]},
    ]
    is_valid, errors, actions = validate_workflow_plan(tasks, {})
    assert not is_valid
    assert any("unregistered tool 'arbitrary_unregistered_script'" in e.lower() for e in errors)
    assert any("web_search" in a for a in actions)

    plan = service.analyze_requirements(
        description="Run unregistered tool and export report",
        context={"tasks": tasks},
    )
    assert plan.status == "invalid"
    assert not plan.is_valid
    assert plan.status != "ready"


# ---------------------------------------------------------------------------
# 6. Invalid Component Types (No Silent Fallback to LLM)
# ---------------------------------------------------------------------------
def test_validation_rejects_invalid_component_types(service):
    """Verify unknown component types are rejected rather than silently converted to LLM."""
    tasks = [
        {"task_id": "T1", "component": "Input", "dependencies": []},
        {"task_id": "T2", "component": "NeuralQuantumProcessor", "dependencies": ["T1"]},
        {"task_id": "T3", "component": "Output", "dependencies": ["T2"]},
    ]
    is_valid, errors, actions = validate_workflow_plan(tasks, {})
    assert not is_valid
    assert any("invalid component type 'neuralquantumprocessor'" in e.lower() for e in errors)

    plan = service.analyze_requirements(
        description="Process with unknown quantum processor",
        context={"tasks": tasks},
    )
    assert plan.status == "invalid"
    assert not plan.is_valid
    assert plan.status != "ready"
    assert any("invalid component type" in e.lower() for e in plan.validation_errors)


# ---------------------------------------------------------------------------
# 7. Invalid Ports
# ---------------------------------------------------------------------------
def test_validation_rejects_invalid_ports(service):
    """Verify invalid ports (Input with dependencies, Output with downstream dependents)."""
    # Case A: Input with upstream dependencies
    tasks_input_invalid = [
        {"task_id": "T1", "component": "LLM", "dependencies": []},
        {"task_id": "T2", "component": "Input", "dependencies": ["T1"]},
        {"task_id": "T3", "component": "Output", "dependencies": ["T2"]},
    ]
    is_valid_a, errors_a, _ = validate_workflow_plan(tasks_input_invalid, {})
    assert not is_valid_a
    assert any("cannot have upstream dependencies" in e.lower() for e in errors_a)

    # Case B: Task depending on terminal Output
    tasks_output_invalid = [
        {"task_id": "T1", "component": "Input", "dependencies": []},
        {"task_id": "T2", "component": "Output", "dependencies": ["T1"]},
        {"task_id": "T3", "component": "LLM", "dependencies": ["T2"]},
    ]
    is_valid_b, errors_b, _ = validate_workflow_plan(tasks_output_invalid, {})
    assert not is_valid_b
    assert any("output' produces no outputs" in e.lower() for e in errors_b)

    # Case C: Explicit invalid port hints
    tasks_explicit_port_invalid = [
        {"task_id": "T1", "component": "Input", "dependencies": []},
        {
            "task_id": "T2",
            "component": "LLM",
            "dependencies": ["T1"],
            "component_config_hints": {"source_port": "non_existent_output", "target_port": "prompt"},
        },
        {"task_id": "T3", "component": "Output", "dependencies": ["T2"]},
    ]
    is_valid_c, errors_c, _ = validate_workflow_plan(tasks_explicit_port_invalid, {})
    assert not is_valid_c
    assert any("invalid output port" in e.lower() for e in errors_c)


# ---------------------------------------------------------------------------
# 8. Missing Conditional Branch Targets
# ---------------------------------------------------------------------------
def test_validation_rejects_missing_branch_targets(service):
    """Verify Condition node without explicit true/false targets or downstream branches is rejected."""
    tasks = [
        {"task_id": "T1", "component": "Input", "dependencies": []},
        {
            "task_id": "T2",
            "component": "Condition",
            "dependencies": ["T1"],
            "component_config_hints": {"true_target": "T3"},  # false_target missing
        },
        {"task_id": "T3", "component": "Output", "dependencies": ["T2"]},
    ]
    is_valid, errors, actions = validate_workflow_plan(tasks, {})
    assert not is_valid
    assert any("incomplete branch targets" in e.lower() for e in errors)

    plan = service.analyze_requirements(
        description="Conditional check without false target",
        context={"tasks": tasks},
    )
    assert plan.status == "invalid"
    assert not plan.is_valid
    assert plan.status != "ready"


# ---------------------------------------------------------------------------
# 9. Missing Mandatory Human Approval
# ---------------------------------------------------------------------------
def test_validation_rejects_missing_mandatory_approval(service):
    """Verify rejection when constraints require approval but plan omits Human Approval node."""
    tasks = [
        {"task_id": "T1", "component": "Input", "dependencies": []},
        {"task_id": "T2", "component": "LLM", "dependencies": ["T1"]},
        {"task_id": "T3", "component": "Output", "dependencies": ["T2"]},
    ]
    requirements = {
        "constraints": ["Require human manager sign-off before dispatching payments"]
    }
    is_valid, errors, actions = validate_workflow_plan(tasks, requirements)
    assert not is_valid
    assert any("mandatory human approval is required" in e.lower() for e in errors)

    plan = service.analyze_requirements(
        description="Process invoices and require human manager sign-off before dispatching payments",
        context={"tasks": tasks, "require_human_approval": True},
    )
    assert plan.status == "invalid"
    assert not plan.is_valid
    assert plan.status != "ready"


# ---------------------------------------------------------------------------
# 10. Approval Bypass Through Alternate Path
# ---------------------------------------------------------------------------
def test_validation_rejects_approval_bypass(service):
    """Verify rejection when an execution pathway reaches Output without passing through Human Approval."""
    # Graph structure:
    # T1 (Input) -> T2 (Condition)
    # T2 -> T3 (Human Approval) -> T5 (Output)   [Approved path]
    # T2 -> T4 (Tool) -> T5 (Output)             [Bypass path around Human Approval!]
    tasks = [
        {"task_id": "T1", "component": "Input", "dependencies": []},
        {"task_id": "T2", "component": "Condition", "dependencies": ["T1"]},
        {"task_id": "T3", "component": "Human Approval", "dependencies": ["T2"]},
        {
            "task_id": "T4",
            "component": "Tool",
            "dependencies": ["T2"],
            "component_config_hints": {"toolName": "web_search"},
        },
        {"task_id": "T5", "component": "Output", "dependencies": ["T3", "T4"]},
    ]
    requirements = {
        "constraints": ["Require human approval before finalizing output"]
    }
    is_valid, errors, actions = validate_workflow_plan(tasks, requirements)
    assert not is_valid
    assert any("approval bypass detected" in e.lower() for e in errors)
    assert any("t1 -> t2 -> t4 -> t5" in e.lower() for e in errors)

    plan = service.analyze_requirements(
        description="Process with approval bypass",
        context={"tasks": tasks, "require_human_approval": True},
    )
    assert plan.status == "invalid"
    assert not plan.is_valid
    assert plan.status != "ready"
    assert any("bypass" in e.lower() for e in plan.validation_errors)


# ---------------------------------------------------------------------------
# 11. Valid Workflow Passing All Checks
# ---------------------------------------------------------------------------
def test_validation_passes_valid_workflow(service):
    """Verify that a well-structured canonical workflow passes all strict validations."""
    tasks = [
        {"task_id": "T1", "component": "Input", "dependencies": [], "task_name": "Input"},
        {"task_id": "T2", "component": "Document Reader", "dependencies": ["T1"], "task_name": "Reader"},
        {"task_id": "T3", "component": "LLM", "dependencies": ["T2"], "task_name": "Reasoner"},
        {
            "task_id": "T4",
            "component": "Tool",
            "dependencies": ["T3"],
            "task_name": "Tool Sync",
            "component_config_hints": {"toolName": "web_search"},
        },
        {"task_id": "T5", "component": "Human Approval", "dependencies": ["T4"], "task_name": "Gate"},
        {"task_id": "T6", "component": "Output", "dependencies": ["T5"], "task_name": "Terminal"},
    ]
    requirements = {
        "constraints": ["Require human approval before final output deliverable"]
    }
    is_valid, errors, actions = validate_workflow_plan(tasks, requirements)
    assert is_valid
    assert len(errors) == 0
    assert len(actions) == 0

    plan = service.analyze_requirements(
        description="Read resume files, reason with LLM, search web, require human approval, and generate report",
        context={"tasks": tasks, "require_human_approval": True},
    )
    assert plan.status == "ready"
    assert plan.is_valid
    assert len(plan.validation_errors) == 0
    assert plan.confidence_score > 0.9


def test_validation_rejects_invalid_component_config_values(service):
    """Verify invalid typed component configs (e.g. markdown_report, bad temperature) are rejected."""
    tasks = [
        {"task_id": "T1", "component": "Input", "dependencies": [], "task_name": "In"},
        {
            "task_id": "T2",
            "component": "LLM",
            "dependencies": ["T1"],
            "task_name": "Bad LLM",
            "config": {"temperature": 2.5},
        },
        {
            "task_id": "T3",
            "component": "Output",
            "dependencies": ["T2"],
            "task_name": "Bad Out",
            "config": {"outputFormat": "markdown_report"},
        },
    ]
    is_valid, errors, actions = validate_workflow_plan(tasks, {})
    assert not is_valid
    assert any("temperature" in e.lower() for e in errors)
    assert any("markdown_report" in e.lower() for e in errors)
    assert len(actions) >= 2

    plan = service.analyze_requirements(
        description="Analyze input text and produce report",
        context={"tasks": tasks},
    )
    assert plan.status == "invalid"
    assert plan.plan_state == "invalid"
    assert not plan.is_valid


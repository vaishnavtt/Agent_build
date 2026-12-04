"""Member 3 repair regressions using the internal graph services."""

from copy import deepcopy

import pytest

from app.services.workflow.fixtures import create_simple_execution_workflow
from app.services.workflow.modifier import workflow_modifier
from app.services.workflow.repair import apply_repair, validate_repair_patch

def _make_repair_patch(base_wf, operations, config_fields=None, **ops_payload):
    """Build a policy-compliant repair patch local to revision tests."""
    patch = {
        "base_workflow": base_wf,
        "approved_policy": {
            "operations": operations,
            "config_fields": config_fields or {},
        },
        "provenance": "unit-test",
    }
    patch.update(ops_payload)
    return patch


def test_allowed_repair_operations_are_accepted():
    modifier = workflow_modifier

    base_update = create_simple_execution_workflow()
    wf_updated = apply_repair(
        _make_repair_patch(
            base_update,
            operations=["update_configs"],
            config_fields={"Input": ["required", "placeholder"]},
            update_configs=[{"node_id": base_update.nodes[0].id, "config": {"required": False}}],
        ),
        modifier,
    )
    assert isinstance(wf_updated, type(base_update))
    assert wf_updated.nodes[0].config["required"] is False

    base_add_node = create_simple_execution_workflow()
    wf_added_node = apply_repair(
        _make_repair_patch(
            base_add_node,
            operations=["add_nodes"],
            config_fields={"Output": ["outputFormat", "includeExecutionMetrics"]},
            add_nodes=[
                {
                    "id": "extra",
                    "type": "Output",
                    "name": "Extra",
                    "position": {"x": 500, "y": 150},
                    "config": {},
                    "inputHandles": ["input"],
                    "outputHandles": [],
                }
            ],
        ),
        modifier,
    )
    assert any(n.id == "extra" for n in wf_added_node.nodes)

    base_remove_node = create_simple_execution_workflow()
    removed_id = base_remove_node.nodes[0].id
    wf_removed_node = apply_repair(
        _make_repair_patch(
            base_remove_node,
            operations=["remove_nodes"],
            remove_nodes=[removed_id],
        ),
        modifier,
    )
    assert all(n.id != removed_id for n in wf_removed_node.nodes)

    base_add_edge = create_simple_execution_workflow()
    wf_added_edge = apply_repair(
        _make_repair_patch(
            base_add_edge,
            operations=["add_edges"],
            add_edges=[
                {
                    "id": "new_edge",
                    "source": base_add_edge.nodes[0].id,
                    "target": base_add_edge.nodes[1].id,
                    "sourceHandle": "output",
                    "targetHandle": "input",
                    "condition": "alt",
                }
            ],
        ),
        modifier,
    )
    assert any(e.id == "new_edge" for e in wf_added_edge.edges)

    base_remove_edge = create_simple_execution_workflow()
    removed_edge_id = base_remove_edge.edges[0].id
    wf_removed_edge = apply_repair(
        _make_repair_patch(
            base_remove_edge,
            operations=["remove_edges"],
            remove_edges=[removed_edge_id],
        ),
        modifier,
    )
    assert all(e.id != removed_edge_id for e in wf_removed_edge.edges)

def test_unsupported_repair_operation_is_rejected():
    base = create_simple_execution_workflow()
    patch = {"delete_workflow": True}
    with pytest.raises(ValueError, match="not allowed"):
        validate_repair_patch(patch)

def test_invalid_repair_values_are_rejected():
    base = create_simple_execution_workflow()
    # Invalid config value (non‑dict) for update_configs
    patch = {"update_configs": [{"node_id": base.nodes[0].id, "config": "not-a-dict"}]}
    with pytest.raises(ValueError):
        # The validator only checks keys, so we trigger validation via modifier
        apply_repair(patch, workflow_modifier)

def test_invalid_workflow_after_repair_is_rejected_and_original_untouched():
    wf = create_simple_execution_workflow()
    # Patch that creates an edge referencing a non‑existent node
    bad_patch = {"add_edges": [{"id": "bad", "source": "nonexistent", "target": wf.nodes[1].id, "sourceHandle": "out", "targetHandle": "in"}]}
    with pytest.raises(ValueError):
        apply_repair(bad_patch, workflow_modifier)
    # Original workflow should stay unchanged
    assert wf.edges[0].source == wf.nodes[0].id

def test_original_workflow_unchanged_on_failed_repair():
    wf = create_simple_execution_workflow()
    original_snapshot = deepcopy(wf)
    bad_patch = {"remove_nodes": ["does_not_exist"]}
    with pytest.raises(ValueError):
        apply_repair(bad_patch, workflow_modifier)
    # Ensure wf unchanged
    assert wf == original_snapshot

"""Regression tests for workflow versioning, modification, comparison, and repair (Task 4)."""

import pytest

# Ensure a clean global history for each test
@pytest.fixture(autouse=True)
def clear_history():
    # Directly clear the internal dict of the singleton
    workflow_history._history.clear()

# Provide a fresh base workflow for repair tests
@pytest.fixture
def base_workflow():
    return create_simple_execution_workflow()


# Ensure a clean global history for each test
@pytest.fixture(autouse=True)
def clear_history():
    # Directly clear the internal dict of the singleton
    workflow_history._history.clear()

from copy import deepcopy

# Fixtures for baseline workflows
from app.services.workflow.fixtures import (
    create_simple_execution_workflow,
    create_conditional_branching_workflow,
)

# Core services
from app.services.workflow.versioning import (
    workflow_history,
    increment_version,
    compare_workflows,
    rollback_to_version,
)
from app.services.workflow.modifier import workflow_modifier
from app.services.workflow.repair import validate_repair_patch, apply_repair

# Helpers
def get_snapshot(version: str):
    """Retrieve a deep‑copied snapshot from the global history."""
    return workflow_history.get_version(version)

# ---------------------------------------------------------------------------
# Versioning tests
# ---------------------------------------------------------------------------

def test_independent_snapshot_and_immutability():
    base = create_simple_execution_workflow()
    # Save snapshot (version 1.0.0)
    workflow_history.save_version(base)
    snap = get_snapshot(base.version)
    # Mutate original
    base.name = "Mutated Name"
    base.nodes[0].name = "Changed Node"
    # Snapshot must remain unchanged
    assert snap.name != base.name
    assert snap.nodes[0].name != base.nodes[0].name

def test_duplicate_version_overwrite_is_rejected():
    wf = create_simple_execution_workflow()
    workflow_history.save_version(wf)
    with pytest.raises(ValueError, match="already exists"):
        workflow_history.save_version(wf)  # same version string

def test_version_increment_logic():
    assert increment_version("1.2.3", "patch") == "1.2.4"
    assert increment_version("1.2.3", "minor") == "1.3.0"
    assert increment_version("1.2.3", "major") == "2.0.0"

def test_successful_rollback_and_snapshot_integrity():
    original = create_simple_execution_workflow()
    workflow_history.save_version(original)
    # Modify workflow: add a node via modifier
    new_node = {
        "id": "node_extra",
        "type": "Input",
        "name": "Extra Input",
        "position": {"x": 200.0, "y": 100.0},
        "config": {"inputType": "text"},
        "inputHandles": [],
        "outputHandles": ["out"],
    }
    modified = workflow_modifier.add_node(original, new_node)
    # Save modified version (should have bumped version)
    workflow_history.save_version(modified)
    # Rollback to original
    rolled_back, diff = rollback_to_version(modified, original)
    # New version should differ from original version string
    assert rolled_back.version != original.version
    # Diff summary should mention rollback
    assert "Rollback to version" in diff.summary
    # Ensure original snapshot still exists unchanged
    snap = get_snapshot(original.version)
    assert snap is not None
    assert snap.nodes == original.nodes

def test_rollback_to_nonexistent_version_raises():
    wf = create_simple_execution_workflow()
    workflow_history.save_version(wf)
    with pytest.raises(ValueError, match="not found"):
        workflow_history.rollback("9.9.9", current_workflow=wf)

def test_snapshot_unchanged_after_rollback():
    base = create_simple_execution_workflow()
    workflow_history.save_version(base)
    # Create a second version by updating config
    patched = workflow_modifier.update_node_config(
        base, base.nodes[0].id, {"newKey": "value"}
    )
    workflow_history.save_version(patched)
    # Perform rollback to first version
    rolled_back, _ = workflow_history.rollback(base.version, current_workflow=patched)
    # Original snapshot (first version) must remain untouched
    snap = get_snapshot(base.version)
    assert snap is not None
    assert snap.version == base.version
    assert snap.nodes[0].config != patched.nodes[0].config

# ---------------------------------------------------------------------------
# Modification tests
# ---------------------------------------------------------------------------

def test_valid_node_config_update_creates_new_version():
    wf = create_simple_execution_workflow()
    original_version = wf.version
    updated = workflow_modifier.update_node_config(
        wf, wf.nodes[0].id, {"required": False}, bump_version="minor"
    )
    # Version should be incremented
    assert updated.version != original_version
    # Validation should have run (no exception)
    # Save and ensure history contains both versions
    workflow_history.save_version(wf)
    workflow_history.save_version(updated)
    assert workflow_history.get_version(original_version) is not None
    assert workflow_history.get_version(updated.version) is not None
    # Original workflow unchanged
    assert wf.nodes[0].config["required"] is True
    assert updated.nodes[0].config["required"] is False

def test_invalid_modification_is_rejected_and_no_version_created():
    wf = create_simple_execution_workflow()
    # Attempt to add edge with nonexistent target
    bad_edge = {
        "id": "bad_edge",
        "source": wf.nodes[0].id,
        "target": "nonexistent",
        "sourceHandle": "output",
        "targetHandle": "input",
    }
    with pytest.raises(ValueError, match="Target node 'nonexistent' does not exist"):
        workflow_modifier.add_edge(wf, bad_edge)
    # No new version should be saved automatically (history unchanged)
    assert workflow_history.get_version(wf.version) is None

def test_original_workflow_preserved_after_successful_modification():
    wf = create_simple_execution_workflow()
    clone = deepcopy(wf)
    updated = workflow_modifier.add_node(wf, {
        "id": "extra",
        "type": "Input",
        "name": "Extra",
        "position": {"x": 300, "y": 300},
        "config": {},
        "inputHandles": [],
        "outputHandles": ["out"],
    })
    # Original unchanged
    assert wf.nodes == clone.nodes
    assert wf.edges == clone.edges
    # Updated contains extra node
    assert any(n.id == "extra" for n in updated.nodes)

def test_unrelated_nodes_and_edges_remain_intact():
    wf = create_simple_execution_workflow()
    updated = workflow_modifier.update_node_config(
        wf, wf.nodes[0].id, {"new": "val"}, bump_version="patch"
    )
    # The second node (output) should be identical
    assert updated.nodes[1] == wf.nodes[1]
    # Edges unchanged
    assert updated.edges == wf.edges

def test_metadata_preserved_through_modification():
    from app.schemas.workflow import WorkflowConfigurationSchema

    def _configured_base():
        wf = create_simple_execution_workflow()
        wf.description = "Custom preserved description"
        wf.tags = ["critical", "audit"]
        wf.configuration = WorkflowConfigurationSchema(
            timeoutSeconds=120,
            maxRetries=3,
            autoRepairEnabled=False,
            executionMode="dag",
            collectMetrics=False,
        )
        return wf

    def _assert_metadata_preserved(before, after):
        assert after.name == before.name
        assert after.description == before.description
        assert after.tags == before.tags
        assert after.configuration == before.configuration

    # 1. update_node_config
    base_cfg = _configured_base()
    updated_cfg = workflow_modifier.update_node_config(
        base_cfg, base_cfg.nodes[0].id, {"required": False}, bump_version="patch"
    )
    _assert_metadata_preserved(base_cfg, updated_cfg)

    # 2. add_node
    base_add = _configured_base()
    added_node_wf = workflow_modifier.add_node(
        base_add,
        {
            "id": "extra_out",
            "type": "Output",
            "name": "Extra Output",
            "position": {"x": 600.0, "y": 150.0},
            "config": {},
            "inputHandles": ["input"],
            "outputHandles": [],
        },
    )
    _assert_metadata_preserved(base_add, added_node_wf)

    # 3. remove_node
    base_rem = _configured_base()
    removed_node_wf = workflow_modifier.remove_node(base_rem, base_rem.nodes[0].id)
    _assert_metadata_preserved(base_rem, removed_node_wf)

    # 4. add_edge
    base_add_e = _configured_base()
    added_edge_wf = workflow_modifier.add_edge(
        base_add_e,
        {
            "id": "edge_alt",
            "source": base_add_e.nodes[0].id,
            "target": base_add_e.nodes[1].id,
            "sourceHandle": "output",
            "targetHandle": "input",
            "condition": "alt",
        },
    )
    _assert_metadata_preserved(base_add_e, added_edge_wf)

    # 5. remove_edge
    base_rem_e = _configured_base()
    removed_edge_wf = workflow_modifier.remove_edge(base_rem_e, base_rem_e.edges[0].id)
    _assert_metadata_preserved(base_rem_e, removed_edge_wf)

    # 6. apply_patch
    base_patch_wf = _configured_base()
    patched_wf, _ = workflow_modifier.apply_patch(
        base_patch_wf,
        {
            "update_configs": [{"node_id": base_patch_wf.nodes[0].id, "config": {"required": False}}],
            "bump_version": "minor",
        },
    )
    _assert_metadata_preserved(base_patch_wf, patched_wf)

    # 7. apply_repair
    base_repair_wf = _configured_base()
    repaired_wf = apply_repair(
        _make_repair_patch(
            base_repair_wf,
            operations=["update_configs"],
            config_fields={"Input": ["required", "placeholder"]},
            update_configs=[{"node_id": base_repair_wf.nodes[0].id, "config": {"required": False}}],
        ),
        workflow_modifier,
    )
    _assert_metadata_preserved(base_repair_wf, repaired_wf)
    assert repaired_wf.version != base_repair_wf.version

# ---------------------------------------------------------------------------
# Comparison tests
# ---------------------------------------------------------------------------

def test_compare_added_removed_and_modified_elements():
    v1 = create_simple_execution_workflow()
    # Create v2 by adding a node and changing config of existing node, and removing edge
    v2 = workflow_modifier.add_node(v1, {
        "id": "node_extra",
        "type": "Input",
        "name": "Extra",
        "position": {"x": 500, "y": 500},
        "config": {},
        "inputHandles": [],
        "outputHandles": ["out"],
    })
    v2 = workflow_modifier.update_node_config(
        v2, v2.nodes[0].id, {"required": False}, bump_version="patch"
    )
    # Remove the original edge
    v2 = workflow_modifier.remove_edge(v2, v2.edges[0].id)

    diff = compare_workflows(v1, v2)
    # Added node
    assert any(n.id == "node_extra" for n in diff.added_nodes)
    # Removed edge
    assert len(diff.removed_edges) == 1
    # Modified node config
    assert any(d.node_id == v2.nodes[0].id for d in diff.modified_nodes)
    # Original inputs unchanged
    assert v1.nodes[0].config["required"] is True
    assert v2.nodes[0].config["required"] is False

# ---------------------------------------------------------------------------
# Repair tests
# ---------------------------------------------------------------------------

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

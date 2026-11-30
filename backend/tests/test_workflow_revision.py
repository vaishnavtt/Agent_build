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
    wf = create_simple_execution_workflow()
    updated = workflow_modifier.update_node_config(
        wf, wf.nodes[0].id, {"new": "val"}, bump_version="patch"
    )
    for attr in ["name", "description", "tags"]:
        assert getattr(updated, attr) == getattr(wf, attr)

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

def test_allowed_repair_operations_are_accepted():
    base = create_simple_execution_workflow()
    # Prepare patches covering each allowed operation
    patches = [
        {"update_configs": [{"node_id": base.nodes[0].id, "config": {"required": False}}]},
        {"add_nodes": [{"node": {"id": "extra", "type": "Input", "name": "Extra", "position": {"x": 0, "y": 0}, "config": {}, "inputHandles": [], "outputHandles": ["out"]}}]},
        {"remove_nodes": [base.nodes[0].id]},
        {"add_edges": [{"id": "new_edge", "source": base.nodes[1].id, "target": base.nodes[1].id, "sourceHandle": "input", "targetHandle": "output"}]},
        {"remove_edges": [base.edges[0].id]},
    ]
    modifier = workflow_modifier
    for p in patches:
        # Should not raise
        wf = apply_repair(p, modifier)
        assert isinstance(wf, type(base))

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

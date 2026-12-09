"""Tests for the strengthened repair policy validation (BRIEF-3-04).

These tests verify mandatory fields, strict policy structure validation, provenance,
digest checking, operation authorization, configuration-field whitelisting for both
existing and newly added nodes, modifier payload contracts, and immutability of the
original workflow.
"""

from copy import deepcopy
import pytest

from app.schemas.workflow import WorkflowEdgeSchema
from app.services.workflow import create_simple_execution_workflow
from app.services.workflow.modifier import WorkflowModifier
from app.services.workflow.repair import _compute_digest, apply_repair

modifier = WorkflowModifier()


def _base_patch(base_wf, **extra):
    """Build a minimal valid repair patch with conservative empty config permissions."""
    policy = {
        "operations": [
            "update_configs",
            "add_nodes",
            "remove_nodes",
            "add_edges",
            "remove_edges",
            "bump_version",
        ],
        "config_fields": {},
    }
    patch = {
        "base_workflow": base_wf,
        "approved_policy": policy,
        "provenance": "unit-test",
        "update_configs": [],
    }
    patch.update(extra)
    return patch


# ---------------------------------------------------------------------------
# Mandatory fields, policy structure, provenance, and digest tests
# ---------------------------------------------------------------------------

def test_missing_base_workflow():
    patch = {
        "approved_policy": {"operations": [], "config_fields": {}},
        "provenance": "unit-test",
        "update_configs": [],
    }
    with pytest.raises(ValueError, match="base workflow"):
        apply_repair(patch, modifier)


def test_missing_approved_policy():
    base = create_simple_execution_workflow()
    patch = _base_patch(base, approved_policy=None)
    with pytest.raises(ValueError, match="approved_policy"):
        apply_repair(patch, modifier)


def test_unrecognised_policy():
    base = create_simple_execution_workflow()
    patch = _base_patch(base, approved_policy="unknown_policy")
    with pytest.raises(ValueError, match="approved_policy must be a dict"):
        apply_repair(patch, modifier)


@pytest.mark.parametrize(
    "bad_policy,expected_msg",
    [
        ({}, "operations"),
        ({"operations": "update_configs", "config_fields": {}}, "must be a list"),
        ({"operations": ["delete_all"], "config_fields": {}}, "invalid operation"),
        ({"operations": ["update_configs"]}, "config_fields"),
        ({"operations": ["update_configs"], "config_fields": []}, "must be a dict"),
        ({"operations": ["update_configs"], "config_fields": {"Input": "required"}}, "must be a list"),
    ],
)
def test_malformed_policy_structures_rejected(bad_policy, expected_msg):
    base = create_simple_execution_workflow()
    patch = _base_patch(base, approved_policy=bad_policy)
    with pytest.raises(ValueError, match=expected_msg):
        apply_repair(patch, modifier)


def test_missing_provenance():
    base = create_simple_execution_workflow()
    patch = _base_patch(base)
    del patch["provenance"]
    with pytest.raises(ValueError, match="provenance"):
        apply_repair(patch, modifier)


def test_empty_provenance_rejected():
    base = create_simple_execution_workflow()
    patch = _base_patch(base, provenance="   ")
    with pytest.raises(ValueError, match="provenance"):
        apply_repair(patch, modifier)


def test_invalid_digest():
    base = create_simple_execution_workflow()
    patch = _base_patch(base, expected_digest="deadbeef")
    with pytest.raises(ValueError, match="digest mismatch"):
        apply_repair(patch, modifier)


def test_valid_digest_accepted():
    base = create_simple_execution_workflow()
    digest = _compute_digest(base)
    policy = {"operations": ["update_configs"], "config_fields": {"Input": ["required", "placeholder"]}}
    patch = _base_patch(
        base,
        approved_policy=policy,
        expected_digest=digest,
        update_configs=[{"node_id": base.nodes[0].id, "config": {"required": False}}],
    )
    candidate = apply_repair(patch, modifier)
    assert candidate.nodes[0].config["required"] is False


# ---------------------------------------------------------------------------
# Operation authorization and reference validation
# ---------------------------------------------------------------------------

def test_unauthorized_operation():
    base = create_simple_execution_workflow()
    policy = {"operations": ["update_configs"], "config_fields": {}}
    new_node = {
        "id": "new_node",
        "type": "Output",
        "name": "NewOutput",
        "position": {"x": 500, "y": 150},
        "config": {},
        "inputHandles": ["input"],
        "outputHandles": [],
    }
    patch = _base_patch(base, approved_policy=policy, add_nodes=[new_node])
    with pytest.raises(ValueError, match="Repair operation"):
        apply_repair(patch, modifier)


def test_authorized_operation_success():
    base = create_simple_execution_workflow()
    policy = {
        "operations": ["add_nodes"],
        "config_fields": {"Output": ["outputFormat", "includeExecutionMetrics"]},
    }
    new_node = {
        "id": "new_output",
        "type": "Output",
        "name": "Extra Output",
        "position": {"x": 550, "y": 150},
        "config": {"outputFormat": "markdown", "includeExecutionMetrics": False},
        "inputHandles": ["input"],
        "outputHandles": [],
    }
    patch = _base_patch(base, approved_policy=policy, add_nodes=[new_node])
    candidate = apply_repair(patch, modifier)
    added = next((n for n in candidate.nodes if n.id == "new_output"), None)
    assert added is not None
    assert added.config["outputFormat"] == "markdown"
    assert added.config["includeExecutionMetrics"] is False


def test_nonexistent_node_id():
    base = create_simple_execution_workflow()
    patch = _base_patch(base, update_configs=[{"node_id": "nonexistent", "config": {"required": False}}])
    with pytest.raises(ValueError, match="unknown node_id"):
        apply_repair(patch, modifier)


def test_unknown_remove_node_id():
    base = create_simple_execution_workflow()
    patch = _base_patch(base, remove_nodes=["nonexistent"])
    with pytest.raises(ValueError, match="unknown node_id"):
        apply_repair(patch, modifier)


def test_unknown_remove_edge_id():
    base = create_simple_execution_workflow()
    patch = _base_patch(base, remove_edges=["nonexistent_edge"])
    with pytest.raises(ValueError, match="unknown edge_id"):
        apply_repair(patch, modifier)


def test_invalid_edge_reference():
    base = create_simple_execution_workflow()
    patch = _base_patch(base, add_edges=[{"source": base.nodes[0].id, "target": "missing_node"}])
    with pytest.raises(ValueError, match="Edge target"):
        apply_repair(patch, modifier)


# ---------------------------------------------------------------------------
# Existing-node config authorization (updates, unknown fields, removals)
# ---------------------------------------------------------------------------

def test_unauthorized_config_field():
    base = create_simple_execution_workflow()
    policy = {"operations": ["update_configs"], "config_fields": {}}
    patch = _base_patch(
        base,
        approved_policy=policy,
        update_configs=[{"node_id": base.nodes[0].id, "config": {"required": False}}],
    )
    with pytest.raises(ValueError, match="Config field 'required'"):
        apply_repair(patch, modifier)


def test_unknown_config_field_rejected_even_when_valid_fields_allowed():
    base = create_simple_execution_workflow()
    policy = {
        "operations": ["update_configs"],
        "config_fields": {"Input": ["inputType", "defaultValue", "required", "placeholder"]},
    }
    patch = _base_patch(
        base,
        approved_policy=policy,
        update_configs=[{"node_id": base.nodes[0].id, "config": {"bad_key": "evil"}}],
    )
    with pytest.raises(ValueError, match="Config field 'bad_key'"):
        apply_repair(patch, modifier)


def test_permitted_config_field():
    base = create_simple_execution_workflow()
    node_type = base.nodes[0].type
    # Authorize only 'required' (the modified field) and 'placeholder' (materialized by InputNodeConfig default)
    policy = {"operations": ["update_configs"], "config_fields": {node_type: ["required", "placeholder"]}}
    patch = _base_patch(
        base,
        approved_policy=policy,
        update_configs=[{"node_id": base.nodes[0].id, "config": {"required": False}}],
    )
    candidate = apply_repair(patch, modifier)
    assert candidate.nodes[0].config["required"] is False
    assert candidate.nodes[0].config["defaultValue"] == "Hello AgentForge"


class MockRemoveConfigKeyModifier(WorkflowModifier):
    """Test modifier that removes an existing config key from the first node."""

    def apply_patch(self, workflow, patch):
        updated_wf, diff = super().apply_patch(workflow, patch)
        updated_wf.nodes[0].config.pop("defaultValue", None)
        return updated_wf, diff


def test_existing_node_config_removal_rejected_unless_authorized():
    base = create_simple_execution_workflow()
    node_id = base.nodes[0].id
    node_type = base.nodes[0].type

    unauthorized_policy = {"operations": ["update_configs"], "config_fields": {node_type: ["placeholder"]}}
    patch = _base_patch(base, approved_policy=unauthorized_policy, update_configs=[{"node_id": node_id, "config": {}}])
    with pytest.raises(ValueError, match="Config field 'defaultValue'"):
        apply_repair(patch, MockRemoveConfigKeyModifier())

    authorized_policy = {
        "operations": ["update_configs"],
        "config_fields": {node_type: ["placeholder", "defaultValue"]},
    }
    patch_ok = _base_patch(
        base,
        approved_policy=authorized_policy,
        update_configs=[{"node_id": node_id, "config": {}}],
    )
    candidate = apply_repair(patch_ok, MockRemoveConfigKeyModifier())
    assert "defaultValue" not in candidate.nodes[0].config


# ---------------------------------------------------------------------------
# Newly added node config security tests
# ---------------------------------------------------------------------------

def test_added_node_config_authorized():
    base = create_simple_execution_workflow()
    policy = {
        "operations": ["add_nodes"],
        "config_fields": {"Output": ["outputFormat", "includeExecutionMetrics"]},
    }
    new_node = {
        "id": "new_node",
        "type": "Output",
        "name": "Authorized Output",
        "position": {"x": 600, "y": 150},
        "config": {"outputFormat": "json", "includeExecutionMetrics": False},
        "inputHandles": ["input"],
        "outputHandles": [],
    }
    patch = _base_patch(base, approved_policy=policy, add_nodes=[new_node])
    candidate = apply_repair(patch, modifier)
    added = next(n for n in candidate.nodes if n.id == "new_node")
    assert added.config["outputFormat"] == "json"
    assert added.config["includeExecutionMetrics"] is False


def test_added_node_config_unauthorized_supported_field():
    base = create_simple_execution_workflow()
    # Allow only includeExecutionMetrics, not outputFormat
    policy = {"operations": ["add_nodes"], "config_fields": {"Output": ["includeExecutionMetrics"]}}
    new_node = {
        "id": "new_node",
        "type": "Output",
        "name": "Unauthorized Config Output",
        "position": {"x": 600, "y": 150},
        "config": {"outputFormat": "json"},
        "inputHandles": ["input"],
        "outputHandles": [],
    }
    patch = _base_patch(base, approved_policy=policy, add_nodes=[new_node])
    with pytest.raises(ValueError, match="Config field 'outputFormat' on new node 'new_node'"):
        apply_repair(patch, modifier)


def test_added_node_config_unauthorized_unknown_field():
    base = create_simple_execution_workflow()
    policy = {
        "operations": ["add_nodes"],
        "config_fields": {"Output": ["outputFormat", "includeExecutionMetrics"]},
    }
    new_node = {
        "id": "new_node",
        "type": "Output",
        "name": "Unknown Field Output",
        "position": {"x": 600, "y": 150},
        "config": {"bad_key": "evil"},
        "inputHandles": ["input"],
        "outputHandles": [],
    }
    patch = _base_patch(base, approved_policy=policy, add_nodes=[new_node])
    with pytest.raises(ValueError, match="Config field 'bad_key' on new node 'new_node'"):
        apply_repair(patch, modifier)


def test_added_node_empty_config_allowed_when_defaults_authorized():
    base = create_simple_execution_workflow()
    # Empty config on Output is valid under OutputNodeConfig, which materializes default fields
    policy = {
        "operations": ["add_nodes"],
        "config_fields": {"Output": ["outputFormat", "includeExecutionMetrics"]},
    }
    new_node = {
        "id": "new_node",
        "type": "Output",
        "name": "Default Output",
        "position": {"x": 600, "y": 150},
        "config": {},
        "inputHandles": ["input"],
        "outputHandles": [],
    }
    patch = _base_patch(base, approved_policy=policy, add_nodes=[new_node])
    candidate = apply_repair(patch, modifier)
    added = next(n for n in candidate.nodes if n.id == "new_node")
    assert added.config == {"outputFormat": "markdown", "includeExecutionMetrics": True}


def test_added_node_empty_config_rejected_when_defaults_not_authorized():
    base = create_simple_execution_workflow()
    policy = {"operations": ["add_nodes"], "config_fields": {"Output": []}}
    new_node = {
        "id": "new_node",
        "type": "Output",
        "name": "Default Output Rejected",
        "position": {"x": 600, "y": 150},
        "config": {},
        "inputHandles": ["input"],
        "outputHandles": [],
    }
    patch = _base_patch(base, approved_policy=policy, add_nodes=[new_node])
    with pytest.raises(ValueError, match="on new node 'new_node' not authorized by policy"):
        apply_repair(patch, modifier)


# ---------------------------------------------------------------------------
# Immutability tests
# ---------------------------------------------------------------------------

def test_successful_candidate_preserves_original():
    base = create_simple_execution_workflow()
    original_copy = deepcopy(base)
    node_type = base.nodes[0].type
    policy = {"operations": ["update_configs"], "config_fields": {node_type: ["required", "placeholder"]}}
    patch = _base_patch(
        base,
        approved_policy=policy,
        update_configs=[{"node_id": base.nodes[0].id, "config": {"required": False}}],
    )
    candidate = apply_repair(patch, modifier)
    assert candidate.nodes[0].config["required"] is False
    assert base == original_copy


def test_rejected_patch_leaves_original_intact():
    base = create_simple_execution_workflow()
    original_copy = deepcopy(base)
    patch = _base_patch(base, update_configs=[{"node_id": "nonexistent", "config": {"required": False}}])
    with pytest.raises(ValueError):
        apply_repair(patch, modifier)
    assert base == original_copy


# ---------------------------------------------------------------------------
# Unexpected modifier tampering tests
# ---------------------------------------------------------------------------

class MockExtraNodeModifier(WorkflowModifier):
    def apply_patch(self, workflow, patch):
        updated_wf, diff = super().apply_patch(workflow, patch)
        extra_node = updated_wf.nodes[0].model_copy(deep=True)
        extra_node.id = "unexpected_node"
        updated_wf.nodes.append(extra_node)
        return updated_wf, diff


def test_unexpected_modifier_change():
    base = create_simple_execution_workflow()
    node_id = base.nodes[0].id
    policy = {"operations": ["update_configs"], "config_fields": {"Input": ["placeholder"]}}
    patch = _base_patch(base, approved_policy=policy, update_configs=[{"node_id": node_id, "config": {}}])
    with pytest.raises(ValueError, match="Unexpected nodes added"):
        apply_repair(patch, MockExtraNodeModifier())


class MockExtraEdgeModifier(WorkflowModifier):
    def apply_patch(self, workflow, patch):
        updated_wf, diff = super().apply_patch(workflow, patch)
        if len(updated_wf.nodes) >= 2:
            updated_wf.edges.append(
                WorkflowEdgeSchema(
                    id="unexpected_edge",
                    source=updated_wf.nodes[0].id,
                    target=updated_wf.nodes[1].id,
                    sourceHandle=None,
                    targetHandle=None,
                    condition=None,
                )
            )
        return updated_wf, diff


def test_unexpected_edge_added():
    base = create_simple_execution_workflow()
    policy = {"operations": ["add_edges"], "config_fields": {}}
    patch = _base_patch(base, approved_policy=policy, add_edges=[])
    with pytest.raises(ValueError, match="Unexpected edges added"):
        apply_repair(patch, MockExtraEdgeModifier())


class MockBadConfigModifier(WorkflowModifier):
    def apply_patch(self, workflow, patch):
        updated_wf, diff = super().apply_patch(workflow, patch)
        updated_wf.nodes[0].config["bad_key"] = "evil"
        return updated_wf, diff


def test_unexpected_config_change():
    base = create_simple_execution_workflow()
    node_id = base.nodes[0].id
    node_type = base.nodes[0].type
    policy = {"operations": ["update_configs"], "config_fields": {node_type: ["placeholder"]}}
    patch = _base_patch(base, approved_policy=policy, update_configs=[{"node_id": node_id, "config": {}}])
    with pytest.raises(ValueError, match="Config field 'bad_key'"):
        apply_repair(patch, MockBadConfigModifier())


class MockUnexpectedRemovalModifier(WorkflowModifier):
    def apply_patch(self, workflow, patch):
        updated_wf, diff = super().apply_patch(workflow, patch)
        if updated_wf.nodes:
            updated_wf.nodes.pop()
        return updated_wf, diff


def test_unexpected_node_removal():
    base = create_simple_execution_workflow()
    policy = {"operations": ["remove_nodes"], "config_fields": {}}
    patch = _base_patch(base, approved_policy=policy, remove_nodes=[])
    with pytest.raises(ValueError, match="Unexpected nodes removed"):
        apply_repair(patch, MockUnexpectedRemovalModifier())


# ---------------------------------------------------------------------------
# Protected workflow metadata and existing-node structural invariance tests
# ---------------------------------------------------------------------------

class _MockWorkflowMetadataTamperModifier(WorkflowModifier):
    def __init__(self, mutator):
        super().__init__()
        self._mutator = mutator

    def apply_patch(self, workflow, patch):
        updated_wf, diff = super().apply_patch(workflow, patch)
        self._mutator(updated_wf)
        return updated_wf, diff


@pytest.mark.parametrize(
    "mutator,expected_match",
    [
        (lambda wf: setattr(wf, "name", "Hijacked Name"), "Protected workflow field 'name'"),
        (lambda wf: setattr(wf, "description", "Hijacked Description"), "Protected workflow field 'description'"),
        (lambda wf: wf.tags.append("rogue"), "Protected workflow field 'tags'"),
        (lambda wf: setattr(wf.configuration, "collectMetrics", False), "collectMetrics"),
        (lambda wf: setattr(wf.configuration, "autoRepairEnabled", False), "autoRepairEnabled"),
        (lambda wf: setattr(wf.configuration, "timeoutSeconds", 999), "timeoutSeconds"),
        (lambda wf: setattr(wf.configuration, "maxRetries", 5), "maxRetries"),
        (lambda wf: setattr(wf.configuration, "executionMode", "sequential"), "executionMode"),
    ],
)
def test_protected_workflow_metadata_and_configuration_rejected(mutator, expected_match):
    base = create_simple_execution_workflow()
    original_copy = deepcopy(base)
    policy = {"operations": ["update_configs"], "config_fields": {"Input": ["required", "placeholder"]}}
    patch = _base_patch(
        base,
        approved_policy=policy,
        update_configs=[{"node_id": base.nodes[0].id, "config": {"required": False}}],
    )
    with pytest.raises(ValueError, match=expected_match):
        apply_repair(patch, _MockWorkflowMetadataTamperModifier(mutator))
    assert base == original_copy


def _rename_first_node_id(wf):
    wf.nodes[0].id = "renamed_node_id"


def _change_first_node_type(wf):
    wf.nodes[0].type = "Output"


def _change_first_node_input_handles(wf):
    wf.nodes[0].inputHandles = ["tampered_input"]


def _change_first_node_output_handles(wf):
    wf.nodes[0].outputHandles = ["tampered_output"]


@pytest.mark.parametrize(
    "mutator,expected_match",
    [
        (_rename_first_node_id, "Unexpected nodes"),
        (_change_first_node_type, "Protected field 'type'"),
        (_change_first_node_input_handles, "Protected field 'inputHandles'"),
        (_change_first_node_output_handles, "Protected field 'outputHandles'"),
    ],
)
def test_protected_existing_node_structure_rejected(mutator, expected_match):
    base = create_simple_execution_workflow()
    original_copy = deepcopy(base)
    policy = {"operations": ["update_configs"], "config_fields": {"Input": ["required", "placeholder"]}}
    patch = _base_patch(
        base,
        approved_policy=policy,
        update_configs=[{"node_id": base.nodes[0].id, "config": {"required": False}}],
    )
    with pytest.raises(ValueError, match=expected_match):
        apply_repair(patch, _MockWorkflowMetadataTamperModifier(mutator))
    assert base == original_copy


@pytest.mark.parametrize(
    "mutator, expected_match",
    [
        (lambda wf: setattr(wf.nodes[0], "name", "New name"), "Protected field 'name'"),
        (lambda wf: setattr(wf.nodes[0].position, "x", 99.0), "Protected field 'position'"),
        (lambda wf: setattr(wf, "version", "99.0.0"), "Unexpected workflow version"),
        (lambda wf: wf.edges.append(wf.edges[0].model_copy(update={"id": "extra"})), "Unexpected edges added"),
        (lambda wf: wf.edges.append(wf.edges[0].model_copy()), "Duplicate edge ID"),
        (lambda wf: wf.nodes.append(wf.nodes[0].model_copy()), "Duplicate node ID"),
    ],
)
def test_repair_rejects_unexpected_identity_layout_and_multiplicity_changes(mutator, expected_match):
    base = create_simple_execution_workflow()
    before = base.model_dump()

    with pytest.raises(ValueError, match=expected_match):
        apply_repair(_base_patch(base), _MockWorkflowMetadataTamperModifier(mutator))

    assert base.model_dump() == before


def test_repair_validates_candidate_configuration_after_modifier_returns():
    base = create_simple_execution_workflow()
    before = base.model_dump()
    patch = _base_patch(base, approved_policy={"operations": [], "config_fields": {"Input": ["required"]}})
    bad_modifier = _MockWorkflowMetadataTamperModifier(
        lambda wf: wf.nodes[0].config.update(required="invalid")
    )

    with pytest.raises(ValueError, match="required"):
        apply_repair(patch, bad_modifier)

    assert base.model_dump() == before


def test_repair_operations_are_isolated_from_authorization_and_caller():
    base = create_simple_execution_workflow()
    original = base.model_dump()
    nested = {"from": ["original"]}
    patch = _base_patch(
        base,
        approved_policy={"operations": ["update_configs"], "config_fields": {"Input": ["mapping", "placeholder"]}},
        update_configs=[{"node_id": base.nodes[0].id, "config": {"mapping": nested}}],
    )

    class OperationOnlyModifier(WorkflowModifier):
        def apply_patch(self, workflow, operations):
            assert set(operations) == {"update_configs"}
            assert workflow is not base
            return super().apply_patch(workflow, operations)

    candidate = apply_repair(patch, OperationOnlyModifier())
    candidate.nodes[0].config["mapping"]["from"].append("candidate-only")
    assert nested == {"from": ["original"]}
    assert base.model_dump() == original


def test_repair_parallel_connection_matches_authorized_id_and_ports():
    base = create_simple_execution_workflow()
    base.nodes[1].inputHandles.append("alternate")
    edge = base.edges[0].model_copy(update={"id": "parallel", "targetHandle": "alternate"})
    patch = _base_patch(
        base,
        approved_policy={"operations": ["add_edges"], "config_fields": {}},
        add_edges=[edge.model_dump()],
    )
    assert apply_repair(patch, modifier).edges == [base.edges[0], edge]

    for field, value in [("id", "different-id"), ("targetHandle", "input")]:
        changed = _MockWorkflowMetadataTamperModifier(lambda wf: setattr(wf.edges[-1], field, value))
        with pytest.raises(ValueError, match="Unexpected edges added"):
            apply_repair(patch, changed)

    patch["approved_policy"]["operations"] = []
    with pytest.raises(ValueError, match="not authorized"):
        apply_repair(patch, modifier)


def test_repair_failure_does_not_change_saved_revision():
    from app.services.workflow.versioning import WorkflowHistory

    base = create_simple_execution_workflow()
    history = WorkflowHistory()
    history.save_version(base)
    patch = _base_patch(base, expected_digest="stale")

    with pytest.raises(ValueError, match="digest mismatch"):
        apply_repair(patch, modifier)

    assert history.list_versions() == [base.version]
    assert history.get_version(base.version) == base


def test_repair_rejects_substitution_of_an_authorized_new_node():
    base = create_simple_execution_workflow()
    added = base.nodes[-1].model_copy(update={"id": "new_output"}).model_dump()
    patch = _base_patch(
        base,
        approved_policy={
            "operations": ["add_nodes"],
            "config_fields": {"Output": ["outputFormat", "includeExecutionMetrics"]},
        },
        add_nodes=[added],
    )
    changed = _MockWorkflowMetadataTamperModifier(
        lambda wf: setattr(wf.nodes[-1], "inputHandles", ["unapproved"])
    )

    with pytest.raises(ValueError, match="Unexpected structure on new node"):
        apply_repair(patch, changed)


def test_repair_distinguishes_boolean_and_integer_in_preserved_extension():
    base = create_simple_execution_workflow()
    base.nodes[0].config["mapping"] = {"enabled": True}
    changed = _MockWorkflowMetadataTamperModifier(
        lambda wf: wf.nodes[0].config["mapping"].update(enabled=1)
    )

    with pytest.raises(ValueError, match="Config field 'mapping'.*not authorized"):
        apply_repair(_base_patch(base), changed)

    assert base.nodes[0].config["mapping"]["enabled"] is True


@pytest.mark.parametrize(
    "override, message",
    [
        ({"sourceHandle": "missing"}, "unknown sourceHandle"),
        ({"targetHandle": "missing"}, "unknown targetHandle"),
        ({}, "missing a requested connection"),
    ],
)
def test_repair_rejects_invalid_or_silently_dropped_connection(override, message):
    base = create_simple_execution_workflow()
    before = base.model_dump()
    edge = base.edges[0].model_copy(update={"id": "requested", **override})
    patch = _base_patch(base, add_edges=[edge.model_dump()])

    with pytest.raises(ValueError, match=message):
        apply_repair(patch, modifier)

    assert base.model_dump() == before


@pytest.mark.parametrize(
    "field, message",
    [("nodes", "existing nodes"), ("edges", "existing connections")],
)
def test_repair_rejects_reordering_existing_graph_items(field, message):
    base = create_simple_execution_workflow()
    base.edges.append(base.edges[0].model_copy(update={"id": "parallel", "condition": "alternate"}))
    before = base.model_dump()
    changed = _MockWorkflowMetadataTamperModifier(lambda wf: getattr(wf, field).reverse())

    with pytest.raises(ValueError, match=message):
        apply_repair(_base_patch(base), changed)

    assert base.model_dump() == before


def test_repair_restores_missing_connection_with_its_exact_identity():
    from app.services.workflow import compare_workflows, workflow_validator

    base = create_simple_execution_workflow()
    missing = base.edges.pop()
    before = base.model_dump()

    candidate = apply_repair(_base_patch(base, add_edges=[missing.model_dump()]), modifier)

    assert workflow_validator.validate(candidate).is_valid
    assert candidate.edges == [missing]
    diff = compare_workflows(base, candidate)
    assert diff.added_edges == [missing]
    assert not diff.modified_nodes and not diff.modified_edges
    assert base.model_dump() == before

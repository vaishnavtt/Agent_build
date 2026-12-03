"""Focused tests for the typed workflow schema and validator (BRIEF‑3‑02)."""

import pytest
from copy import deepcopy

from app.services.workflow import create_simple_execution_workflow, create_conditional_branching_workflow
from app.services.workflow.validator import WorkflowValidator

# ---------------------------------------------------------------------------
# Helper to obtain a clean validator instance
# ---------------------------------------------------------------------------
validator = WorkflowValidator()


# ---------------------------------------------------------------------------
# 1. Valid workflow acceptance
# ---------------------------------------------------------------------------
def test_valid_workflow_acceptance():
    wf = create_simple_execution_workflow()
    result = validator.validate(wf)
    assert result.is_valid
    assert not result.errors
    assert not result.warnings


# ---------------------------------------------------------------------------
# 2. Missing required workflow field (e.g. no name)
# ---------------------------------------------------------------------------
def test_missing_required_workflow_field():
    # Build a raw dict without the required top‑level field `name`
    wf_dict = create_simple_execution_workflow().dict()
    wf_dict.pop('name', None)
    # Pass the dict to the validator so it performs parsing validation.
    result = validator.validate(wf_dict)
    assert not result.is_valid
    # The validator uses the id `schema_syntax_error` for parsing failures.
    ids = {e.id for e in result.errors}
    assert "schema_syntax_error" in ids


# ---------------------------------------------------------------------------
# 3. Duplicate node IDs
# ---------------------------------------------------------------------------
def test_duplicate_node_ids():
    wf = deepcopy(create_simple_execution_workflow())
    # Duplicate the first node (same id)
    wf.nodes.append(wf.nodes[0])
    result = validator.validate(wf)
    assert not result.is_valid
    dup_ids = {e.id for e in result.errors if e.id.startswith("duplicate_node_id_")}
    # There should be exactly one duplicate‑node error for the repeated id
    assert any("duplicate_node_id_" in i for i in dup_ids)


# ---------------------------------------------------------------------------
# 4. Unsupported node type
# ---------------------------------------------------------------------------
def test_unsupported_node_type():
    wf = deepcopy(create_simple_execution_workflow())
    # Change the type of the first node to something unknown
    wf.nodes[0].type = "NonExistentType"
    result = validator.validate(wf)
    assert not result.is_valid
    ids = {e.id for e in result.errors}
    # Unsupported types get an id prefixed with `unsupported_type_`
    assert any(i.startswith("unsupported_type_") for i in ids)


# ---------------------------------------------------------------------------
# 5. Edge missing source
# ---------------------------------------------------------------------------
def test_edge_missing_source():
    wf = deepcopy(create_simple_execution_workflow())
    # Edge with a non‑existent source id
    wf.edges[0].source = "does_not_exist"
    result = validator.validate(wf)
    assert not result.is_valid
    # The validator adds a warning for the edge reference issue – it uses
    # the generic `connection` category; we check the description.
    assert any("source" in e.description for e in result.errors)


# ---------------------------------------------------------------------------
# 6. Edge missing target
# ---------------------------------------------------------------------------
def test_edge_missing_target():
    wf = deepcopy(create_simple_execution_workflow())
    wf.edges[0].target = "nowhere"
    result = validator.validate(wf)
    assert not result.is_valid
    assert any("target" in e.description for e in result.errors)


# ---------------------------------------------------------------------------
# 7. Duplicate edge IDs produce a warning (not an error)
# ---------------------------------------------------------------------------
def test_duplicate_edge_ids_warning():
    wf = deepcopy(create_simple_execution_workflow())
    # Clone the first edge – same id will appear twice
    dup_edge = deepcopy(wf.edges[0])
    wf.edges.append(dup_edge)
    result = validator.validate(wf)
    # The workflow is still considered valid (no error)
    assert result.is_valid
    # Duplicate edge ids are reported as warnings with id `duplicate_edge_id_<id>`
    warning_ids = {e.id for e in result.warnings}
    assert any(i.startswith("duplicate_edge_id_") for i in warning_ids)


# ---------------------------------------------------------------------------
# 8. Invalid node position (non‑float coordinates)
# ---------------------------------------------------------------------------
def test_invalid_node_position():
    # Build a dict and corrupt the position of the first node – supply a string instead of float
    wf_dict = create_simple_execution_workflow().dict()
    wf_dict['nodes'][0]['position']['x'] = "not_a_number"
    result = validator.validate(wf_dict)
    assert not result.is_valid
    assert any(e.id == "schema_syntax_error" for e in result.errors)


# ---------------------------------------------------------------------------
# 9. Invalid configuration type (config not a dict)
# ---------------------------------------------------------------------------
def test_invalid_configuration_type():
    # Build a raw dict and replace the config of the first node with a list
    wf_dict = create_simple_execution_workflow().dict()
    wf_dict['nodes'][0]['config'] = ["not", "a", "dict"]
    result = validator.validate(wf_dict)
    assert not result.is_valid
    # This is caught as a schema parsing error.
    assert any(e.id == "schema_syntax_error" for e in result.errors)


# ---------------------------------------------------------------------------
# 10. Component‑specific invalid configuration (LLM node temperature out of range)
# ---------------------------------------------------------------------------
def test_invalid_component_configuration():
    # Use a fixture that contains an LLM node.
    wf = create_conditional_branching_workflow()
    # Find the LLM node.
    llm_node = next((n for n in wf.nodes if n.type == "LLM"), None)
    assert llm_node is not None, "Fixture must contain an LLM node"
    # Set an out‑of‑range temperature (must be 0.0 – 1.0)
    llm_node.config["temperature"] = -0.5
    result = validator.validate(wf)
    assert not result.is_valid
    # Component validation errors are emitted with id `invalid_config_<node.id>`
    error_ids = {e.id for e in result.errors}
    assert any(i.startswith("invalid_config_") for i in error_ids)


# ---------------------------------------------------------------------------
# 11. Malformed workflow structure (nodes list is None)
# ---------------------------------------------------------------------------
def test_malformed_workflow_structure():
    wf = deepcopy(create_simple_execution_workflow())
    wf.nodes = None  # type: ignore[assignment] – make the node list invalid
    result = validator.validate(wf)
    assert not result.is_valid
    # The validator treats a missing node list as an empty workflow error.
    error_ids = {e.id for e in result.errors}
    assert "empty_workflow" in error_ids


# ---------------------------------------------------------------------------
# 12. Backward‑compatible fixture verification
# ---------------------------------------------------------------------------
def test_fixture_backward_compatibility():
    # The simple execution fixture should be accepted without warnings.
    wf = create_simple_execution_workflow()
    result = validator.validate(wf)
    assert result.is_valid
    # No warnings (duplicate edge ids would be a warning only).
    assert not result.warnings

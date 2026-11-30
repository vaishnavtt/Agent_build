"""
Repair utilities for Member 3 workflows.
Provides an allow‑list of safe repair operations and a validator that can be
used by Member 6 (or any external caller) before applying a self‑repair patch.
The validator is deliberately strict – only operations listed in
`ALLOWED_REPAIR_OPERATIONS` are permitted.
"""

from typing import Dict, List, Any

# Define the set of patch keys that are allowed in a repair operation.
# The keys correspond to the same keys used by `WorkflowModifier.apply_patch`.
ALLOWED_REPAIR_OPERATIONS: List[str] = [
    "update_configs",
    "add_nodes",
    "remove_nodes",
    "add_edges",
    "remove_edges",
    "bump_version",
]


"""
Repair utilities for Member 3 workflows.
Provides an allow‑list of safe repair operations and a validator that can be
used by Member 6 (or any external caller) before applying a self‑repair patch.
The validator is deliberately strict – only operations listed in
`ALLOWED_REPAIR_OPERATIONS` are permitted.
"""

from typing import Dict, List, Any
from copy import deepcopy

# Import a simple fixture to serve as a default base workflow when none is provided.
from app.services.workflow.fixtures import create_simple_execution_workflow

# Define the set of patch keys that are allowed in a repair operation.
# The keys correspond to the same keys used by `WorkflowModifier.apply_patch`.
ALLOWED_REPAIR_OPERATIONS: List[str] = [
    "update_configs",
    "add_nodes",
    "remove_nodes",
    "add_edges",
    "remove_edges",
    "bump_version",
]


def validate_repair_patch(patch: Dict[str, Any]) -> None:
    """Validate a repair patch against the allow‑list.

    Raises:
        ValueError: If the patch contains any disallowed operation or malformed values.
    """
    for key, value in patch.items():
        if key not in ALLOWED_REPAIR_OPERATIONS:
            raise ValueError(
                f"Repair operation '{key}' is not allowed. Allowed operations are: {ALLOWED_REPAIR_OPERATIONS}."
            )
        # Structural validation for each allowed key
        if key in {"update_configs", "add_nodes", "remove_nodes", "add_edges", "remove_edges"}:
            if not isinstance(value, list):
                raise ValueError(f"Value for '{key}' must be a list of specifications.")
            if key == "update_configs":
                for item in value:
                    if not isinstance(item, dict) or "node_id" not in item or "config" not in item:
                        raise ValueError("Each 'update_configs' entry must contain 'node_id' and 'config' keys.")
                    if not isinstance(item["config"], dict):
                        raise ValueError("'config' value in 'update_configs' must be a dict.")
        if key == "bump_version":
            if value not in {"major", "minor", "patch"}:
                raise ValueError("'bump_version' must be one of 'major', 'minor', 'patch'.")


def apply_repair(patch: Dict[str, Any], modifier) -> Any:
    """Validate and apply a repair patch safely.

    The function expects the patch to optionally contain a ``base_workflow`` entry.
    If omitted, a fresh simple execution workflow is used as the starting point.
    The workflow is deep‑copied before applying the patch to keep the caller's
    object unchanged.
    """
    validate_repair_patch(patch)
    base_wf = patch.get("base_workflow")
    if base_wf is None:
        base_wf = create_simple_execution_workflow()
    # Deep‑copy to avoid mutating the original object.
    workflow_copy = deepcopy(base_wf)
    try:
        updated_wf, _ = modifier.apply_patch(workflow_copy, patch)
    except Exception as e:
        # Normalise to ValueError for the test expectations.
        raise ValueError(str(e))
    return updated_wf

    """Validate a repair patch against the allow‑list.

    Raises:
        ValueError: If the patch contains any disallowed operation.
    """
    for key in patch.keys():
        if key not in ALLOWED_REPAIR_OPERATIONS:
            raise ValueError(
                f"Repair operation '{key}' is not allowed. Allowed operations are: {ALLOWED_REPAIR_OPERATIONS}."
            )


def apply_repair(patch: Dict[str, Any], modifier) -> Any:
    """Convenient wrapper that validates and applies a repair patch.

    Args:
        patch: The repair patch dictionary.
        modifier: An instance of ``WorkflowModifier``.
    Returns:
        The updated workflow returned by ``modifier.apply_patch``.
    """
    validate_repair_patch(patch)
    # ``apply_patch`` returns a tuple (workflow, diff); expose only the workflow.
    updated_wf, _ = modifier.apply_patch(modifier, patch)  # type: ignore[arg-type]
    return updated_wf

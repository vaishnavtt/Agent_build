"""Shared Capability & Tool Registry Catalog (Coordinated with Member 3 & Member 4).

Provides a single canonical source of truth for:
1. The 7 canonical workflow components and their input/output port definitions.
2. Supported Condition operators aligned with Member 3 & Member 4.
3. Registered Tool capabilities synchronized with Member 4's `PredefinedToolRegistry`.
"""

from typing import Dict, List, Any, Optional, Set
import json
from pathlib import Path

CATALOG_VERSION = "1.1.0-m4-synced"

# Canonical M4 tool definitions matching backend/app/engine/tool_registry.py on member-4
M4_CANONICAL_TOOLS: Dict[str, Dict[str, Any]] = {
    "calculator": {
        "name": "calculator",
        "description": "Safe arithmetic expression evaluator without code execution.",
        "protected_external": False,
        "required_params": ["expression"],
    },
    "text_formatter": {
        "name": "text_formatter",
        "description": "String transformations: upper, lower, title, strip, and metrics.",
        "protected_external": False,
        "required_params": ["text"],
    },
    "web_search": {
        "name": "web_search",
        "description": "Live web search via DuckDuckGo Instant Answer API.",
        "protected_external": False,
        "required_params": ["query"],
    },
    "json_parser": {
        "name": "json_parser",
        "description": "Safe JSON parsing and serializing.",
        "protected_external": False,
        "required_params": ["data"],
    },
    "http_request": {
        "name": "http_request",
        "description": "Safe external HTTP request dispatcher with SSRF protection.",
        "protected_external": True,
        "required_params": ["endpoint"],
    },
}

# Supported condition operators matching Member 3 & Member 4
SUPPORTED_CONDITION_OPERATORS: Set[str] = {
    "equals",
    "not_equals",
    "contains",
    "not_contains",
    "greater_than",
    "less_than",
    "greater_than_or_equal",
    "less_than_or_equal",
    "starts_with",
    "ends_with",
    "is_empty",
    "is_not_empty",
    "is_true",
    "is_false",
    "regex_match",
    "==",
    "!=",
    ">",
    "<",
    ">=",
    "<=",
}

# Canonical ports matching shared/node_definitions.json & Member 3 components.py
CANONICAL_PORTS: Dict[str, Dict[str, List[str]]] = {
    "Input": {"inputs": [], "outputs": ["output"]},
    "Document Reader": {"inputs": ["filePath"], "outputs": ["content", "metadata"]},
    "LLM": {"inputs": ["prompt", "context"], "outputs": ["response", "tokens"]},
    "Tool": {"inputs": ["params"], "outputs": ["result", "error"]},
    "Condition": {"inputs": ["input"], "outputs": ["true", "false"]},
    "Human Approval": {"inputs": ["payload"], "outputs": ["approved", "rejected"]},
    "Output": {"inputs": ["input"], "outputs": []},
}


def get_registered_tools(override_catalog: Optional[List[str]] = None) -> List[str]:
    """
    Returns registered tool names.
    1. Uses explicit override_catalog if provided by caller/test context.
    2. Dynamically queries Member 4's PredefinedToolRegistry if installed in runtime.
    3. Otherwise uses canonical M4-synced tool registry.
    """
    if override_catalog is not None:
        return [str(t).strip() for t in override_catalog if str(t).strip()]

    try:
        from app.engine.tool_registry import tool_registry  # type: ignore

        tools = tool_registry.list_tools()
        names = [t.get("name", "").strip() for t in tools if t.get("name")]
        if names:
            return names
    except (ImportError, ModuleNotFoundError):
        pass

    return list(M4_CANONICAL_TOOLS.keys())


def is_protected_external_tool(tool_name: str) -> bool:
    """Returns True if tool performs external outbound network/notification side effects."""
    t_lower = (tool_name or "").strip().lower()
    if t_lower in M4_CANONICAL_TOOLS:
        return bool(M4_CANONICAL_TOOLS[t_lower].get("protected_external", False))
    return t_lower in ("http_request", "email", "slack", "erp_sync")


def get_capability_catalog(override_tools: Optional[List[str]] = None) -> Dict[str, Any]:
    """Returns complete versioned capability catalog matching M3/M4 contracts."""
    registered = get_registered_tools(override_tools)
    tool_entries = []
    for name in registered:
        info = M4_CANONICAL_TOOLS.get(
            name,
            {
                "name": name,
                "description": f"Registered capability '{name}'",
                "protected_external": is_protected_external_tool(name),
                "required_params": [],
            },
        )
        tool_entries.append(info)

    node_defs_path = Path(__file__).resolve().parents[3] / "shared" / "node_definitions.json"
    components = list(CANONICAL_PORTS.keys())
    if node_defs_path.exists():
        try:
            raw = json.loads(node_defs_path.read_text(encoding="utf-8"))
            node_types = [n.get("type") for n in raw.get("nodeTypes", []) if n.get("type")]
            if node_types:
                components = node_types
        except Exception:
            pass

    return {
        "catalog_version": CATALOG_VERSION,
        "owner": "M4-ToolRegistry / M3-ComponentLibrary",
        "supported_components": components,
        "ports": CANONICAL_PORTS,
        "registered_tools": registered,
        "tools": tool_entries,
        "supported_condition_operators": sorted(SUPPORTED_CONDITION_OPERATORS),
    }

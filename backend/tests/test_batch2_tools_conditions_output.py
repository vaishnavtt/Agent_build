"""Batch 2 — M4-10 (tool execution), M4-11 (conditions/branching),
M4-13 (output aggregation).

Every test asserts the actual value or state, not merely SUCCESS status.
"""
import pytest

from app.engine.runner import execution_engine
from app.engine.types import (
    ExecutionStatus,
    ExecutionContext,
    NodeExecutionError,
    ToolExecutionError,
)
from app.engine.tool_registry import tool_registry
from app.engine.handlers.tool_node import ToolNodeHandler
from app.engine.handlers.condition_node import ConditionNodeHandler


def _ctx(exec_id="exec-b2"):
    return ExecutionContext(execution_id=exec_id, workflow_id="wf-b2")


# ===========================================================================
# M4-10 — Tool execution
# ===========================================================================

def test_tool_registry_contains_approved_tools():
    """M4-10: the registry exposes exactly the approved predefined tools and
    lookup is case-insensitive."""
    names = {t["name"] for t in tool_registry.list_tools()}
    assert {"calculator", "text_formatter", "web_search", "json_parser", "http_request"} <= names
    assert tool_registry.has_tool("Calculator")
    assert tool_registry.has_tool("TEXT_FORMATER".replace("TEXT_FORMATER", "text_formatter"))
    assert not tool_registry.has_tool("shell_exec")


@pytest.mark.asyncio
async def test_unknown_tool_rejected():
    handler = ToolNodeHandler()
    node = {"id": "n_bad", "name": "Evil", "config": {"toolName": "shell_exec"}}
    with pytest.raises(ToolExecutionError) as exc:
        await handler.execute(node, {}, _ctx())
    assert exc.value.node_id == "n_bad"
    assert "not registered" in str(exc.value) or "unknown tool" in str(exc.value).lower()


@pytest.mark.asyncio
async def test_calculator_missing_expression_rejected():
    """M4-10: calculator without an expression argument is an invalid-arg error."""
    handler = ToolNodeHandler()
    node = {"id": "n_calc", "name": "Calc", "config": {"toolName": "calculator"}}
    with pytest.raises(ToolExecutionError) as exc:
        await handler.execute(node, {"unrelated": "x"}, _ctx())
    assert "expression" in str(exc.value).lower()


@pytest.mark.asyncio
async def test_calculator_invalid_expression_rejected():
    """M4-10: a syntactically invalid expression must be rejected, not evaluated."""
    from app.engine.tool_registry import tool_calculator
    with pytest.raises(ToolExecutionError):
        await tool_calculator({"expression": "2 + * 3"}, None)
    with pytest.raises(ToolExecutionError):
        await tool_calculator({"expression": "__import__('os')"}, None)


@pytest.mark.asyncio
async def test_calculator_valid_expression_value():
    from app.engine.tool_registry import tool_calculator
    result = await tool_calculator({"expression": "2 + 3 * 4"}, None)
    assert result["result"] == 14.0
    assert result["formatted"] == "14.0"


@pytest.mark.asyncio
async def test_formatter_missing_text_rejected():
    """M4-10: formatter with no text-bearing argument must be an error,
    not a silent empty-string success (regression: previously returned '')."""
    from app.engine.tool_registry import tool_text_formatter
    with pytest.raises(ToolExecutionError) as exc:
        await tool_text_formatter({"operation": "upper"}, None)
    assert "text" in str(exc.value).lower()


@pytest.mark.asyncio
async def test_formatter_operation_matrix():
    """M4-10: all supported formatter operations produce the correct values."""
    from app.engine.tool_registry import tool_text_formatter
    assert (await tool_text_formatter({"text": "abc", "operation": "upper"}, None))["result"] == "ABC"
    assert (await tool_text_formatter({"text": "ABC", "operation": "lower"}, None))["result"] == "abc"
    assert (await tool_text_formatter({"text": "  pad  ", "operation": "strip"}, None))["result"] == "pad"
    r = await tool_text_formatter({"text": "one two three", "operation": "word_count"}, None)
    assert r["count"] == 3
    r2 = await tool_text_formatter({"text": "hello", "operation": "length"}, None)
    assert r2["length"] == 5


@pytest.mark.asyncio
async def test_json_parser_roundtrip():
    """M4-10: json_parser parses a string and stringifies data correctly."""
    from app.engine.tool_registry import tool_json_parser
    parsed = await tool_json_parser({"data": '{"k": "v9"}'}, None)
    assert parsed["result"] == {"k": "v9"}
    stringified = await tool_json_parser({"data": {"k": "v9"}, "mode": "stringify"}, None)
    assert "v9" in stringified["result"]
    with pytest.raises(ToolExecutionError):
        await tool_json_parser({"data": "{not json"}, None)


@pytest.mark.asyncio
async def test_http_tool_unsupported_method_rejected():
    """M4-10: PATCH is not an approved HTTP method — rejected outside candidate mode too."""
    from app.engine.tool_registry import tool_http_request
    with pytest.raises(ToolExecutionError) as exc:
        await tool_http_request({"url": "https://example.com", "method": "PATCH"}, None)
    assert "unsupported http method" in str(exc.value).lower()


@pytest.mark.asyncio
async def test_http_tool_requires_url():
    from app.engine.tool_registry import tool_http_request
    with pytest.raises(ToolExecutionError):
        await tool_http_request({"method": "GET"}, None)


# ===========================================================================
# M4-11 — Conditions and branching
# ===========================================================================

@pytest.mark.asyncio
@pytest.mark.parametrize("operator,input_val,expected,expected_branch", [
    ("==", "vip", "vip", "true"),
    ("==", "regular", "vip", "false"),
    ("!=", "regular", "vip", "true"),
    (">", 10, 7, "true"),
    (">", 5, 7, "false"),
    ("<", 3, 7, "true"),
    (">=", 7, 7, "true"),
    (">=", 6.9, 7, "false"),
    ("<=", 7, 7, "true"),
    ("contains", "hello agentforge", "agentforge", "true"),
    ("contains", "hello world", "agentforge", "false"),
    ("not_contains", "hello world", "agentforge", "true"),
    ("starts_with", "agentforge rocks", "agentforge", "true"),
    ("ends_with", "rocks agentforge", "agentforge", "true"),
    ("regex", "ticket-12345", r"ticket-\d+", "true"),
    ("is_true", True, None, "true"),
    ("is_true", False, None, "false"),
    ("is_false", False, None, "true"),
    ("is_empty", "", None, "true"),
    ("is_empty", "x", None, "false"),
    ("is_not_empty", "x", None, "true"),
])
async def test_condition_operator_matrix(operator, input_val, expected, expected_branch):
    """M4-11: every supported operator with typed operands resolves to the
    correct branch — numeric, string, boolean, presence and regex families."""
    handler = ConditionNodeHandler()
    node = {
        "id": "n_cond",
        "config": {"operator": operator, "variable": "field", "value": expected},
    }
    result = await handler.execute(node, {"field": input_val}, _ctx())
    assert result["branch"] == expected_branch, (
        f"operator '{operator}' with actual={input_val!r} expected={expected!r} "
        f"should take the {expected_branch} branch, got {result['branch']}"
    )


@pytest.mark.asyncio
async def test_condition_invalid_operator_rejected():
    """M4-11: an unsupported operator is rejected with an error, not silently
    evaluated as false."""
    handler = ConditionNodeHandler()
    node = {"id": "n_cond", "config": {"operator": "frobnicate", "variable": "x", "value": 1}}
    with pytest.raises(NodeExecutionError) as exc:
        await handler.execute(node, {"x": 1}, _ctx())
    assert "unsupported condition operator" in str(exc.value).lower()
    assert exc.value.node_id == "n_cond"


@pytest.mark.asyncio
async def test_condition_string_comparison_typed():
    """M4-11: string comparisons are typed — '10' == 10 must compare as strings
    when not numerically coercible, and string 'abc' vs 'abc' equals true."""
    handler = ConditionNodeHandler()
    node = {"id": "n_s", "config": {"operator": "==", "variable": "s", "value": "abc"}}
    r = await handler.execute(node, {"s": "abc"}, _ctx())
    assert r["branch"] == "true"
    # numeric-string coercion: "10" == 10 compares numerically as 10.0
    node2 = {"id": "n_n", "config": {"operator": "==", "variable": "n", "value": 10}}
    r2 = await handler.execute(node2, {"n": "10"}, _ctx())
    assert r2["branch"] == "true"


_NESTED_WF = {
    "id": "wf_nested_cond",
    "nodes": [
        {"id": "n_in", "type": "Input", "name": "Score", "config": {}},
        # c1 reads the Input's primary 'output' payload
        {"id": "n_c1", "type": "Condition", "name": "ScoreGate", "config": {"operator": ">=", "variable": "output", "value": 7}},
        # c2 is nested behind c1 and reads c1's resolved 'value' key
        {"id": "n_c2", "type": "Condition", "name": "EliteGate", "config": {"operator": ">=", "variable": "value", "value": 9}},
        {"id": "n_a", "type": "Tool", "name": "PathA", "config": {"toolName": "text_formatter", "operation": "upper"}},
        {"id": "n_b", "type": "Tool", "name": "PathB", "config": {"toolName": "text_formatter", "operation": "lower"}},
        {"id": "n_c", "type": "Tool", "name": "PathC", "config": {"toolName": "text_formatter", "operation": "title"}},
        {"id": "n_out", "type": "Output", "name": "Out", "config": {"outputFormat": "text"}},
    ],
    "edges": [
        {"id": "e1", "source": "n_in", "target": "n_c1"},
        {"id": "e2", "source": "n_c1", "target": "n_c2", "sourceHandle": "true"},
        {"id": "e3", "source": "n_c1", "target": "n_c", "sourceHandle": "false"},
        {"id": "e4", "source": "n_c2", "target": "n_a", "sourceHandle": "true"},
        {"id": "e5", "source": "n_c2", "target": "n_b", "sourceHandle": "false"},
        {"id": "e6", "source": "n_a", "target": "n_out"},
        {"id": "e7", "source": "n_b", "target": "n_out"},
        {"id": "e8", "source": "n_c", "target": "n_out"},
    ],
}


@pytest.mark.asyncio
async def test_nested_conditions_three_paths():
    """M4-11: nested conditions route to exactly one of three terminal paths.
    score 9+ → PathA; 7–8 → PathB; <7 → PathC.  Only the selected path's node
    executes; the others are SKIPPED."""
    # score 10 → PathA (upper), PathB/PathC skipped
    r10 = await execution_engine.execute(dict(_NESTED_WF), {"n_in": 10})
    assert r10.status == ExecutionStatus.SUCCESS, r10.error_message
    states = {log.node_id: log.status for log in r10.node_logs}
    assert states["n_a"] == ExecutionStatus.SUCCESS, (
        f"score=10 must execute PathA. States: {states}"
    )
    assert states["n_b"] == ExecutionStatus.SKIPPED
    assert states["n_c"] == ExecutionStatus.SKIPPED
    # PathA received the branch payload (the score 10) and uppercased it
    assert "10" in str(r10.result), (
        f"M4-11: PathA did not receive the branch payload. Got: {str(r10.result)[:200]}"
    )

    # score 8 → PathB (lower), PathA/PathC skipped
    r8 = await execution_engine.execute(dict(_NESTED_WF), {"n_in": 8})
    states8 = {log.node_id: log.status for log in r8.node_logs}
    assert states8["n_b"] == ExecutionStatus.SUCCESS, (
        f"score=8 must execute PathB. States: {states8}"
    )
    assert states8["n_a"] == ExecutionStatus.SKIPPED
    assert states8["n_c"] == ExecutionStatus.SKIPPED

    # score 3 → PathC (title), PathA/PathB skipped
    r3 = await execution_engine.execute(dict(_NESTED_WF), {"n_in": 3})
    states3 = {log.node_id: log.status for log in r3.node_logs}
    assert states3["n_c"] == ExecutionStatus.SUCCESS, (
        f"score=3 must execute PathC. States: {states3}"
    )
    assert states3["n_a"] == ExecutionStatus.SKIPPED
    assert states3["n_b"] == ExecutionStatus.SKIPPED


# ===========================================================================
# M4-13 — Output aggregation
# ===========================================================================

@pytest.mark.asyncio
async def test_output_two_source_merge():
    """M4-13: an Output node with two independent upstream Inputs must
    aggregate BOTH values — a single-source result is incomplete."""
    workflow = {
        "id": "wf_two_source",
        "nodes": [
            {"id": "srcA", "type": "Input", "name": "Source A", "config": {}},
            {"id": "srcB", "type": "Input", "name": "Source B", "config": {}},
            {"id": "n_out", "type": "Output", "name": "Merged", "config": {"outputFormat": "json"}},
        ],
        "edges": [
            {"id": "ea", "source": "srcA", "target": "n_out"},
            {"id": "eb", "source": "srcB", "target": "n_out"},
        ],
    }
    report = await execution_engine.execute(
        workflow, {"srcA": "VALUE_ALPHA", "srcB": "VALUE_BETA"}
    )
    assert report.status == ExecutionStatus.SUCCESS, report.error_message
    result_str = str(report.result)
    assert "VALUE_ALPHA" in result_str, (
        f"M4-13: upstream A missing from merged output. Got: {result_str[:300]}"
    )
    assert "VALUE_BETA" in result_str, (
        f"M4-13: upstream B missing from merged output. Got: {result_str[:300]}"
    )


_MERGE_WF = {
    "id": "wf_merge_tools",
    "nodes": [
        {"id": "n_in", "type": "Input", "name": "In", "config": {}},
        {"id": "n_up", "type": "Tool", "name": "Upper", "config": {"toolName": "text_formatter", "operation": "upper"}},
        {"id": "n_cnt", "type": "Tool", "name": "Count", "config": {"toolName": "text_formatter", "operation": "word_count"}},
        {"id": "n_out", "type": "Output", "name": "Merged", "config": {"outputFormat": "json"}},
    ],
    "edges": [
        {"id": "e1", "source": "n_in", "target": "n_up"},
        {"id": "e2", "source": "n_in", "target": "n_cnt"},
        {"id": "e3", "source": "n_up", "target": "n_out"},
        {"id": "e4", "source": "n_cnt", "target": "n_out"},
    ],
}


@pytest.mark.asyncio
async def test_output_merged_values_from_both_tools():
    """M4-13: two parallel tool branches (upper-case transform and word count)
    must BOTH appear in the merged output — asserting actual values, not just
    SUCCESS status."""
    report = await execution_engine.execute(
        dict(_MERGE_WF), {"n_in": "alpha bravo charlie"}
    )
    assert report.status == ExecutionStatus.SUCCESS, report.error_message
    result_str = str(report.result)
    assert "ALPHA BRAVO CHARLIE" in result_str, (
        f"M4-13: upper-branch value missing from merged output. Got: {result_str[:400]}"
    )
    assert "'count': 3" in result_str or "3" in result_str, (
        f"M4-13: word-count branch value missing from merged output. Got: {result_str[:400]}"
    )


@pytest.mark.asyncio
async def test_output_named_port_result_structure():
    """M4-13: the Output handler's own output structure exposes the result under
    the 'result' key with 'format' and 'raw' aggregation keys — the named ports
    of the Output node contract."""
    from app.engine.handlers.output_node import OutputNodeHandler
    handler = OutputNodeHandler()
    node = {"id": "n_out", "config": {"outputFormat": "json"}}
    out = await handler.execute(node, {"output": {"x": 1}, "n2": {"y": 2}}, _ctx())
    assert set(out.keys()) >= {"result", "format", "raw", "status"}
    assert out["format"] == "json"
    assert out["raw"] == {"output": {"x": 1}, "n2": {"y": 2}}
    assert out["status"] == "COMPLETED"


@pytest.mark.asyncio
async def test_output_missing_upstream_value_not_fabricated():
    """M4-13: an Output node whose upstream produced nothing must not invent a
    value — the result reflects the empty incoming data honestly."""
    from app.engine.handlers.output_node import OutputNodeHandler
    handler = OutputNodeHandler()
    node = {"id": "n_out", "config": {}}
    out = await handler.execute(node, {}, _ctx())
    # primary_result falls back to the (empty) incoming dict — no invention
    assert out["raw"] == {}


# ===========================================================================
# M4-13 — diamond join output VALUE (the taken branch's content, not just status)
# ===========================================================================

_DIAMOND_WF = {
    "id": "wf_diamond_value",
    "nodes": [
        {"id": "n_in", "type": "Input", "name": "Input", "config": {}},
        {"id": "n_cond", "type": "Condition", "name": "Branch", "config": {"operator": "==", "variable": "output", "value": "vip"}},
        {"id": "n_vip", "type": "Tool", "name": "VipUpper", "config": {"toolName": "text_formatter", "operation": "upper"}},
        {"id": "n_std", "type": "Tool", "name": "StdLower", "config": {"toolName": "text_formatter", "operation": "lower"}},
        {"id": "n_join", "type": "Output", "name": "Join", "config": {"outputFormat": "text"}},
    ],
    "edges": [
        {"id": "e1", "source": "n_in", "target": "n_cond"},
        {"id": "e_true", "source": "n_cond", "target": "n_vip", "sourceHandle": "true"},
        {"id": "e_false", "source": "n_cond", "target": "n_std", "sourceHandle": "false"},
        {"id": "j1", "source": "n_vip", "target": "n_join"},
        {"id": "j2", "source": "n_std", "target": "n_join"},
    ],
}


@pytest.mark.asyncio
async def test_diamond_join_output_value_from_taken_branch():
    """M4-13: after a conditional branch join, the Output must contain the TAKEN
    branch's transformed value — uppercased for vip, lowercased for regular —
    asserting actual output content, not merely SUCCESS."""
    r_vip = await execution_engine.execute(dict(_DIAMOND_WF), {"n_in": "vip"})
    assert r_vip.status == ExecutionStatus.SUCCESS, r_vip.error_message
    vip_out = str(r_vip.result)
    assert "VIP" in vip_out, (
        f"M4-13: vip run must carry the uppercased branch value. Got: {vip_out[:200]}"
    )
    # the untaken branch's transformation must NOT be the delivered value
    states = {log.node_id: log.status for log in r_vip.node_logs}
    assert states["n_std"] == ExecutionStatus.SKIPPED

    r_std = await execution_engine.execute(dict(_DIAMOND_WF), {"n_in": "Regular"})
    assert r_std.status == ExecutionStatus.SUCCESS, r_std.error_message
    std_out = str(r_std.result)
    assert "regular" in std_out.lower()
    states_std = {log.node_id: log.status for log in r_std.node_logs}
    assert states_std["n_vip"] == ExecutionStatus.SKIPPED
    assert states_std["n_std"] == ExecutionStatus.SUCCESS


# ===========================================================================
# M4-13 — OutputNodeHandler falsy preservation & explicit None fallback
# ===========================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value",
    [False, 0, ""],
    ids=["boolean-false", "numeric-zero", "empty-string"],
)
async def test_output_preserves_falsy_values_in_json(value):
    """OutputNodeHandler must preserve False, 0, and '' rather than falling
    back to secondary keys or the raw incoming_data dict."""
    from app.engine.handlers.output_node import OutputNodeHandler
    handler = OutputNodeHandler()
    node = {"id": "n_out", "config": {"outputFormat": "json"}}
    out = await handler.execute(
        node,
        {"output": value, "text": "fallback-should-not-win"},
        _ctx(),
    )
    assert out["result"] == value
    assert type(out["result"]) is type(value)


@pytest.mark.asyncio
async def test_output_none_falls_back_to_secondary_keys_or_incoming_dict():
    """Explicit None on 'output' means absent and follows the fallback order."""
    from app.engine.handlers.output_node import OutputNodeHandler
    handler = OutputNodeHandler()
    node = {"id": "n_out", "config": {"outputFormat": "json"}}

    out_resp = await handler.execute(
        node,
        {"output": None, "response": "from-response", "result": "from-result"},
        _ctx(),
    )
    assert out_resp["result"] == "from-response"

    raw_payload = {"output": None, "custom": 123}
    out_raw = await handler.execute(node, raw_payload, _ctx())
    assert out_raw["result"] == raw_payload


@pytest.mark.asyncio
async def test_output_falsy_values_with_text_and_markdown_formats():
    """Text and Markdown formats must still render falsy primary values."""
    from app.engine.handlers.output_node import OutputNodeHandler
    handler = OutputNodeHandler()

    out_text = await handler.execute(
        {"id": "n_out", "config": {"outputFormat": "text"}},
        {"output": False, "text": "Fallback"},
        _ctx(),
    )
    assert out_text["result"] == "False"

    out_md = await handler.execute(
        {"id": "n_out", "config": {"outputFormat": "markdown"}},
        {"output": 0, "text": "Fallback"},
        _ctx(),
    )
    assert out_md["result"] == "### Workflow Result\n\n0"


@pytest.mark.asyncio
async def test_input_to_output_end_to_end_preserves_false_and_zero():
    """End-to-end Input -> Output graph preserves False and 0 without lossy coercion."""
    wf_false = {
        "id": "wf_e2e_false",
        "nodes": [
            {"id": "n_in", "type": "Input", "name": "In", "config": {"inputType": "boolean"}},
            {"id": "n_out", "type": "Output", "name": "Out", "config": {"outputFormat": "json"}},
        ],
        "edges": [{"id": "e1", "source": "n_in", "target": "n_out"}],
    }
    rep_false = await execution_engine.execute(wf_false, {"n_in": False})
    assert rep_false.status == ExecutionStatus.SUCCESS
    assert rep_false.result["result"] is False

    wf_zero = {
        "id": "wf_e2e_zero",
        "nodes": [
            {"id": "n_in", "type": "Input", "name": "In", "config": {"inputType": "number"}},
            {"id": "n_out", "type": "Output", "name": "Out", "config": {"outputFormat": "json"}},
        ],
        "edges": [{"id": "e1", "source": "n_in", "target": "n_out"}],
    }
    rep_zero = await execution_engine.execute(wf_zero, {"n_in": 0})
    assert rep_zero.status == ExecutionStatus.SUCCESS
    assert rep_zero.result["result"] == 0
    assert type(rep_zero.result["result"]) is int


# ===========================================================================
# M3 Compatibility — Condition regex_match, Named Handles, Duplicate Edge IDs
# ===========================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "operator,input_val,pattern,expected_branch",
    [
        ("regex_match", "ticket-9042", r"ticket-\d+", "true"),
        ("regex_match", "order-abc", r"ticket-\d+", "false"),
        ("regex", "ticket-9042", r"ticket-\d+", "true"),
    ],
)
async def test_condition_regex_match_and_legacy_regex(operator, input_val, pattern, expected_branch):
    """Canonical M3 'regex_match' and legacy 'regex' both evaluate matches and non-matches."""
    from app.engine.handlers.condition_node import ConditionNodeHandler
    handler = ConditionNodeHandler()
    node = {
        "id": "n_cond",
        "name": "Cond",
        "config": {"operator": operator, "field": "val", "value": pattern},
    }
    res = await handler.execute(node, {"val": input_val}, _ctx())
    assert res["branch"] == expected_branch


@pytest.mark.asyncio
async def test_condition_regex_match_invalid_pattern_rejected():
    """Invalid regular expression under 'regex_match' raises NodeExecutionError."""
    from app.engine.handlers.condition_node import ConditionNodeHandler
    from app.engine.types import NodeExecutionError
    handler = ConditionNodeHandler()
    node = {
        "id": "n_cond",
        "name": "Cond",
        "config": {"operator": "regex_match", "field": "val", "value": "[unclosed"},
    }
    with pytest.raises(NodeExecutionError, match="Invalid regex pattern"):
        await handler.execute(node, {"val": "abc"}, _ctx())


def test_graph_rejects_unknown_declared_source_and_target_handles():
    """Explicit unknown sourceHandle or targetHandle is rejected when the node declares handles."""
    from app.engine.graph import WorkflowGraph
    from app.engine.types import WorkflowValidationError

    nodes = [
        {"id": "n1", "type": "Input", "outputHandles": ["output"], "config": {}},
        {"id": "n2", "type": "Output", "inputHandles": ["input"], "config": {}},
    ]

    with pytest.raises(WorkflowValidationError, match="unknown sourceHandle"):
        WorkflowGraph(
            nodes,
            [{"id": "e1", "source": "n1", "target": "n2", "sourceHandle": "bogus_out"}],
        )

    with pytest.raises(WorkflowValidationError, match="unknown targetHandle"):
        WorkflowGraph(
            nodes,
            [{"id": "e1", "source": "n1", "target": "n2", "targetHandle": "bogus_in"}],
        )


def test_graph_preserves_valid_and_omitted_handles():
    """Declared valid handles and legacy omitted handles both pass graph validation."""
    from app.engine.graph import WorkflowGraph

    nodes_declared = [
        {"id": "n1", "type": "Input", "outputHandles": ["output"], "config": {}},
        {"id": "n2", "type": "Output", "inputHandles": ["input"], "config": {}},
    ]
    g1 = WorkflowGraph(
        nodes_declared,
        [{"id": "e1", "source": "n1", "target": "n2", "sourceHandle": "output", "targetHandle": "input"}],
    )
    assert g1.get_topological_order() == ["n1", "n2"]

    nodes_legacy = [
        {"id": "n1", "type": "Input", "config": {}},
        {"id": "n2", "type": "Output", "config": {}},
    ]
    g2 = WorkflowGraph(nodes_legacy, [{"id": "e1", "source": "n1", "target": "n2"}])
    assert g2.get_topological_order() == ["n1", "n2"]


def test_graph_rejects_duplicate_nonempty_edge_ids():
    """Duplicate non-empty edge IDs must be rejected during WorkflowGraph validation."""
    from app.engine.graph import WorkflowGraph
    from app.engine.types import WorkflowValidationError

    nodes = [
        {"id": "n1", "type": "Input", "config": {}},
        {"id": "n2", "type": "Tool", "config": {}},
        {"id": "n3", "type": "Output", "config": {}},
    ]
    edges = [
        {"id": "dup-edge", "source": "n1", "target": "n2"},
        {"id": "dup-edge", "source": "n2", "target": "n3"},
    ]
    with pytest.raises(WorkflowValidationError, match="Duplicate edge id 'dup-edge'"):
        WorkflowGraph(nodes, edges)


@pytest.mark.asyncio
async def test_graph_allows_parallel_edges_with_distinct_ids_in_diamond():
    """Parallel edges with distinct IDs and conditional diamond joins continue to work."""
    wf = {
        "id": "wf_parallel_diamond",
        "nodes": [
            {"id": "n_in", "type": "Input", "outputHandles": ["output"], "config": {"inputType": "text"}},
            {
                "id": "n_cond",
                "type": "Condition",
                "inputHandles": ["input"],
                "outputHandles": ["true", "false"],
                "config": {"operator": "regex_match", "field": "output", "value": r"^ok-\d+$"},
            },
            {"id": "n_true", "type": "Tool", "config": {"toolName": "text_formatter", "operation": "uppercase"}},
            {"id": "n_false", "type": "Tool", "config": {"toolName": "text_formatter", "operation": "lowercase"}},
            {"id": "n_out", "type": "Output", "inputHandles": ["input"], "config": {"outputFormat": "json"}},
        ],
        "edges": [
            {"id": "e_in_cond", "source": "n_in", "target": "n_cond", "sourceHandle": "output", "targetHandle": "input"},
            {"id": "e_cond_true", "source": "n_cond", "target": "n_true", "sourceHandle": "true"},
            {"id": "e_cond_false", "source": "n_cond", "target": "n_false", "sourceHandle": "false"},
            {"id": "e_true_out_1", "source": "n_true", "target": "n_out", "targetHandle": "input"},
            {"id": "e_true_out_2", "source": "n_true", "target": "n_out", "sourceHandle": "result"},
            {"id": "e_false_out", "source": "n_false", "target": "n_out", "targetHandle": "input"},
        ],
    }
    report = await execution_engine.execute(wf, {"n_in": "ok-42"})
    assert report.status == ExecutionStatus.SUCCESS, report.error_message
    states = {log.node_id: log.status for log in report.node_logs}
    assert states["n_true"] == ExecutionStatus.SUCCESS
    assert states["n_false"] == ExecutionStatus.SKIPPED
    assert states["n_out"] == ExecutionStatus.SUCCESS


def test_graph_rejects_isolated_node_in_multinode_workflow():
    """M3 topology rule: a completely isolated node (0 incoming, 0 outgoing)
    in a multi-node workflow must be rejected with WorkflowValidationError."""
    from app.engine.graph import WorkflowGraph
    from app.engine.types import WorkflowValidationError

    nodes = [
        {"id": "n_in", "type": "Input", "config": {}},
        {"id": "n_out", "type": "Output", "config": {}},
        {"id": "n_orphan", "type": "Tool", "config": {}},
    ]
    edges = [{"id": "e1", "source": "n_in", "target": "n_out"}]
    with pytest.raises(WorkflowValidationError, match="orphaned node 'n_orphan'"):
        WorkflowGraph(nodes, edges)


def test_graph_preserves_single_node_and_connected_workflows():
    """Single-node workflows and connected multi-node workflows (including
    non-Input entry nodes with outgoing edges) must remain valid."""
    from app.engine.graph import WorkflowGraph

    g_single = WorkflowGraph([{"id": "n_only", "type": "Input", "config": {}}], [])
    assert g_single.get_topological_order() == ["n_only"]

    # Non-Input node with out_count > 0 (M3 warning only, not an isolated-node error)
    g_connected = WorkflowGraph(
        [
            {"id": "n_in", "type": "Input", "config": {}},
            {"id": "n_tool", "type": "Tool", "config": {}},
            {"id": "n_out", "type": "Output", "config": {}},
        ],
        [
            {"id": "e1", "source": "n_in", "target": "n_out"},
            {"id": "e2", "source": "n_tool", "target": "n_out"},
        ],
    )
    assert set(g_connected.get_topological_order()) == {"n_in", "n_tool", "n_out"}

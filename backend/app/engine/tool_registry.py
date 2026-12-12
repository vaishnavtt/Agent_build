import ast
import operator as op
import json
from typing import Dict, Any, Callable, Awaitable, List
import httpx
from app.engine.security import validate_outbound_url, redact_text
from app.engine.types import ToolExecutionError


# Supported math operators for safe AST evaluation (strictly NO eval or exec)
_SAFE_OPERATORS = {
    ast.Add: op.add,
    ast.Sub: op.sub,
    ast.Mult: op.mul,
    ast.Div: op.truediv,
    ast.FloorDiv: op.floordiv,
    ast.Mod: op.mod,
    ast.Pow: op.pow,
    ast.USub: op.neg,
    ast.UAdd: op.pos,
}


def _eval_ast_node(node: ast.AST) -> float:
    """Recursively evaluates safe mathematical AST nodes."""
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return float(node.value)
    if isinstance(node, ast.UnaryOp):
        op_type = type(node.op)
        if op_type in _SAFE_OPERATORS:
            return _SAFE_OPERATORS[op_type](_eval_ast_node(node.operand))
    if isinstance(node, ast.BinOp):
        op_type = type(node.op)
        if op_type in _SAFE_OPERATORS:
            left = _eval_ast_node(node.left)
            right = _eval_ast_node(node.right)
            if op_type in (ast.Div, ast.FloorDiv, ast.Mod) and right == 0:
                raise ZeroDivisionError("Division by zero in calculation expression")
            return _SAFE_OPERATORS[op_type](left, right)
    raise ValueError(f"Unsupported or unsafe expression component: {type(node).__name__}")


def safe_calculate(expression: str) -> float:
    """Safely evaluates an arithmetic expression using AST without eval()."""
    try:
        parsed = ast.parse(expression.strip(), mode="eval")
        return _eval_ast_node(parsed.body)
    except Exception as e:
        raise ToolExecutionError(f"Math evaluation failed for '{expression}': {str(e)}")


async def tool_calculator(params: Dict[str, Any], context: Any) -> Dict[str, Any]:
    expr = params.get("expression")
    if not expr and isinstance(params.get("output"), dict):
        expr = params["output"].get("expression")
    if not expr and isinstance(params.get("data"), dict):
        expr = params["data"].get("expression")
    if not expr:
        expr = params.get("query") or params.get("text", "")

    if isinstance(expr, dict):
        expr = expr.get("expression") or expr.get("text", "")

    if not expr:
        raise ToolExecutionError("Calculator requires an 'expression' parameter.")
    result = safe_calculate(str(expr))
    return {"expression": str(expr), "result": result, "formatted": str(result)}


def _pick_text_argument(params: Dict[str, Any]) -> Any:
    """Selects the text-bearing argument for the formatter.

    Priority: text → input → formatted → value → result → output.
    Boolean values are skipped at every position: a Condition node forwards
    its boolean result alongside the actual branch payload under 'value',
    and the payload (not the flag) is what a downstream formatter must
    transform for a branch join to deliver the correct content (M4-13)."""
    for key in ("text", "input", "formatted", "value", "result"):
        v = params.get(key)
        if v is not None and not isinstance(v, bool):
            return v
    out = params.get("output")
    if isinstance(out, (str, int, float)) and not isinstance(out, bool):
        return out
    if isinstance(out, dict):
        return out.get("result", out.get("formatted", out.get("text")))
    return None


async def tool_text_formatter(params: Dict[str, Any], context: Any) -> Dict[str, Any]:
    # M4-10: a formatter invocation with no text-bearing argument at all is an
    # invalid-argument error, not a silent empty-string success.
    text_val = _pick_text_argument(params)
    if text_val is None:
        raise ToolExecutionError(
            "Text formatter requires a text-bearing argument "
            "('text', 'input', 'formatted', 'value' or 'result')."
        )
    text = str(text_val)
    operation = str(params.get("operation", "upper")).lower()

    if operation == "upper":
        transformed = text.upper()
    elif operation == "lower":
        transformed = text.lower()
    elif operation == "title":
        transformed = text.title()
    elif operation == "strip":
        transformed = text.strip()
    elif operation == "word_count":
        return {"text": text, "count": len(text.split()), "operation": operation}
    elif operation == "length":
        return {"text": text, "length": len(text), "operation": operation}
    else:
        transformed = text

    return {
        "original": text,
        "result": transformed,
        "operation": operation,
        "length": len(transformed),
    }


async def tool_web_search(params: Dict[str, Any], context: Any) -> Dict[str, Any]:
    """Performs a live web search via DuckDuckGo Instant Answer API (no fabricated results)."""
    query = str(params.get("query", params.get("text", ""))).strip()
    if not query:
        raise ToolExecutionError("Web search requires a non-empty 'query' parameter.")

    endpoint = validate_outbound_url("https://api.duckduckgo.com/")
    async with httpx.AsyncClient(timeout=15.0) as client:
        try:
            resp = await client.get(
                endpoint,
                params={"q": query, "format": "json", "no_html": "1", "skip_disambig": "1"},
            )
            if resp.status_code != 200:
                raise ToolExecutionError(
                    f"Web search provider returned HTTP {resp.status_code}."
                )
            data = resp.json()
        except ToolExecutionError:
            raise
        except Exception as exc:
            raise ToolExecutionError(f"Live web search failed for '{query}': {exc}")

    results: List[Dict[str, str]] = []
    if data.get("AbstractText"):
        results.append(
            {
                "title": data.get("Heading") or query,
                "snippet": data["AbstractText"],
                "url": data.get("AbstractURL") or "",
            }
        )
    for topic in data.get("RelatedTopics", [])[:5]:
        if isinstance(topic, dict) and topic.get("Text"):
            results.append(
                {
                    "title": topic.get("Text", "")[:80],
                    "snippet": topic.get("Text", ""),
                    "url": topic.get("FirstURL", ""),
                }
            )

    return {
        "query": query,
        "results": results,
        "total_results": len(results),
        "status": "success",
    }


async def tool_json_parser(params: Dict[str, Any], context: Any) -> Dict[str, Any]:
    data = params.get("data") or params.get("text") or params.get("json_string")
    mode = params.get("mode", "parse")

    if mode == "stringify":
        try:
            return {"result": json.dumps(data, indent=2), "status": "success"}
        except Exception as e:
            raise ToolExecutionError(f"JSON stringify failed: {str(e)}")
    else:
        if isinstance(data, dict):
            return {"result": data, "status": "success"}
        try:
            parsed = json.loads(str(data))
            return {"result": parsed, "status": "success"}
        except Exception as e:
            raise ToolExecutionError(f"JSON parse failed: {str(e)}")


async def tool_http_request(params: Dict[str, Any], context: Any) -> Dict[str, Any]:
    raw_url = str(params.get("url", params.get("endpoint", ""))).strip()
    if not raw_url:
        raise ToolExecutionError("HTTP tool requires a valid 'url' or 'endpoint' parameter.")

    url = validate_outbound_url(raw_url)
    method = str(params.get("method", "GET")).upper()
    headers = params.get("headers", {})
    body = params.get("body", params.get("data"))
    timeout_sec = float(params.get("timeoutSeconds", 15.0))

    # Block mutating external HTTP side effects in isolated candidate mode
    is_candidate = bool(getattr(context, "variables", {}).get("_candidate_mode"))
    if is_candidate and method in ("POST", "PUT", "DELETE", "PATCH"):
        raise ToolExecutionError(
            f"Mutating HTTP method '{method}' is blocked during isolated candidate execution."
        )

    # M4-16: redirects are followed MANUALLY so that every hop is validated
    # against the egress policy BEFORE the request is issued.  httpx follows
    # redirects transparently by default, which would allow a public URL to
    # redirect into a private/loopback/metadata target and bypass the SSRF
    # guard — the previous post-response check could never fire.
    max_redirects = 3
    current_url = url
    async with httpx.AsyncClient(timeout=timeout_sec, follow_redirects=False) as client:
        try:
            for _hop in range(max_redirects + 1):
                if method == "GET":
                    resp = await client.get(current_url, headers=headers)
                elif method == "POST":
                    resp = await client.post(current_url, headers=headers, json=body)
                else:
                    raise ToolExecutionError(f"Unsupported HTTP method '{method}'.")

                if resp.is_redirect or resp.status_code in (301, 302, 303, 307, 308):
                    location = resp.headers.get("location")
                    if not location:
                        raise ToolExecutionError(
                            "Redirect response carried no Location header; refusing to continue."
                        )
                    # Resolve relative redirects and validate the target
                    # against the egress policy BEFORE following it.
                    joined = str(httpx.URL(current_url).join(location))
                    current_url = validate_outbound_url(joined)
                    continue

                return {
                    "status_code": resp.status_code,
                    "url": current_url,
                    "headers": dict(resp.headers),
                    "text": resp.text[:2000],
                }
            raise ToolExecutionError(
                f"Too many redirects while requesting '{url}' (limit {max_redirects})."
            )
        except ToolExecutionError:
            raise
        except Exception as e:
            raise ToolExecutionError(redact_text(f"HTTP request to {url} failed: {str(e)}"))


class PredefinedToolRegistry:
    """Registry maintaining approved, deterministic tool handlers."""

    def __init__(self):
        self._tools: Dict[str, Dict[str, Any]] = {}
        self.register(
            "calculator",
            "Safe arithmetic expression evaluator without code execution.",
            tool_calculator,
        )
        self.register(
            "text_formatter",
            "String transformations: upper, lower, title, strip, and metrics.",
            tool_text_formatter,
        )
        self.register(
            "web_search",
            "Live web search via DuckDuckGo Instant Answer API.",
            tool_web_search,
        )
        self.register(
            "json_parser",
            "Safe JSON parsing and serializing.",
            tool_json_parser,
        )
        self.register(
            "http_request",
            "Safe external HTTP request dispatcher with SSRF protection.",
            tool_http_request,
        )

    def register(
        self,
        name: str,
        description: str,
        handler: Callable[[Dict[str, Any], Any], Awaitable[Dict[str, Any]]],
    ) -> None:
        self._tools[name.lower()] = {
            "name": name,
            "description": description,
            "handler": handler,
        }

    def has_tool(self, name: str) -> bool:
        return name.lower() in self._tools

    def get_tool(self, name: str) -> Dict[str, Any]:
        tool = self._tools.get(name.lower())
        if not tool:
            available = ", ".join(self._tools.keys())
            raise ToolExecutionError(
                f"Tool '{name}' is not registered or approved. Available tools: {available}"
            )
        return tool

    def list_tools(self) -> List[Dict[str, str]]:
        return [
            {"name": t["name"], "description": t["description"]}
            for t in self._tools.values()
        ]


# Global singleton registry instance
tool_registry = PredefinedToolRegistry()

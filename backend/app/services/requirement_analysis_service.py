"""Requirement Analysis Service - LangGraph AI Planning Workflow for Member 2.

Implements:
- 7-node LangGraph StateGraph (input -> analysis -> decomposition -> component selection -> validation -> planning -> output)
- BRIEF-2-01: Strict typed workflow plan validation, registered M4 tools, port & branch checks, human approval domination
- BRIEF-2-02: Modern Gemini boundary provenance integration (`live_gemini`, `mocked_provider`, `deterministic_fallback`)
- BRIEF-2-03: Immutable original request preservation, exact field/threshold extraction, contradiction & unsupported capability detection
- BRIEF-2-04: Unified M2/M3 ExecutionPlanResponse envelope with `steps`, `connections`, typed `config`, `plan_id`, `baseline_id`
- BRIEF-2-05: Deterministic requirement records, typed traceable acceptance criteria, canonical digests, and baseline identity
"""

from typing import List, Dict, Any, Optional, TypedDict, Tuple, Set
import json
import logging
import re
from langgraph.graph import StateGraph, START, END

from app.schemas.requirement_analysis import (
    SupportedComponent,
    SUPPORTED_COMPONENTS_LIST,
    TaskDecompositionItem,
    RequirementsBreakdown,
    AcceptanceCriterion,
    EdgeCaseScenario,
    TestScenario,
    ClarificationQuestion,
    ExecutionPlanResponse,
    WorkflowConnectionSpec,
    ValidationIssueSpec,
)
from app.core.gemini_client import (
    call_gemini_json_with_provenance,
    GeminiProviderResult,
)
from app.core.config import settings
from app.services.tool_catalog import (
    CANONICAL_PORTS,
    SUPPORTED_CONDITION_OPERATORS,
    get_registered_tools,
    is_protected_external_tool,
)
from app.services.baseline_payload import compute_baseline_digests, compute_sha256

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# LangGraph State Definition
# ---------------------------------------------------------------------------
class RequirementAnalysisState(TypedDict, total=False):
    """Shared state dictionary passed across LangGraph nodes."""

    # Input state (original_text remains strictly immutable across clarifications)
    description: str
    original_text: str
    source_text_digest: str
    clarification_answers: Dict[str, str]
    clarification_fingerprint: str
    context: Dict[str, Any]
    offline: bool

    # Analysis state
    project_objective: str
    requirements: Dict[str, Any]
    ai_provider: str
    model_used: Optional[str]
    source_mode: str
    provider_outcome: str
    transport_timeout: Optional[int]

    # Contradictions & unsupported capabilities
    contradictions: List[str]
    unsupported_capabilities: List[str]

    # Task decomposition state
    tasks: List[Dict[str, Any]]
    connections: List[Dict[str, Any]]

    # Component selection state
    selected_components: List[str]

    # Validation state
    is_valid: bool
    status: str  # "ready" | "needs_clarification" | "invalid" | "error"
    clarification_questions: List[Dict[str, Any]]
    validation_notes: List[str]
    validation_errors: List[str]
    corrective_actions: List[str]
    issues: List[Dict[str, Any]]
    required_approvals: List[str]

    # Extended synthesis state
    acceptance_criteria: List[Dict[str, Any]]
    edge_cases: List[Dict[str, Any]]
    test_scenarios: List[Dict[str, Any]]
    assumptions: List[str]

    # Planning & Baseline state
    architecture_summary: str
    confidence_score: float
    baseline_id: str
    baseline_digest: str
    plan_id: str

    # Output state
    final_plan: Dict[str, Any]
    errors: List[str]


# ---------------------------------------------------------------------------
# Keyword & Exact Constraint Extraction Utilities (BRIEF-2-03)
# ---------------------------------------------------------------------------
def _has_keyword(text: str, keywords: List[str]) -> bool:
    """Checks if any keyword matches cleanly using word boundaries for short tokens."""
    t_lower = text.lower()
    for kw in keywords:
        kw_l = kw.lower()
        if len(kw_l) <= 3:
            if re.search(r"\b" + re.escape(kw_l) + r"\b", t_lower):
                return True
        else:
            if kw_l in t_lower:
                return True
    return False


def _extract_ordered_fields(text: str) -> List[str]:
    """
    Extracts exact ordered field identifiers requested by the user.
    Handles patterns such as:
    - "as JSON with title, summary and action_items"
    - "containing exact keys: invoice_number, date, total, currency"
    - "extract contract_number, effective_date, and total_value"
    - "fields: a, b, and c"
    """
    ordered: List[str] = []
    seen: Set[str] = set()

    def _add_token(tok: str):
        clean = tok.strip().strip("`'\".,:;!?()[]{}")
        if not clean or len(clean) < 2:
            return
        low = clean.lower()
        stop_words = {
            "json", "markdown", "text", "csv", "pdf", "and", "or", "with", "the", "fields",
            "keys", "properties", "attributes", "output", "format", "report", "summary_report",
            "strictly", "only", "exact", "exactly", "ordered", "rows", "records", "values", "from", "into",
            "pasted", "uploaded", "document", "documents", "file", "files", "data", "using",
            "agent", "workflow", "return", "generate", "extract", "summarize", "create",
            "raw_text", "json_object", "file_download", "web_search", "http_request",
            "text_formatter", "json_parser", "human_approval", "one", "two", "three", "four", "five",
        }
        if low in stop_words:
            return
        if clean not in seen:
            seen.add(clean)
            ordered.append(clean)

    # 1. Clause-based extraction after "fields:", "with ... fields:", "keys", "containing", "extract"
    clause_patterns = [
        r"\b(?:keys?|fields?|attributes?|columns?|properties)\s*(?:of|:|=)\s*([A-Za-z0-9_,\s&-]+?)(?:\.|$|\band\s+(?:then|route|send|save|notify|filter|exclude|require|output|format|export|return|no|without)\b)",
        r"(?:with|containing|including)\s+(?:(?:the|only|all)\s+)?(?:(?:exact|ordered|exactly)\s+)?(?:(?:one|two|three|four|five|six|seven|eight|nine|ten|\d+)\s+)?(?:keys?|fields?|attributes?|columns?|properties)?\s*(?:of|:|=)?\s*([A-Za-z0-9_,\s&-]+?)(?:\.|$|\band\s+(?:then|route|send|save|notify|filter|exclude|require|output|format|export|return|no|without)\b)",
        r"(?:extract|capture|preserve|parse|return)\s+(?:precisely\s+|exact\s+)?([a-z0-9_]+(?:\s*,\s*(?:and\s+)?[a-z0-9_]+)+)",
    ]
    for pat in clause_patterns:
        for m in re.finditer(pat, text, flags=re.IGNORECASE):
            fragment = re.sub(
                r"^(?:only|the|exact|exactly|ordered|one|two|three|four|five|\d+|keys?|fields?|attributes?|columns?|properties)\b[\s:]*",
                "",
                m.group(1).strip(),
                flags=re.IGNORECASE,
            )
            fragment = re.sub(
                r"^(?:exact|ordered|keys?|fields?|attributes?|columns?|properties)\b[\s:]*",
                "",
                fragment,
                flags=re.IGNORECASE,
            )
            # Split cleanly on ", and ", ",", or " and "
            parts = re.split(r"\s*,\s*(?:and\s+)?|\s+\band\b\s+", fragment)
            for p in parts:
                p_clean = re.sub(r"^(?:and|or)\s+", "", p.strip().strip("`'\".,:;!?"), flags=re.IGNORECASE)
                p_clean = re.sub(r"\s+(?:as\s+json|in\s+json)$", "", p_clean, flags=re.IGNORECASE).strip()
                if not p_clean:
                    continue
                if "_" in p_clean or re.match(r"^[a-z][a-zA-Z0-9]*$", p_clean):
                    _add_token(p_clean)
                elif len(p_clean.split()) <= 2 and any(w in p_clean.lower() for w in [
                    "title", "summary", "action", "date", "total", "currency", "number", "id",
                    "name", "email", "score", "status", "vendor", "amount", "clause", "term", "age"
                ]):
                    _add_token(p_clean.lower().replace(" ", "_"))

    # 2. Explicit snake_case identifiers in original order anywhere in text
    for m in re.finditer(r"\b([a-z][a-z0-9]*(?:_[a-z0-9]+)+)\b", text):
        _add_token(m.group(1))

    return ordered


def _extract_contract_or_numeric_refs(text: str) -> List[str]:
    """Preserves explicit contract numbers, clause IDs, or numeric quantities mentioned in source text."""
    refs: List[str] = []
    for m in re.finditer(
        r"\b(?:contract|clause|policy|section|po|invoice|order|form)\b\s*(?:#|no\.?|number|id)?\s*[:#-]?\s*(?=[A-Za-z0-9-]*\d)([A-Z0-9-]{1,})\b",
        text,
        flags=re.IGNORECASE,
    ):
        val = m.group(0).strip()
        if val not in refs:
            refs.append(val)
    return refs


def _extract_numeric_thresholds(text: str) -> List[Dict[str, Any]]:
    """
    Extracts explicit numeric comparison thresholds and restrictions cleanly across symbolic and prose forms.
    Handles:
    - age >= 18 / under 18 / at least 18 / 18 or older / older than 18 / below 21
    - CSV value > 120 / rows > 120 / amount > 120 / above 120 / exceeds 120 / over 120 / greater than 120
    - variance <= 50 / score >= 7 / limit < 1000
    """
    t_lower = text.lower()
    thresholds: List[Dict[str, Any]] = []
    seen_sigs: Set[Tuple[str, str, float]] = set()

    def _add(field: str, operator: str, num_val: float, raw_phrase: str, is_restriction: bool = False):
        sig = (field, operator, num_val)
        if sig not in seen_sigs:
            seen_sigs.add(sig)
            thresholds.append({
                "field": field,
                "operator": operator,
                "value": int(num_val) if float(num_val).is_integer() else float(num_val),
                "phrase": raw_phrase,
                "is_restriction": is_restriction,
            })

    # 1. Explicit symbolic comparisons: <field> (>=|<=|>|<|==|!=) <number>
    sym_map = {
        ">=": "greater_than_or_equal",
        "<=": "less_than_or_equal",
        ">": "greater_than",
        "<": "less_than",
        "==": "equals",
        "!=": "not_equals",
    }
    for m in re.finditer(r"\b([a-zA-Z_][a-zA-Z0-9_]*)\s*(>=|<=|==|!=|>|<)\s*(-?\d+(?:\.\d+)?)\b", text):
        field = m.group(1).lower()
        op = sym_map[m.group(2)]
        val = float(m.group(3))
        _add(field, op, val, m.group(0), is_restriction=(field == "age"))

    # 2. Age restrictions in natural language
    # Negative exclusion phrasing: "reject applicants under 18", "reject applicants under age 18", "exclude users below 21"
    for m in re.finditer(
        r"\b(?:reject|exclude|block|deny|disallow|filter out|must not be)\b[^.]{0,35}?\b(?:under|below|younger than|less than)\s+(?:age\s+)?(\d+(?:\.\d+)?)\b",
        t_lower,
    ):
        val = float(m.group(1))
        _add("age", "greater_than_or_equal", val, m.group(0), is_restriction=True)

    # Direct age restriction phrasing: "minimum age 18", "age at least 18", "18 or older", "age 18+", "older than 18"
    for m in re.finditer(
        r"\b(?:minimum\s+age(?:\s+of)?|age\s+(?:of\s+)?(?:at\s+least|>=|minimum)|must\s+be\s+at\s+least)\s*(\d+(?:\.\d+)?)\b",
        t_lower,
    ):
        val = float(m.group(1))
        _add("age", "greater_than_or_equal", val, m.group(0), is_restriction=True)

    for m in re.finditer(r"\b(\d+(?:\.\d+)?)\s*(?:\+|or\s+older|years?\s+or\s+older)\b", t_lower):
        if "age" in t_lower or "applicant" in t_lower or "user" in t_lower or "minor" in t_lower:
            val = float(m.group(1))
            _add("age", "greater_than_or_equal", val, m.group(0), is_restriction=True)

    for m in re.finditer(r"\b(?:age\s+)?(?:under|below|younger\s+than)\s+(?:age\s+)?(\d+(?:\.\d+)?)\b", t_lower):
        if not any(s[0] == "age" for s in seen_sigs):
            val = float(m.group(1))
            # Usually "under 18" restriction implies requiring age >= 18 to pass unless explicitly requesting minors
            if "only" in t_lower and "under" in t_lower:
                _add("age", "less_than", val, m.group(0), is_restriction=True)
            else:
                _add("age", "greater_than_or_equal", val, m.group(0), is_restriction=True)

    # 3. Natural language comparison phrases for fields/values/rows:
    # e.g., "value greater than 120", "rows above 120", "amount exceeds 120", "score at least 7"
    nl_patterns = [
        (r"\b([a-z_]+)\s+(?:greater\s+than|more\s+than|above|over|exceeds?|exceeding)\s+(-?\d+(?:\.\d+)?)\b", "greater_than"),
        (r"\b([a-z_]+)\s+(?:at\s+least|or\s+more|no\s+less\s+than)\s+(-?\d+(?:\.\d+)?)\b", "greater_than_or_equal"),
        (r"\b([a-z_]+)\s+(?:less\s+than|below|under|fewer\s+than)\s+(-?\d+(?:\.\d+)?)\b", "less_than"),
        (r"\b([a-z_]+)\s+(?:at\s+most|no\s+more\s+than|up\s+to|within)\s+(-?\d+(?:\.\d+)?)\b", "less_than_or_equal"),
    ]
    for pat, op in nl_patterns:
        for m in re.finditer(pat, t_lower):
            raw_field = m.group(1)
            val = float(m.group(2))
            if raw_field in ("age", "years"):
                _add("age", op, val, m.group(0), is_restriction=True)
            elif raw_field in ("is", "are", "be", "rows", "records", "items", "entries", "numbers"):
                inferred_field = "value" if "value" in t_lower else ("amount" if "amount" in t_lower else "value")
                _add(inferred_field, op, val, m.group(0), is_restriction=False)
            elif raw_field not in ("the", "a", "an", "to", "with", "than", "step", "node"):
                _add(raw_field, op, val, m.group(0), is_restriction=False)

    # Fallback catch for phrases like "greater than 120" / "above 120" / "exceeds 120" where noun isn't directly adjacent
    if not thresholds:
        for pat, op in [
            (r"\b(?:greater\s+than|more\s+than|above|exceeds?|over)\s+(-?\d+(?:\.\d+)?)\b", "greater_than"),
            (r"\b(?:at\s+least|minimum\s+of)\s+(-?\d+(?:\.\d+)?)\b", "greater_than_or_equal"),
            (r"\b(?:less\s+than|below|under)\s+(-?\d+(?:\.\d+)?)\b", "less_than"),
            (r"\b(?:at\s+most|not\s+exceed)\s+(-?\d+(?:\.\d+)?)\b", "less_than_or_equal"),
        ]:
            m = re.search(pat, t_lower)
            if m:
                val = float(m.group(1))
                inferred = "age" if "age" in t_lower else ("amount" if "amount" in t_lower else ("score" if "score" in t_lower else "value"))
                _add(inferred, op, val, m.group(0), is_restriction=(inferred == "age"))
                break

    return thresholds


_NEGATION_SPAN_RE = re.compile(
    r"\b(?:no|without|exclude|excluding|omit|omitting|forbid|forbidding|never(?:\s+use)?|do\s+not\s+use|don't\s+use|avoid|skip)\s+[^.;!?\n]+?(?=(?:,?\s+\b(?:and\s+(?:also\s+)?(?:use|require|call|read|include|summarize|run|must|enable|add|send|return)|but|however)\b|[.;!?\n]|$))",
    re.IGNORECASE,
)

_SINGLE_NEGATION_RE = re.compile(
    r"\b(?:no|without|exclude|excluding|omit|omitting|forbid|forbidding|never(?:\s+use)?|do\s+not\s+use|don't\s+use|avoid|skip)\s+(?:any\s+|an\s+|a\s+|the\s+)?(?:external\s+|human\s+)?(?:document\s+reader|documents?|pdfs?|csvs?|files?|llm|ai(?:\s+(?:model|reasoning|calls?|summarization))?|gemini|language\s+models?|human\s+approval|human\s+review|human\s+intervention|approvals?|sign-?offs?|external\s+effects?|external\s+side\s+effects?|external\s+tools?|external\s+apis?|side\s+effects?|tools?|web\s+search|http\s+requests?|network(?:\s+calls?)?|branching|conditions?)\b",
    re.IGNORECASE,
)


def _strip_negated_clauses(text: str) -> str:
    """Removes negated capability/format/component clauses so positive detectors do not misfire."""
    if not text:
        return ""
    stripped = _SINGLE_NEGATION_RE.sub(" ", text)
    # Also strip explicit "with no ..., no ..., and no ..." trailers up to sentence boundary
    stripped = re.sub(
        r"\bwith\s+(?:no|without)\b[^.;!?\n]+",
        " ",
        stripped,
        flags=re.IGNORECASE,
    )
    return " ".join(stripped.split())


def _detect_excluded_capabilities(text: str) -> Set[str]:
    """Identifies components/capabilities explicitly forbidden by negative constraints."""
    excluded: Set[str] = set()
    t_lower = text.lower()
    neg_matches = list(_SINGLE_NEGATION_RE.finditer(t_lower)) + list(_NEGATION_SPAN_RE.finditer(t_lower))
    for m in neg_matches:
        frag = m.group(0)
        if re.search(r"\b(?:llm|ai|gemini|language\s+models?)\b", frag):
            excluded.add("llm")
        if re.search(r"\b(?:document\s+reader|documents?|pdfs?|csvs?|files?)\b", frag):
            excluded.add("document_reader")
        if re.search(r"\b(?:human\s+approval|human\s+review|human\s+intervention|approvals?|sign-?offs?|human)\b", frag):
            excluded.add("human_approval")
        if re.search(r"\b(?:external\s+effects?|external\s+side\s+effects?|side\s+effects?|external\s+tools?|external\s+apis?|tools?|web\s+search|http\s+requests?|network)\b", frag):
            excluded.add("tools")
        if re.search(r"\b(?:branching|conditions?)\b", frag):
            excluded.add("condition")
        if re.search(r"\b(?:summariz\w*|summary)\b", frag):
            excluded.add("summarization")
    if re.search(r"\b(?:offline\s+only|fully\s+automatic|no\s+external\s+effects?)\b", t_lower):
        if "offline" in t_lower or "no external" in t_lower or "without external" in t_lower:
            excluded.add("tools")
        if "fully automatic" in t_lower:
            excluded.add("human_approval")
    return excluded


def _detect_output_format(original_text: str, clarification_answers: Dict[str, str]) -> Tuple[Optional[str], List[str]]:
    """
    Detects requested output format and detects conflicting format instructions.
    Returns (format_str_or_None, conflict_descriptions).
    """
    orig_l = original_text.lower()
    ans_l = " ".join(str(v).lower() for v in clarification_answers.values() if v)

    # Check negated format phrases before positive matching
    orig_no_markdown = bool(re.search(r"\b(?:no|not|without|never)\s+markdown\b", orig_l))
    orig_no_json = bool(re.search(r"\b(?:no|not|without|never)\s+json\b", orig_l))
    orig_stripped = re.sub(r"\b(?:no|not|without|never)\s+(?:markdown|json|raw_text|raw\s+text|plain\s+text|csv)\b", " ", orig_l)

    orig_wants_json = bool(re.search(r"\bjson\b|\bjson_object\b", orig_stripped))
    orig_wants_markdown = bool(re.search(r"\bmarkdown\b", orig_stripped))
    orig_wants_raw = bool(re.search(r"\bplain\s+text\b|\bplaintext\b|\braw\s+text\b|\braw_text\b", orig_stripped))
    orig_wants_file = bool(re.search(r"\bfile\s+download\b|\bexport\s+csv\b|\bdownloadable\s+csv\b|\bfile_download\b", orig_stripped))
    orig_wants_alt_fmt = bool(re.search(r"\bxml\b|\byaml\b|\bhtml\b", orig_stripped))

    conflicts: List[str] = []

    # Format contradictions inside original text
    fmt_count = sum([orig_wants_json, orig_wants_markdown, orig_wants_raw, orig_wants_file, orig_wants_alt_fmt])
    if fmt_count >= 2:
        chosen = []
        if orig_wants_json:
            chosen.append("'JSON'")
        if orig_wants_markdown:
            chosen.append("'Markdown'")
        if orig_wants_raw:
            chosen.append("'plain/raw text'")
        if orig_wants_file:
            chosen.append("'CSV/file_download'")
        if orig_wants_alt_fmt:
            chosen.append("'XML/YAML/HTML'")
        conflicts.append(
            f"Contradictory output format requirements in prompt: specifies conflicting formats {', '.join(chosen)}."
        )
    if orig_no_markdown and orig_wants_markdown:
        conflicts.append(
            "Contradictory output format requirements: requests 'no markdown' while also specifying markdown output."
        )
    if orig_no_json and orig_wants_json:
        conflicts.append(
            "Contradictory output format requirements: requests 'no JSON' while also specifying JSON output."
        )

    # Check clarification answer conflicting with original prompt
    if ans_l:
        ans_wants_json = bool(re.search(r"\bjson\b", ans_l))
        ans_wants_markdown = bool(re.search(r"\bmarkdown\b", ans_l))
        ans_wants_raw = bool(re.search(r"\bplain\s+text\b|\braw\s+text\b|\braw_text\b", ans_l))
        if orig_wants_json and (ans_wants_markdown or ans_wants_raw) and not ans_wants_json:
            conflicts.append(
                "Clarification answer contradicts the original prompt's strict JSON output requirement."
            )
        if orig_wants_markdown and ans_wants_json and not ans_wants_markdown:
            conflicts.append(
                "Clarification answer contradicts the original prompt's Markdown output requirement."
            )

    if conflicts:
        return None, conflicts

    if orig_wants_json or bool(re.search(r"\bjson\b", ans_l)):
        return "json", []
    if orig_wants_file or bool(re.search(r"\bcsv\s+export\b|\bfile_download\b", ans_l)):
        return "file_download", []
    if orig_wants_raw or bool(re.search(r"\bplain\s+text\b|\bplaintext\b|\braw\s+text\b|\braw_text\b", ans_l)):
        return "raw_text", []
    if orig_wants_markdown or bool(re.search(r"\bmarkdown\b", ans_l)):
        return "markdown", []

    if _is_plain_text_identity_request(orig_stripped) or re.search(r"\b(?:echo|verbatim|passthrough|pass-through|pass\s+through)\b", orig_stripped):
        return "raw_text", []

    return "markdown", []


_PLAIN_TEXT_IDENTITY_REQUEST = re.compile(
    r"(?:(?:create|build|make|design) (?:a |an )?workflow (?:that |to ))?"
    r"(?:accepts?|receives?|takes?) (?:a |the )?(?:text input|input text|text)"
    r" and (?:returns?|outputs?|emits?) (?:the )?(?:same |input )?text"
    r" (?:unchanged|unmodified|verbatim)[.!?]?",
    re.IGNORECASE,
)


def _is_plain_text_identity_request(text: str) -> bool:
    """Recognize a direct identity request without ignoring additional instructions."""
    return _PLAIN_TEXT_IDENTITY_REQUEST.fullmatch(" ".join(text.split())) is not None


def _detect_tool_capabilities(
    combined_text: str,
    registered_tools: List[str],
) -> Tuple[List[str], List[str]]:
    """
    Identifies requested tools and distinguishes registered M4 capabilities from unsupported capabilities.
    Never converts unsupported tools into LLM silently. Ignores negated tool exclusions cleanly.
    """
    t_lower = _strip_negated_clauses(combined_text).lower()
    reg_set = {t.lower() for t in registered_tools}
    matched_tools: List[str] = []
    unsupported: List[str] = []

    def _check_or_mark(cap_name: str):
        if cap_name.lower() in reg_set:
            if cap_name not in matched_tools:
                matched_tools.append(cap_name)
        else:
            if cap_name not in unsupported:
                unsupported.append(cap_name)

    # Explicit tool requests
    if _has_keyword(t_lower, ["calculator", "calculate", "arithmetic", "math expression"]):
        if _has_keyword(t_lower, ["scientific calculator", "graphing calculator", "symbolic math", "calculus"]):
            unsupported.append("scientific_calculator")
        else:
            _check_or_mark("calculator")

    if _has_keyword(t_lower, ["web search", "web_search", "duckduckgo", "search online", "internet search"]):
        _check_or_mark("web_search")

    if _has_keyword(t_lower, ["text_formatter", "format text", "uppercase", "lowercase", "word count"]):
        _check_or_mark("text_formatter")

    if _has_keyword(t_lower, ["json_parser", "parse json"]):
        _check_or_mark("json_parser")

    if _has_keyword(t_lower, ["http_request", "http request", "webhook", "rest api", "api endpoint", "erp api", "external api"]):
        _check_or_mark("http_request")

    # Explicitly unsupported tools/actions that must NEVER be converted to LLM
    unsupported_cues = [
        ("sql_executor", ["sql_executor", "execute sql", "run sql query", "postgresql query", "mysql query"]),
        ("shell_exec", ["shell_exec", "bash command", "run shell", "terminal command", "powershell"]),
        ("python_interpreter", ["python_interpreter", "arbitrary python", "exec python"]),
        ("stripe_charge", ["stripe_charge", "charge credit card", "stripe api"]),
        ("send_sms", ["send_sms", "twilio sms"]),
    ]
    for cap_id, cues in unsupported_cues:
        if _has_keyword(t_lower, cues) and cap_id.lower() not in reg_set:
            if cap_id not in unsupported:
                unsupported.append(cap_id)

    # Generic API/email/slack notification -> map to http_request if not explicitly a blocked tool
    if not matched_tools and not unsupported:
        if _has_keyword(t_lower, ["send email", "email notification", "slack", "sync record", "dispatch"]):
            if "http_request" in reg_set:
                matched_tools.append("http_request")

    return matched_tools, unsupported


def _detect_contradictions_and_unsupported(
    original_text: str,
    clarification_answers: Dict[str, str],
    registered_tools: List[str],
    thresholds: List[Dict[str, Any]],
) -> Tuple[List[str], List[str]]:
    """Detects logical, capability, approval, field, and numeric contradictions plus unsupported capabilities."""
    combined = f"{original_text} " + " ".join(str(v) for v in clarification_answers.values() if v)
    c_lower = combined.lower()
    positive_l = _strip_negated_clauses(combined).lower()
    excluded_caps = _detect_excluded_capabilities(combined)

    contradictions: List[str] = []

    # 1. Output format contradictions
    _, fmt_conflicts = _detect_output_format(original_text, clarification_answers)
    contradictions.extend(fmt_conflicts)

    # 2. Approval contradictions (require vs forbid/fully automatic)
    wants_approval = bool(re.search(r"\b(?:require|requires|requiring|mandatory|must\s+have|with|enforce|needs?|add)\s+(?:human\s+)?(?:approval|sign-?off|review)\b", positive_l))
    rejects_approval = (
        "human_approval" in excluded_caps
        or bool(re.search(r"\b(?:no|without|skip|bypass|never)\s+(?:human\s+)?(?:approval|sign-?off|review|intervention)\b|\bfully\s+automatic\b", c_lower))
    )
    if wants_approval and rejects_approval:
        contradictions.append(
            "Contradictory approval constraint: workflow both requires human approval and forbids human intervention."
        )

    # 3. LLM exclusion vs positive AI/LLM reasoning or echo vs summarize conflict
    wants_llm_action = bool(re.search(r"\b(?:use\s+llm|using\s+llm|with\s+llm|gemini|ai\s+reasoning|ai\s+model|summariz\w*|classif\w*|sentiment|predict\w*)\b", positive_l))
    if "llm" in excluded_caps and wants_llm_action:
        contradictions.append(
            "Contradictory LLM constraint: prompt both excludes LLM/AI components and requests LLM summarization/reasoning."
        )
    if "summarization" in excluded_caps and _has_keyword(positive_l, ["summariz", "summary"]):
        contradictions.append(
            "Contradictory processing constraint: prompt both forbids summarization and requests summarizing."
        )

    # 4. Document Reader exclusion vs positive document/PDF/CSV reading
    wants_doc_read = bool(re.search(r"\b(?:read|parse|analyze|upload\w*|extract\s+from|uploaded)\s+(?:a\s+|an\s+|the\s+)?(?:pdf|docx|csv|document|contract|invoice|resume|receipt|file)\b|\bdocument\s+reader\b", positive_l))
    if "document_reader" in excluded_caps and wants_doc_read:
        contradictions.append(
            "Contradictory document constraint: prompt both excludes Document Reader/files and requests reading uploaded documents."
        )

    # 5. Tool / No-external-effects exclusion vs positive tool / webhook / network calls
    pos_tools, unsupported = _detect_tool_capabilities(combined, registered_tools)
    if "tools" in excluded_caps and (pos_tools or unsupported):
        contradictions.append(
            f"Contradictory external capability constraint: prompt forbids external tools/effects while requesting {', '.join(pos_tools + unsupported)}."
        )

    # 6. Explicit include X and exclude X on field names
    included_tokens = set(re.findall(r"\b(?:include|extract|output|keep)\s+([a-z][a-z0-9_]{1,})\b", positive_l))
    excluded_tokens = set(re.findall(r"\b(?:exclude|omit|drop|without)\s+([a-z][a-z0-9_]{1,})\b", c_lower))
    for overlap in sorted(included_tokens & excluded_tokens):
        contradictions.append(
            f"Contradictory field constraint: '{overlap}' is both required and excluded."
        )

    # 7. Numeric threshold contradictions on the same field (e.g., age >= 25 AND age < 18)
    by_field: Dict[str, List[Dict[str, Any]]] = {}
    for th in thresholds:
        by_field.setdefault(th["field"], []).append(th)

    for fld, rules in by_field.items():
        lower_bounds = [r["value"] for r in rules if r["operator"] in ("greater_than", "greater_than_or_equal")]
        upper_bounds = [r["value"] for r in rules if r["operator"] in ("less_than", "less_than_or_equal")]
        eq_vals = {r["value"] for r in rules if r["operator"] == "equals"}
        if len(eq_vals) > 1:
            contradictions.append(
                f"Contradictory equality constraint on '{fld}': cannot equal multiple distinct values {sorted(eq_vals)}."
            )
        if lower_bounds and upper_bounds:
            if max(lower_bounds) > min(upper_bounds):
                contradictions.append(
                    f"Contradictory numeric constraint on '{fld}': lower bound ({max(lower_bounds)}) exceeds upper bound ({min(upper_bounds)})."
                )
            elif max(lower_bounds) == min(upper_bounds):
                has_strict = any(r["operator"] in ("greater_than", "less_than") and r["value"] == max(lower_bounds) for r in rules)
                if has_strict:
                    contradictions.append(
                        f"Impossible numeric constraint on '{fld}': strict inequalities around {max(lower_bounds)} cannot be simultaneously satisfied."
                    )

    return contradictions, unsupported


def _detect_missing_and_clarifications(
    prompt: str,
    clarification_answers: Dict[str, str],
    extracted_requirements: Optional[Dict[str, Any]] = None,
    contradictions: Optional[List[str]] = None,
    unsupported_capabilities: Optional[List[str]] = None,
    registered_tools: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """
    Detects missing inputs, missing outputs, contradictions, and unsupported capabilities.
    Returns structured clarification questions with reasons.
    """
    p_lower = prompt.lower().strip()
    words = p_lower.split()
    questions: List[Dict[str, Any]] = []

    contradictions = contradictions or []
    unsupported_capabilities = unsupported_capabilities or []
    registered_tools = registered_tools or get_registered_tools()

    # Handle contradictions explicitly (unless resolved in clarification_answers with a valid resolution key)
    has_contradiction_answer = any(
        "contradict" in k.lower() or "conflict" in k.lower() or "q_c" in k.lower()
        for k, v in clarification_answers.items() if str(v).strip()
    )
    if contradictions and not has_contradiction_answer:
        for idx, c_msg in enumerate(contradictions, start=1):
            questions.append({
                "id": f"Q_C{idx}",
                "question": f"Please resolve the conflict: {c_msg} Which requirement should take precedence?",
                "reason": "Clarification is needed because conflicting requirements cannot produce a deterministic valid execution plan.",
                "category": "contradiction",
            })

    # Handle unsupported capabilities explicitly
    has_tool_resolution = any(
        "tool" in k.lower() or "cap" in k.lower() or "q_t" in k.lower()
        for k, v in clarification_answers.items() if str(v).strip()
    )
    if unsupported_capabilities and not has_tool_resolution:
        questions.append({
            "id": "Q_TOOL",
            "question": (
                f"Requested capability ({', '.join(unsupported_capabilities)}) is not in the supported M4 tool registry "
                f"({', '.join(registered_tools)}). Would you like to replace it with a registered tool or remove that step?"
            ),
            "reason": "Clarification is needed because AgentForge strictly forbids converting unsupported tools into LLM nodes.",
            "category": "unsupported_capability",
        })

    req = extracted_requirements or {}
    inputs = [i for i in req.get("inputs", []) if i.strip() and i != "User input data"]
    outputs = [o for o in req.get("outputs", []) if o.strip() and o != "Structured output report"]

    has_input_answer = any(
        ("q1" in k.lower() or "input" in k.lower() or "source" in k.lower() or "doc" in k.lower())
        and bool(str(v).strip())
        for k, v in clarification_answers.items()
    )
    has_output_answer = any(
        ("q2" in k.lower() or "output" in k.lower() or "format" in k.lower() or "deliverable" in k.lower())
        and bool(str(v).strip())
        for k, v in clarification_answers.items()
    )

    mentions_source = any(w in p_lower for w in [
        "pdf", "resume", "cv", "invoice", "document", "doc", "file", "upload",
        "text", "pasted", "csv", "email", "url", "webhook", "receipt", "contract",
        "orders", "manual", "form", "applicant", "temperature", "rows", "records", "calculate",
        "echo", "passthrough", "pass-through", "pass through", "verbatim", "message", "payload", "input"
    ])
    mentions_outcome = any(w in p_lower for w in [
        "report", "score", "summary", "summarize", "decision", "notify", "output", "export",
        "dashboard", "scorecard", "evaluation", "result", "audit", "answers", "json", "filter", "include",
        "echo", "raw_text", "raw text", "plain text", "verbatim", "passthrough", "pass-through", "pass through"
    ])

    if len(words) < 5 or (not mentions_source and not mentions_outcome):
        if not mentions_source and not has_input_answer and not inputs:
            questions.append({
                "id": "Q1",
                "question": "What is the primary input source or document type (e.g., pasted text, uploaded PDF/CSV, API payload)?",
                "reason": "Clarification is needed to select appropriate document readers and input validation components without generating an unreliable plan.",
                "category": "input_source",
            })
        if not mentions_outcome and not has_output_answer and not outputs:
            questions.append({
                "id": "Q2",
                "question": "What is the desired final output format (e.g., structured JSON with specific keys, markdown summary, or filtered CSV)?",
                "reason": "Clarification is needed to configure the terminal output sinks and formatting requirements.",
                "category": "output_format",
            })

    return questions


# ---------------------------------------------------------------------------
# Deterministic Semantic & Constraint-Preserving Requirement Analyzer
# ---------------------------------------------------------------------------
def _heuristic_requirement_analysis(
    original_text: str,
    clarification_answers: Dict[str, str],
    registered_tools: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    Extracts exact immutable requirements, ordered fields, thresholds, tools, and approvals
    without dropping details or overwriting original constraints.
    """
    registered_tools = registered_tools or get_registered_tools()
    combined = f"{original_text.strip()} " + " ".join(str(v).strip() for v in clarification_answers.values() if str(v).strip())
    positive_combined = _strip_negated_clauses(combined)
    p_lower = positive_combined.lower()
    excluded_caps = _detect_excluded_capabilities(combined)
    words = original_text.strip().split()

    ordered_fields = _extract_ordered_fields(positive_combined)
    contract_refs = _extract_contract_or_numeric_refs(positive_combined)
    thresholds = _extract_numeric_thresholds(combined)
    output_format, format_conflicts = _detect_output_format(original_text, clarification_answers)
    matched_tools, unsupported = _detect_tool_capabilities(combined, registered_tools)
    contradictions, _ = _detect_contradictions_and_unsupported(
        original_text, clarification_answers, registered_tools, thresholds
    )

    full_l = combined.lower()
    mentions_source = any(w in full_l for w in [
        "pdf", "resume", "cv", "invoice", "document", "doc", "file", "upload",
        "text", "pasted", "csv", "email", "url", "webhook", "receipt", "contract",
        "orders", "manual", "form", "applicant", "temperature", "rows", "records", "calculate",
        "echo", "passthrough", "pass-through", "pass through", "verbatim", "message", "payload", "input"
    ])
    mentions_outcome = any(w in full_l for w in [
        "report", "score", "summary", "summarize", "decision", "notify", "output", "export",
        "dashboard", "scorecard", "evaluation", "result", "audit", "answers", "json", "filter", "include",
        "echo", "raw_text", "raw text", "plain text", "verbatim", "passthrough", "pass-through", "pass through"
    ])

    if (len(words) < 5 or (not mentions_source and not mentions_outcome)) and not clarification_answers:
        return {
            "project_objective": original_text.strip(),
            "inputs": [],
            "processing": ["Awaiting clarification to determine processing requirements"],
            "outputs": [],
            "tools": matched_tools,
            "constraints": ["Requirements pending user clarification"],
            "functional": [],
            "non_functional": ["Strict adherence to canonical workflow components"],
            "requirement_records": [],
            "typed_constraints": [],
            "ordered_fields": ordered_fields,
            "contract_refs": contract_refs,
            "thresholds": thresholds,
            "output_format": output_format or "markdown",
            "contradictions": contradictions,
            "unsupported_capabilities": unsupported,
            "excluded_capabilities": sorted(excluded_caps),
            "is_echo": False,
            "has_doc": False,
            "requires_approval": False,
        }

    is_weather = _has_keyword(p_lower, ["weather", "temperature", "humidity", "wind", "forecast", "climate"])
    is_resume = _has_keyword(p_lower, ["resume", "candidate", "recruiting", "cv"]) and not _has_keyword(p_lower, ["age"])
    is_invoice = _has_keyword(p_lower, ["invoice", "receipt", "bill", "vendor", "po", "purchase order", "audit"])
    is_contract = _has_keyword(p_lower, ["contract", "agreement", "clause", "nda"]) and "document_reader" not in excluded_caps
    is_csv = _has_keyword(p_lower, ["csv", "spreadsheet", "rows"]) and "document_reader" not in excluded_caps
    is_support = _has_keyword(p_lower, ["ticket", "support", "customer service", "email triage", "inquiry"])
    is_qa = _has_keyword(p_lower, ["question", "answer", "q&a", "manual", "knowledge"])
    is_summary = _has_keyword(p_lower, ["summar", "bullet", "digest", "brief"]) and "summarization" not in excluded_caps
    has_doc = (
        _has_keyword(p_lower, ["pdf", "resume", "invoice", "doc", "document", "file", "cv", "receipt", "manual", "contract", "csv"])
        and "document_reader" not in excluded_caps
    )
    requires_approval = (
        bool(re.search(r"\b(approval|human\s+review|human\s+in\s+the\s+loop|sign-?off|manager\s+review)\b", p_lower))
        and "human_approval" not in excluded_caps
    )
    is_echo = (
        (
            _is_plain_text_identity_request(p_lower)
            or _has_keyword(p_lower, ["echo", "pass through", "pass-through", "passthrough", "verbatim", "pass straight", "directly to output"])
            or "llm" in excluded_caps
        )
        and not is_weather
        and not is_resume
        and not is_invoice
        and not is_contract
        and not is_csv
        and not is_summary
        and not has_doc
        and not matched_tools
        and not thresholds
        and not requires_approval
        and not ordered_fields
    )

    # 1. Inputs
    inputs: List[str] = []
    if is_weather:
        inputs = ["Temperature reading", "Humidity percentage", "Wind speed measurement"]
    elif is_csv:
        inputs = ["CSV data file / tabular rows"]
    elif is_contract:
        inputs = ["PDF contract document"] + ([f"References: {', '.join(contract_refs)}"] if contract_refs else [])
    elif is_resume:
        inputs = ["PDF resume", "Job description"]
    elif is_invoice:
        inputs = ["Invoice PDF / Image", "Purchase Order specifications"]
    elif is_support:
        inputs = ["Customer support message / email payload", "Ticket metadata"]
    elif is_qa:
        inputs = ["PDF knowledge documents", "User question prompt"]
    elif "pasted text" in p_lower or ("text" in p_lower and "pdf" not in p_lower):
        inputs = ["Pasted plain text payload"]
    else:
        if "pdf" in p_lower:
            inputs.append("PDF document")
        if "form" in p_lower or "applicant" in p_lower:
            inputs.append("Structured applicant form payload")
        if not inputs:
            inputs = ["User input data"]

    for q_id, ans in clarification_answers.items():
        if ans and ("input" in q_id.lower() or "q1" in q_id.lower() or "source" in q_id.lower()):
            if ans.strip() not in inputs:
                inputs = [ans.strip()] + [i for i in inputs if i != "User input data"]

    # 2. Outputs (preserving exact fields & requested format!)
    outputs: List[str] = []
    if output_format == "json" and ordered_fields:
        outputs = [f"Structured JSON object with exact fields: {', '.join(ordered_fields)}"]
    elif ordered_fields:
        outputs = [f"Structured {output_format or 'report'} preserving fields: {', '.join(ordered_fields)}"]
    elif is_weather:
        outputs = ["Weather prediction report"]
    elif is_csv and thresholds:
        th = thresholds[0]
        outputs = [f"Filtered CSV rows where {th['field']} {th['operator']} {th['value']}"]
    elif is_contract:
        ref_str = f" ({', '.join(contract_refs)})" if contract_refs else ""
        outputs = [f"Extracted contract summary and clauses{ref_str}"]
    elif is_resume:
        outputs = ["Candidate evaluation report"]
    elif is_invoice:
        outputs = ["Verified invoice record and approval status"]
    elif is_summary:
        outputs = ["Concise structured summary"]
    else:
        outputs = [f"Formatted {output_format or 'markdown'} output"]

    for q_id, ans in clarification_answers.items():
        if ans and ("output" in q_id.lower() or "q2" in q_id.lower() or "format" in q_id.lower()):
            if not format_conflicts:
                outputs = [ans.strip()]

    # 3. Processing steps (tailored strictly to extracted semantics)
    processing: List[str] = []
    if is_weather:
        processing = [
            "Ingest environmental sensor data",
            "Validate atmospheric parameter bounds",
            "Analyze weather conditions with LLM model",
            "Evaluate weather condition thresholds",
            "Synthesize weather prediction report",
        ]
    elif is_echo:
        processing = [
            f"Ingest {', '.join(inputs)}",
            f"Pass input directly to output without LLM or external side effects in '{output_format or 'raw_text'}' format",
        ]
    else:
        processing.append(f"Ingest {', '.join(inputs)}")
        if has_doc:
            processing.append("Extract structured text, tables, and fields from uploaded file")
        if is_summary:
            processing.append("Summarize content while preserving key facts and ordered structure")
        elif ordered_fields:
            processing.append(f"Extract exact requested fields: {', '.join(ordered_fields)}")
        elif "llm" not in excluded_caps:
            processing.append("Process content with AI reasoning adhering to user constraints")
        for th in thresholds:
            processing.append(f"Evaluate filter/restriction rule: {th['field']} {th['operator']} {th['value']}")
        for tl in matched_tools:
            processing.append(f"Execute registered M4 tool '{tl}'")
        if requires_approval:
            processing.append("Pause at Human Approval gate before executing protected actions or delivery")
        processing.append(f"Emit output in '{output_format or 'markdown'}' format")

    # 4. Constraints & Typed Constraints (NO generic fit_score injection unless resume/score!)
    constraints: List[str] = []
    typed_constraints: List[Dict[str, Any]] = []
    c_idx = 1

    if output_format:
        c_id = f"CON-{c_idx:02d}"
        c_idx += 1
        constraints.append(f"Output format MUST be '{output_format}'")
        typed_constraints.append({
            "constraint_id": c_id,
            "constraint_type": "output_format",
            "description": f"Output format MUST strictly equal '{output_format}'",
            "target_field": "outputFormat",
            "operator": "equals",
            "value": output_format,
            "values": [],
            "required": True,
        })

    if ordered_fields:
        c_id = f"CON-{c_idx:02d}"
        c_idx += 1
        constraints.append(f"Preserve exact ordered output fields: {', '.join(ordered_fields)}")
        typed_constraints.append({
            "constraint_id": c_id,
            "constraint_type": "output_fields",
            "description": f"Output must contain exact ordered fields: {', '.join(ordered_fields)}",
            "target_field": "required_fields",
            "operator": "contains_all_ordered",
            "value": ordered_fields,
            "values": ordered_fields,
            "required": True,
        })

    if contract_refs:
        c_id = f"CON-{c_idx:02d}"
        c_idx += 1
        constraints.append(f"Preserve exact contract identifiers/numbers: {', '.join(contract_refs)}")
        typed_constraints.append({
            "constraint_id": c_id,
            "constraint_type": "restriction",
            "description": f"Must preserve exact document numbers/identifiers: {', '.join(contract_refs)}",
            "target_field": "contract_references",
            "operator": "contains_all",
            "value": contract_refs,
            "values": contract_refs,
            "required": True,
        })

    for th in thresholds:
        c_id = f"CON-{c_idx:02d}"
        c_idx += 1
        constraints.append(f"Enforce rule: {th['field']} {th['operator']} {th['value']}")
        typed_constraints.append({
            "constraint_id": c_id,
            "constraint_type": "restriction" if th.get("is_restriction") else "numeric_threshold",
            "description": f"Condition branch enforces {th['field']} {th['operator']} {th['value']}",
            "target_field": th["field"],
            "operator": th["operator"],
            "value": th["value"],
            "values": [],
            "required": True,
        })

    if requires_approval:
        c_id = f"CON-{c_idx:02d}"
        c_idx += 1
        constraints.append("Mandatory human approval gate required before protected operations and final output")
        typed_constraints.append({
            "constraint_id": c_id,
            "constraint_type": "approval",
            "description": "Human Approval component must dominate execution before protected actions/output",
            "target_field": "approval_state",
            "operator": "equals",
            "value": "APPROVED",
            "values": [],
            "required": True,
        })

    if excluded_caps:
        sorted_excluded = sorted(excluded_caps)
        c_id = f"CON-{c_idx:02d}"
        c_idx += 1
        constraints.append(f"Explicitly excluded components/capabilities: {', '.join(sorted_excluded)}")
        typed_constraints.append({
            "constraint_id": c_id,
            "constraint_type": "restriction",
            "description": f"Explicitly prohibited components/capabilities: {', '.join(sorted_excluded)}",
            "target_field": "excluded_capabilities",
            "operator": "excludes_all",
            "value": sorted_excluded,
            "values": sorted_excluded,
            "required": True,
        })

    if is_weather and not thresholds:
        constraints.append("Ensure humidity is in range [0, 100]% and wind speed >= 0")

    if not constraints:
        constraints.append("Ensure schema adherence and canonical component safety")

    # 5. Functional & Non-Functional + Stable Requirement Records (REQ-01, REQ-02...)
    req_records: List[Dict[str, Any]] = []
    r_idx = 1

    def _add_req(cat: str, desc: str, fields: List[str] = None, tf: str = None, op: str = None, val: Any = None):
        nonlocal r_idx
        req_records.append({
            "requirement_id": f"REQ-{r_idx:02d}",
            "category": cat,
            "description": desc,
            "fields": fields or [],
            "target_field": tf,
            "operator": op,
            "threshold_value": val,
            "required": True,
        })
        r_idx += 1

    _add_req("input", f"Ingest and validate source input: {', '.join(inputs)}")
    if not is_echo:
        _add_req("processing", f"Execute core processing pipeline for: {', '.join(processing[:2])}")
    if is_weather:
        _add_req(
            "threshold",
            "Evaluate severe weather threshold: wind_speed > 50",
            tf="wind_speed",
            op="greater_than",
            val=50,
        )
    if ordered_fields:
        _add_req(
            "output",
            f"Produce {output_format or 'structured'} payload containing exact fields: {', '.join(ordered_fields)}",
            fields=ordered_fields,
            tf="outputFormat",
            op="equals",
            val=output_format or "json",
        )
    else:
        _add_req(
            "output",
            f"Generate deliverable in '{output_format or 'markdown'}' format: {outputs[0]}",
            tf="outputFormat",
            op="equals",
            val=output_format or "markdown",
        )

    for th in thresholds:
        _add_req(
            "threshold",
            f"Evaluate branch condition: {th['field']} {th['operator']} {th['value']}",
            tf=th["field"],
            op=th["operator"],
            val=th["value"],
        )

    if requires_approval:
        _add_req(
            "approval",
            "Enforce mandatory Human Approval checkpoint prior to protected actions and terminal output",
            tf="approval_state",
            op="equals",
            val="APPROVED",
        )

    for tl in matched_tools:
        _add_req(
            "tool",
            f"Execute registered M4 tool '{tl}'",
            tf="toolName",
            op="equals",
            val=tl,
        )

    if contract_refs:
        _add_req(
            "constraint",
            f"Preserve exact contract/document identifiers: {', '.join(contract_refs)}",
            fields=contract_refs,
        )

    functional = [r["description"] for r in req_records]
    non_functional = [
        "Execution respects exact topological dependencies and DAG order",
        "Strict adherence to M3 canonical components and M4 registered tools",
        "Immutable original requirement baseline preserved across clarification turns",
    ]

    # Objective
    if is_weather:
        objective = "Predict weather conditions using temperature, humidity, and wind speed"
    elif is_resume and not ordered_fields and not thresholds:
        objective = "Evaluate candidates using resumes and job descriptions"
    else:
        clean_desc = original_text.strip()
        objective = clean_desc if len(clean_desc) <= 100 else f"{clean_desc[:97]}..."

    return {
        "project_objective": objective,
        "inputs": inputs,
        "processing": processing,
        "outputs": outputs,
        "tools": matched_tools,
        "constraints": constraints,
        "functional": functional,
        "non_functional": non_functional,
        "requirement_records": req_records,
        "typed_constraints": typed_constraints,
        "ordered_fields": ordered_fields,
        "contract_refs": contract_refs,
        "thresholds": thresholds,
        "output_format": output_format or "markdown",
        "contradictions": contradictions,
        "unsupported_capabilities": unsupported,
        "excluded_capabilities": sorted(excluded_caps),
        "is_echo": is_echo,
        "has_doc": has_doc,
        "requires_approval": requires_approval,
    }


# ---------------------------------------------------------------------------
# Traceable Typed Criteria, Edge Cases & Test Scenarios (BRIEF-2-05)
# ---------------------------------------------------------------------------
def _synthesize_traceable_criteria_and_tests(
    objective: str,
    requirements: Dict[str, Any],
    tasks: List[Dict[str, Any]],
    original_text: str,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Produces 1-to-1 traceable requirement -> acceptance criterion -> positive/negative/boundary test scenarios.
    Never emits generic untethered rules when concrete fields, formats, thresholds, or approvals exist.
    """
    req_records: List[Dict[str, Any]] = requirements.get("requirement_records", [])
    ordered_fields: List[str] = requirements.get("ordered_fields", [])
    thresholds: List[Dict[str, Any]] = requirements.get("thresholds", [])
    output_format: str = requirements.get("output_format", "markdown")
    requires_approval: bool = bool(requirements.get("requires_approval")) or any(
        t.get("component") == "Human Approval" for t in tasks
    )
    has_doc = any(t.get("component") == "Document Reader" for t in tasks)
    p_lower = original_text.lower()
    is_weather = _has_keyword(p_lower, ["weather", "temperature", "humidity", "wind", "forecast", "climate"])

    acceptance_criteria: List[Dict[str, Any]] = []
    edge_cases: List[Dict[str, Any]] = []
    test_scenarios: List[Dict[str, Any]] = []

    ac_idx = 1
    ts_idx = 1
    ec_idx = 1

    def _next_ac_id() -> str:
        nonlocal ac_idx
        cid = f"AC{ac_idx}"
        ac_idx += 1
        return cid

    def _next_ts_id() -> str:
        nonlocal ts_idx
        tid = f"TS{ts_idx}"
        ts_idx += 1
        return tid

    def _next_ec_id() -> str:
        nonlocal ec_idx
        eid = f"EC{ec_idx}"
        ec_idx += 1
        return eid

    # Find matching requirement_id helper (unique 1-to-1 per category)
    def _find_req_id(category: str, fallback: str) -> str:
        for r in req_records:
            if r.get("category") == category:
                return r["requirement_id"]
        return fallback

    # 1. Input Acceptance Criterion & Positive/Negative Test
    input_ac_id = _next_ac_id()
    input_req_id = _find_req_id("input", "REQ-01")
    if is_weather:
        acceptance_criteria.append({
            "id": input_ac_id,
            "criterion_id": input_ac_id,
            "requirement_id": input_req_id,
            "criteria": "System must ingest temperature, humidity, and wind speed inputs.",
            "assertion": "System must ingest temperature, humidity, and wind speed inputs.",
            "description": "Validates numerical atmospheric payload fields.",
            "pass_condition": "Required fields ['temperature', 'humidity', 'wind_speed'] present.",
            "required_fields": ["temperature", "humidity", "wind_speed"],
            "expected_type": "object",
            "sample_input": {"temperature": 22.5, "humidity": 60, "wind_speed": 15.0},
            "example_type": "positive",
        })
        test_scenarios.append({
            "test_id": _next_ts_id(),
            "requirement_id": input_ac_id,
            "test_description": "Verify nominal weather prediction pipeline with valid inputs",
            "test_input": {"temperature": 22.5, "humidity": 60, "wind_speed": 15.0},
            "expected_output": "Weather prediction report containing condition classification and summary",
            "expected_status": "SUCCESS",
            "expected_outcome": "SUCCESS",
            "pass_fail_condition": "Status is SUCCESS and output contains condition prediction",
            "scenario_type": "positive",
        })
    elif has_doc:
        acceptance_criteria.append({
            "id": input_ac_id,
            "criterion_id": input_ac_id,
            "requirement_id": input_req_id,
            "criteria": f"System must ingest and parse source document for '{objective[:60]}'.",
            "assertion": f"System must ingest and parse source document for '{objective[:60]}'.",
            "description": "Document Reader parses incoming file without unhandled errors.",
            "pass_condition": "Parsed text content is non-empty.",
            "expected_type": "string",
            "min_length": 1,
            "sample_input": {"filePath": "https://agentforge.ai/samples/input_document.pdf"},
            "example_type": "positive",
        })
    else:
        acceptance_criteria.append({
            "id": input_ac_id,
            "criterion_id": input_ac_id,
            "requirement_id": input_req_id,
            "criteria": f"System must accept valid input payload for '{objective[:60]}'.",
            "assertion": f"System must accept valid input payload for '{objective[:60]}'.",
            "description": "Input node validates non-empty required input.",
            "pass_condition": "Valid input payload accepted without validation errors.",
            "expected_type": "object" if output_format == "json" else "string",
            "min_length": 1,
            "sample_input": {"text": "Sample input content requiring processing and summary."},
            "example_type": "positive",
        })

    # Negative empty-input scenario
    test_scenarios.append({
        "test_id": _next_ts_id(),
        "requirement_id": input_ac_id,
        "test_description": "Verify safe rejection of empty or missing required input",
        "test_input": {},
        "expected_output": "Validation error indicating missing required input",
        "expected_status": "FAILURE",
        "expected_outcome": "SAFE_REJECTION",
        "pass_fail_condition": "Execution safely rejects empty input without crashing",
        "scenario_type": "negative",
    })
    edge_cases.append({
        "scenario_id": _next_ec_id(),
        "description": "Missing or empty input payload",
        "input_condition": "Empty object {} or blank input text submitted",
        "expected_behavior": "Input component raises safe validation rejection error",
        "expected_result": "SAFE_REJECTION with clear missing-input explanation",
        "sample_input": {},
        "expected_outcome": "SAFE_REJECTION",
        "severity": "High",
    })

    # 2. Exact Output Format & Ordered Fields Criterion
    out_ac_id = _next_ac_id()
    out_req_id = _find_req_id("output", "REQ-02")
    if output_format == "json" and ordered_fields:
        sample_obj = {f: f"sample_{f}" for f in ordered_fields}
        acceptance_criteria.append({
            "id": out_ac_id,
            "criterion_id": out_ac_id,
            "requirement_id": out_req_id,
            "criteria": f"Output must be valid JSON containing exact ordered keys: {', '.join(ordered_fields)}.",
            "assertion": f"Output must be valid JSON object containing required fields: {', '.join(ordered_fields)}.",
            "description": f"Verifies strict JSON schema compliance with ordered fields {ordered_fields}.",
            "pass_condition": f"Parsed JSON object contains all required keys {ordered_fields}.",
            "expected_type": "object",
            "required_fields": list(ordered_fields),
            "sample_input": {"text": f"Input text to extract {', '.join(ordered_fields)}"},
            "example_type": "positive",
        })
        test_scenarios.append({
            "test_id": _next_ts_id(),
            "requirement_id": out_ac_id,
            "test_description": f"Verify JSON output preserves exact fields {ordered_fields}",
            "test_input": {"text": "First quarterly meeting reviewed launch tasks and next action items."},
            "expected_output": sample_obj,
            "expected_status": "SUCCESS",
            "expected_outcome": "SUCCESS",
            "pass_fail_condition": f"Output is JSON object with exact keys {ordered_fields}",
            "scenario_type": "positive",
        })
    elif ordered_fields:
        acceptance_criteria.append({
            "id": out_ac_id,
            "criterion_id": out_ac_id,
            "requirement_id": out_req_id,
            "criteria": f"Output must preserve requested fields: {', '.join(ordered_fields)} in '{output_format}' format.",
            "assertion": f"Output contains required fields {ordered_fields}.",
            "description": "Verifies no requested field is dropped.",
            "pass_condition": f"Output contains fields {ordered_fields}.",
            "required_fields": list(ordered_fields),
            "expected_type": "object" if output_format == "json" else "string",
            "example_type": "positive",
        })
        test_scenarios.append({
            "test_id": _next_ts_id(),
            "requirement_id": out_ac_id,
            "test_description": f"Verify deliverable includes exact fields {ordered_fields}",
            "test_input": {"document": f"Sample document containing {', '.join(ordered_fields)}"},
            "expected_output": {f: f"extracted_{f}" for f in ordered_fields},
            "expected_status": "SUCCESS",
            "expected_outcome": "SUCCESS",
            "pass_fail_condition": f"All fields {ordered_fields} present in final output",
            "scenario_type": "positive",
        })
    else:
        acceptance_criteria.append({
            "id": out_ac_id,
            "criterion_id": out_ac_id,
            "requirement_id": out_req_id,
            "criteria": f"System must produce final output strictly in '{output_format}' format.",
            "assertion": f"Final output adheres to '{output_format}' outputFormat.",
            "description": f"Validates Output node configuration format '{output_format}'.",
            "pass_condition": f"Final deliverable generated cleanly as '{output_format}'.",
            "expected_type": "object" if output_format == "json" else "string",
            "min_length": 1,
            "example_type": "positive",
        })
        if not is_weather:
            test_scenarios.append({
                "test_id": _next_ts_id(),
                "requirement_id": out_ac_id,
                "test_description": f"Verify nominal output generation in '{output_format}' format",
                "test_input": {"text": "Sample valid input payload"},
                "expected_output": f"Valid {output_format} deliverable",
                "expected_status": "SUCCESS",
                "expected_outcome": "SUCCESS",
                "pass_fail_condition": f"Output generated successfully in '{output_format}' format",
                "scenario_type": "positive",
            })

    # 3. Exact Numeric Threshold / Restriction Criteria & Boundary Tests (e.g. CSV 119/120/121, age 17/18)
    threshold_reqs = [r for r in req_records if r.get("category") == "threshold"]
    for idx, th in enumerate(thresholds):
        th_ac_id = _next_ac_id()
        th_req_id = threshold_reqs[idx]["requirement_id"] if idx < len(threshold_reqs) else f"REQ-TH-{idx+1}"
        field = th["field"]
        op = th["operator"]
        val = th["value"]

        is_strict_gt = op == "greater_than"
        is_gte = op == "greater_than_or_equal"
        is_lt = op == "less_than"
        is_lte = op == "less_than_or_equal"

        min_v = float(val) if op in ("greater_than", "greater_than_or_equal") else None
        max_v = float(val) if op in ("less_than", "less_than_or_equal") else None

        acceptance_criteria.append({
            "id": th_ac_id,
            "criterion_id": th_ac_id,
            "requirement_id": th_req_id,
            "criteria": f"Condition branch must enforce '{field} {op} {val}'.",
            "assertion": f"Route true when '{field} {op} {val}', else route false.",
            "description": f"Deterministic boundary check for '{field}' against threshold {val}.",
            "pass_condition": f"Values satisfying {field} {op} {val} route to 'true' branch.",
            "operator": op,
            "expected_value": val,
            "min_value": min_v,
            "max_value": max_v,
            "expected_branch": "true",
            "sample_input": {field: val + 1 if (is_strict_gt or is_gte) else val - 1},
            "example_type": "boundary",
        })

        # Compute exact boundary values (e.g. val=120 -> 119, 120, 121; val=18 -> 17, 18)
        below = val - 1
        exact = val
        above = val + 1

        if is_strict_gt:
            pass_val, eq_passes = above, False
        elif is_gte:
            pass_val, eq_passes = exact, True
        elif is_lt:
            pass_val, eq_passes = below, False
        elif is_lte:
            pass_val, eq_passes = exact, True
        else:
            pass_val, eq_passes = exact, True

        # Passing boundary case
        test_scenarios.append({
            "test_id": _next_ts_id(),
            "requirement_id": th_ac_id,
            "test_description": f"Verify '{field}={pass_val}' satisfies '{field} {op} {val}' (included/true)",
            "test_input": {field: pass_val},
            "expected_output": {"included": True, "branch": "true", field: pass_val},
            "expected_status": "SUCCESS",
            "expected_outcome": "SUCCESS",
            "pass_fail_condition": f"Condition routes {field}={pass_val} to true branch",
            "scenario_type": "positive",
        })

        # Exact threshold boundary check (especially critical for strict > vs >= like CSV 119/120/121)
        if is_strict_gt or is_lt:
            test_scenarios.append({
                "test_id": _next_ts_id(),
                "requirement_id": th_ac_id,
                "test_description": f"Verify exact boundary '{field}={exact}' is excluded under strict '{op} {val}'",
                "test_input": {field: exact},
                "expected_output": {"included": eq_passes, "branch": "false", field: exact},
                "expected_status": "FAILURE",
                "expected_outcome": "SAFE_REJECTION",
                "pass_fail_condition": f"Strict boundary {field}={exact} is excluded (false branch)",
                "scenario_type": "edge_case",
            })

        # Failing side of threshold (e.g. 119 for >120, or 17 for >=18)
        fail_val = below if (is_strict_gt or is_gte) else above
        test_scenarios.append({
            "test_id": _next_ts_id(),
            "requirement_id": th_ac_id,
            "test_description": f"Verify '{field}={fail_val}' fails constraint '{field} {op} {val}' (excluded/rejected)",
            "test_input": {field: fail_val},
            "expected_output": {"included": False, "branch": "false", field: fail_val},
            "expected_status": "FAILURE",
            "expected_outcome": "SAFE_REJECTION",
            "pass_fail_condition": f"Value {field}={fail_val} is rejected / routed to false branch",
            "scenario_type": "negative",
        })

        edge_cases.append({
            "scenario_id": _next_ec_id(),
            "description": f"Threshold boundary check for {field} {op} {val}",
            "input_condition": f"{field} equals boundary {exact} or below-threshold {fail_val}",
            "expected_behavior": f"Condition evaluates strict '{op}' rule deterministically without drift",
            "expected_result": f"Exact boundary handled per {op} semantics; non-matching excluded",
            "sample_input": {field: fail_val},
            "expected_outcome": "SAFE_REJECTION",
            "severity": "High",
        })

    # 4. Human Approval Criterion
    if requires_approval:
        app_ac_id = _next_ac_id()
        app_req_id = _find_req_id("approval", "REQ-APP")
        acceptance_criteria.append({
            "id": app_ac_id,
            "criterion_id": app_ac_id,
            "requirement_id": app_req_id,
            "criteria": "Workflow must pause at Human Approval gate before executing protected actions or final output.",
            "assertion": "Execution pauses with WAITING_FOR_APPROVAL until authorized reviewer signs off.",
            "description": "Ensures mandatory human-in-the-loop domination across every reachable path.",
            "pass_condition": "Execution enters WAITING_FOR_APPROVAL prior to terminal completion.",
            "expected_approval_state": "WAITING_FOR_APPROVAL",
            "example_type": "positive",
        })
        test_scenarios.append({
            "test_id": _next_ts_id(),
            "requirement_id": app_ac_id,
            "test_description": "Verify workflow pauses at mandatory Human Approval gate before downstream action",
            "test_input": {"trigger": "valid_payload", "approval_decision": "PENDING"},
            "expected_output": {"status": "WAITING_FOR_APPROVAL"},
            "expected_status": "WAITING_FOR_APPROVAL",
            "expected_outcome": "WAITING_FOR_APPROVAL",
            "pass_fail_condition": "Protected action and Output do not run without explicit human approval",
            "scenario_type": "edge_case",
        })

    # 5. Weather storm & bounds fallback scenarios
    if is_weather:
        storm_ac_id = _next_ac_id()
        storm_req_id = _find_req_id("processing", "REQ-03")
        acceptance_criteria.append({
            "id": storm_ac_id,
            "criterion_id": storm_ac_id,
            "requirement_id": storm_req_id,
            "criteria": "Condition router must validate atmospheric sensor bounds and escalate severe storm advisories.",
            "assertion": "Wind speed > 50 km/h triggers severe storm alert; invalid sensor readings reject safely.",
            "description": "Validates range boundaries and conditional storm advisory routing.",
            "pass_condition": "Out-of-bounds readings fail safely; storm thresholds route severe warning.",
            "expected_type": "string",
            "example_type": "boundary",
        })
        edge_cases.extend([
            {
                "scenario_id": _next_ec_id(),
                "description": "Physical parameter boundary violation",
                "input_condition": "Humidity < 0% or > 100%, or wind speed < 0 km/h",
                "expected_behavior": "Validation rule flags out-of-bounds sensor reading before invoking LLM",
                "expected_result": "Descriptive range violation message returned safely",
                "sample_input": {"temperature": 25.0, "humidity": 150, "wind_speed": -10.0},
                "expected_outcome": "SAFE_REJECTION",
                "severity": "High",
            },
            {
                "scenario_id": _next_ec_id(),
                "description": "Severe atmospheric storm condition",
                "input_condition": "Wind speed > 50 km/h",
                "expected_behavior": "Condition node routes to severe weather advisory branch",
                "expected_result": "Severe weather alert included in output report",
                "sample_input": {"temperature": 18.0, "humidity": 95, "wind_speed": 75.0},
                "expected_outcome": "SUCCESS",
                "severity": "Medium",
            },
        ])
        test_scenarios.extend([
            {
                "test_id": _next_ts_id(),
                "requirement_id": storm_ac_id,
                "test_description": "Verify boundary validation for out-of-bounds humidity and wind speed",
                "test_input": {"temperature": 25.0, "humidity": 150, "wind_speed": -10.0},
                "expected_output": "Boundary range validation error",
                "expected_status": "FAILURE",
                "expected_outcome": "SAFE_REJECTION",
                "pass_fail_condition": "System rejects out-of-range sensor readings safely",
                "scenario_type": "negative",
            },
            {
                "test_id": _next_ts_id(),
                "requirement_id": storm_ac_id,
                "test_description": "Verify severe storm alert routing when wind speed exceeds threshold",
                "test_input": {"temperature": 18.0, "humidity": 95, "wind_speed": 75.0},
                "expected_output": "Weather prediction report with severe warning advisory",
                "expected_status": "SUCCESS",
                "expected_outcome": "SUCCESS",
                "pass_fail_condition": "Condition node triggers high-wind warning advisory",
                "scenario_type": "edge_case",
            },
        ])

    # Document parsing failure edge case when Document Reader is present
    if has_doc:
        edge_cases.append({
            "scenario_id": _next_ec_id(),
            "description": "Corrupt, 0-byte, or password-protected uploaded document",
            "input_condition": "Unreadable PDF/DOCX/CSV or 0-byte file submitted to Document Reader",
            "expected_behavior": "Document Reader catches parse error and raises safe rejection",
            "expected_result": "SAFE_REJECTION with clear document parsing notice",
            "severity": "High",
        })

    # General provider degradation resilience edge case
    edge_cases.append({
        "scenario_id": _next_ec_id(),
        "description": "Upstream LLM provider timeout or rate limit",
        "input_condition": "Gemini returns HTTP 429 rate limit or request exceeds timeout budget",
        "expected_behavior": "Bounded retry within limit; deterministic fallback without spoofing Gemini",
        "expected_result": "Degraded or deterministic fallback status recorded cleanly",
        "severity": "Medium",
    })

    return acceptance_criteria, edge_cases, test_scenarios


def _heuristic_assumptions(objective: str, requirements: Dict[str, Any]) -> List[str]:
    return [
        "Original natural-language request remains immutable across clarification turns.",
        "All workflow components adhere strictly to the 7 canonical M3 definitions.",
        "All external Tool components use capabilities registered in Member 4's tool registry.",
        "Automated verification is driven by Member 5 using typed criteria and scenarios.",
    ]


# ---------------------------------------------------------------------------
# Deterministic Task & Connection Decomposition (BRIEF-2-01, 03, 04)
# ---------------------------------------------------------------------------
def _build_connections_from_tasks(tasks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Builds explicit named WorkflowConnectionSpec items from dependencies and branch_conditions."""
    task_map = {str(t.get("task_id", "")).strip(): t for t in tasks if t.get("task_id")}
    connections: List[Dict[str, Any]] = []
    seen: Set[Tuple[str, str, Optional[str]]] = set()

    # 1. Emit explicit branch edges first so both convergent branches (e.g. true/false -> Output) are preserved
    covered_pairs: Set[Tuple[str, str]] = set()
    for src_task in tasks:
        src_id = str(src_task.get("task_id", "")).strip()
        src_comp = str(src_task.get("component", "")).strip()
        src_outputs = CANONICAL_PORTS.get(src_comp, {}).get("outputs", [])
        branches = src_task.get("branch_conditions") or {}
        if not src_id or not isinstance(branches, dict) or not branches:
            continue
        for b_key, b_target in branches.items():
            tgt_id = str(b_target).strip()
            if tgt_id not in task_map:
                continue
            tgt_comp = str(task_map[tgt_id].get("component", "")).strip()
            tgt_inputs = CANONICAL_PORTS.get(tgt_comp, {}).get("inputs", [])
            tgt_handle = tgt_inputs[0] if tgt_inputs else None
            cond = str(b_key).strip()
            src_handle = cond if cond in src_outputs else (src_outputs[0] if src_outputs else None)
            sig = (src_id, tgt_id, cond)
            if sig not in seen:
                seen.add(sig)
                covered_pairs.add((src_id, tgt_id))
                connections.append({
                    "id": f"conn_{src_id}_{tgt_id}_{cond}",
                    "source": src_id,
                    "target": tgt_id,
                    "source_handle": src_handle,
                    "target_handle": tgt_handle,
                    "condition": cond,
                })

    # 2. Emit sequential/DAG edges from dependencies not already represented by branch_conditions
    for t in tasks:
        tgt_id = str(t.get("task_id", "")).strip()
        tgt_comp = str(t.get("component", "")).strip()
        tgt_inputs = CANONICAL_PORTS.get(tgt_comp, {}).get("inputs", [])
        tgt_handle = tgt_inputs[0] if tgt_inputs else None

        for dep in t.get("dependencies", []) or []:
            src_id = str(dep).strip()
            if src_id not in task_map or (src_id, tgt_id) in covered_pairs:
                continue
            src_task = task_map[src_id]
            src_comp = str(src_task.get("component", "")).strip()
            src_outputs = CANONICAL_PORTS.get(src_comp, {}).get("outputs", [])

            if src_comp == "Condition":
                src_handle = "true"
            elif src_comp == "Human Approval":
                src_handle = "approved"
            else:
                src_handle = src_outputs[0] if src_outputs else None

            sig = (src_id, tgt_id, None)
            if sig not in seen:
                seen.add(sig)
                connections.append({
                    "id": f"conn_{src_id}_{tgt_id}",
                    "source": src_id,
                    "target": tgt_id,
                    "source_handle": src_handle,
                    "target_handle": tgt_handle,
                    "condition": None,
                })

    return connections


def _enrich_next_steps_and_branches(tasks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Populates forward `next_steps` and explicit M3 `config` on every task."""
    forward_map: Dict[str, List[str]] = {str(t.get("task_id", "")): [] for t in tasks if t.get("task_id")}
    for t in tasks:
        tid = str(t.get("task_id", "")).strip()
        for dep in t.get("dependencies", []) or []:
            dep_s = str(dep).strip()
            if dep_s in forward_map and tid not in forward_map[dep_s]:
                forward_map[dep_s].append(tid)

    enriched: List[Dict[str, Any]] = []
    for t in tasks:
        item = dict(t)
        tid = str(item.get("task_id", "")).strip()
        item["id"] = tid
        item["step_id"] = tid
        item["title"] = item.get("task_name") or item.get("title") or f"Task {tid}"
        item["next_steps"] = item.get("next_steps") or forward_map.get(tid, [])

        hints = item.get("component_config_hints") or {}
        cfg = item.get("config") or {}
        merged_cfg = {**hints, **cfg}
        item["component_config_hints"] = merged_cfg
        item["config"] = merged_cfg

        comp = str(item.get("component", "")).strip()
        if comp in CANONICAL_PORTS:
            item["inputs"] = item.get("inputs") or list(CANONICAL_PORTS[comp]["inputs"])
            item["outputs"] = item.get("outputs") or list(CANONICAL_PORTS[comp]["outputs"])

        enriched.append(item)
    return enriched


def _heuristic_task_decomposition(
    objective: str,
    requirements: Dict[str, Any],
    description: str,
) -> List[Dict[str, Any]]:
    """
    Generates ordered executable tasks preserving exact requested formats, fields,
    thresholds, M4 registered tools, and human approval domination.
    """
    positive_desc = _strip_negated_clauses(description)
    p_lower = positive_desc.lower()
    excluded_caps: Set[str] = set(requirements.get("excluded_capabilities") or []) | _detect_excluded_capabilities(description)
    ordered_fields: List[str] = requirements.get("ordered_fields") if "ordered_fields" in requirements else _extract_ordered_fields(positive_desc)
    contract_refs: List[str] = requirements.get("contract_refs") if "contract_refs" in requirements else _extract_contract_or_numeric_refs(positive_desc)
    thresholds: List[Dict[str, Any]] = requirements.get("thresholds") if "thresholds" in requirements else _extract_numeric_thresholds(description)
    output_format: str = requirements.get("output_format") or "markdown"
    req_tools: List[str] = requirements.get("executable_tools") or requirements.get("tools") or []
    requires_approval: bool = bool(requirements.get("requires_approval")) and "human_approval" not in excluded_caps
    req_records: List[Dict[str, Any]] = requirements.get("requirement_records", [])

    def _reqs_for(category: str, target_field: Optional[str] = None) -> List[str]:
        ids = []
        for r in req_records:
            if r.get("category") == category:
                if target_field is None or r.get("target_field") == target_field:
                    ids.append(r["requirement_id"])
        return ids

    is_weather = _has_keyword(p_lower, ["weather", "temperature", "humidity", "wind", "forecast", "climate"])
    if is_weather:
        return [
            {
                "task_id": "T1",
                "task_name": "Ingest Weather Data",
                "description": "Ingest environmental metrics: temperature, humidity, and wind speed readings.",
                "component": "Input",
                "input": "User payload: temperature, humidity, wind speed",
                "expected_output": "Validated atmospheric metric payload",
                "dependencies": [],
                "execution_order": 1,
                "component_config_hints": {"inputType": "json", "required": True, "parameters": ["temperature", "humidity", "wind_speed"]},
                "requirement_ids": _reqs_for("input"),
            },
            {
                "task_id": "T2",
                "task_name": "Predict Weather Conditions",
                "description": "Analyze environmental metrics using Gemini AI reasoning to predict conditions and risk.",
                "component": "LLM",
                "input": "Validated metrics from T1",
                "expected_output": "Predicted weather conditions, forecast summary, and risk classifications",
                "dependencies": ["T1"],
                "execution_order": 2,
                "component_config_hints": {
                    "model": settings.GEMINI_DEFAULT_MODEL,
                    "temperature": 0.2,
                    "responseFormat": "json_object" if output_format == "json" else "text",
                    "systemPrompt": "Analyze temperature, humidity, and wind speed to predict weather conditions and storm risk.",
                },
                "requirement_ids": _reqs_for("processing"),
            },
            {
                "task_id": "T3",
                "task_name": "Check Severe Weather Alert",
                "description": "Evaluate threshold rule (wind_speed > 50) to determine severe weather hazard alert.",
                "component": "Condition",
                "input": "Weather condition metrics from T2",
                "expected_output": "Severe weather alert routing decision (true/false)",
                "dependencies": ["T2"],
                "execution_order": 3,
                "branch_conditions": {"true": "T4", "false": "T4"},
                "component_config_hints": {
                    "operator": "greater_than",
                    "leftOperand": "wind_speed",
                    "rightOperand": 50,
                    "true_target": "T4",
                    "false_target": "T4",
                },
                "requirement_ids": _reqs_for("threshold"),
            },
            {
                "task_id": "T4",
                "task_name": "Generate Weather Prediction Report",
                "description": "Synthesize and format final weather prediction deliverable.",
                "component": "Output",
                "input": "Forecast analysis and alert details from T3",
                "expected_output": f"Formatted weather prediction deliverable ({output_format})",
                "dependencies": ["T3"],
                "execution_order": 4,
                "component_config_hints": {"outputFormat": output_format, "includeExecutionMetrics": True},
                "requirement_ids": _reqs_for("output"),
            },
        ]

    # Direct no-LLM echo / pass-through pipeline (strictly Input -> Output, no Document Reader/LLM/Human Approval)
    has_doc = (
        bool(requirements.get("has_doc"))
        if "has_doc" in requirements
        else (
            _has_keyword(p_lower, ["pdf", "resume", "invoice", "doc", "document", "file", "cv", "receipt", "manual", "contract", "csv"])
            and "document_reader" not in excluded_caps
        )
    )
    is_echo = bool(requirements.get("is_echo")) or (
        (
            _is_plain_text_identity_request(p_lower)
            or _has_keyword(p_lower, ["echo", "pass through", "pass-through", "passthrough", "verbatim", "pass straight", "directly to output"])
            or "llm" in excluded_caps
        )
        and not has_doc
        and not req_tools
        and not thresholds
        and not requires_approval
        and not ordered_fields
    )
    if is_echo:
        is_text_echo = _has_keyword(p_lower, ["text", "pasted", "message", "verbatim", "raw_text", "raw text", "plain text"])
        return [
            {
                "task_id": "T1",
                "task_name": "Receive User Text" if is_text_echo else "Receive Input",
                "description": "Ingest user input payload directly without transformation or external side effects.",
                "component": "Input",
                "input": ", ".join(requirements.get("inputs", ["User text input"])),
                "expected_output": "Unmodified user input payload",
                "dependencies": [],
                "next_steps": ["T2"],
                "execution_order": 1,
                "component_config_hints": {"inputType": "text", "required": True},
                "requirement_ids": _reqs_for("input"),
            },
            {
                "task_id": "T2",
                "task_name": "Emit Echo Output",
                "description": f"Emit unmodified input directly in '{output_format}' format with no LLM or external effects.",
                "component": "Output",
                "input": "Direct payload from T1",
                "expected_output": f"Direct echoed '{output_format}' output",
                "dependencies": ["T1"],
                "next_steps": [],
                "execution_order": 2,
                "component_config_hints": {"outputFormat": output_format, "includeExecutionMetrics": True},
                "requirement_ids": _reqs_for("output"),
            },
        ]

    is_resume = _has_keyword(p_lower, ["resume", "candidate", "recruiting", "cv"]) and not ordered_fields and not thresholds
    is_invoice = _has_keyword(p_lower, ["invoice", "receipt", "bill", "vendor", "purchase order"])
    is_csv = _has_keyword(p_lower, ["csv", "spreadsheet", "rows"]) and "document_reader" not in excluded_caps
    is_text_only = ("pasted text" in p_lower or "plain text" in p_lower) and not has_doc

    tasks: List[Dict[str, Any]] = []
    order = 1

    # 1. Input Task
    t1_id = f"T{order}"
    input_type = "file_url" if has_doc else ("json" if _has_keyword(p_lower, ["json input", "json payload", "form"]) else "text")
    tasks.append({
        "task_id": t1_id,
        "task_name": "Upload Resume" if is_resume else ("Ingest Pasted Text" if is_text_only else "Upload Input Data"),
        "description": "Ingest user-provided source files, pasted text, or structured parameters.",
        "component": "Input",
        "input": ", ".join(requirements.get("inputs", ["User input"])),
        "expected_output": "Validated raw input reference or text payload",
        "dependencies": [],
        "execution_order": order,
        "component_config_hints": {"inputType": input_type, "required": True},
        "requirement_ids": _reqs_for("input"),
    })
    prev_id = t1_id
    order += 1

    # 2. Document Reader (only if files/documents/CSV involved and not excluded)
    if has_doc:
        t2_id = f"T{order}"
        exts = [".csv"] if is_csv else ([".pdf"] if "pdf" in p_lower else [".pdf", ".docx", ".txt"])
        tasks.append({
            "task_id": t2_id,
            "task_name": "Extract Document Data",
            "description": f"Parse structured text, tables, and fields from incoming {', '.join(exts)} document.",
            "component": "Document Reader",
            "input": f"Input reference from {prev_id}",
            "expected_output": "Parsed document content and extracted fields",
            "dependencies": [prev_id],
            "execution_order": order,
            "component_config_hints": {
                "supportedExtensions": exts,
                "chunkSize": 1000,
                "chunkOverlap": 200,
                "extractTables": True,
            },
            "requirement_ids": _reqs_for("input") or _reqs_for("processing"),
        })
        prev_id = t2_id
        order += 1

    # 3. Tool Tasks requested explicitly before reasoning or alongside processing (e.g., calculator, json_parser)
    pre_llm_tools = [t for t in req_tools if t in ("calculator", "json_parser", "text_formatter")]
    post_approval_tools = [t for t in req_tools if t not in pre_llm_tools]

    for tl in pre_llm_tools:
        t_tool_id = f"T{order}"
        tasks.append({
            "task_id": t_tool_id,
            "task_name": f"Run {tl}",
            "description": f"Execute registered M4 tool '{tl}'.",
            "component": "Tool",
            "input": f"Parameters from {prev_id}",
            "expected_output": f"Deterministic output from '{tl}'",
            "dependencies": [prev_id],
            "execution_order": order,
            "component_config_hints": {"toolName": tl, "timeoutSeconds": 30},
            "requirement_ids": _reqs_for("tool", "toolName") or _reqs_for("processing"),
        })
        prev_id = t_tool_id
        order += 1

    # 4. LLM Reasoning / Extraction Task (skipped if LLM is explicitly excluded)
    if "llm" not in excluded_caps:
        t_llm_id = f"T{order}"
        llm_prompt = f"Process input for objective: {objective}."
        if ordered_fields:
            llm_prompt += f" Return exact ordered fields: {', '.join(ordered_fields)}."
        if contract_refs:
            llm_prompt += f" Preserve exact references: {', '.join(contract_refs)}."

        llm_hints: Dict[str, Any] = {
            "model": settings.GEMINI_DEFAULT_MODEL,
            "temperature": 0.2 if (output_format == "json" or ordered_fields or is_invoice) else 0.3,
            "maxOutputTokens": 2048,
            "responseFormat": "json_object" if output_format == "json" else "text",
            "systemPrompt": llm_prompt,
            "instructions": llm_prompt,
        }
        if ordered_fields:
            llm_hints["requiredFields"] = list(ordered_fields)
        if contract_refs:
            llm_hints["preservedReferences"] = list(contract_refs)

        tasks.append({
            "task_id": t_llm_id,
            "task_name": "Summarize & Structure JSON" if (output_format == "json" and ordered_fields) else ("Analyze and Compare Skills" if is_resume else "Analyze and Structure Data"),
            "description": llm_prompt,
            "component": "LLM",
            "input": f"Data from {prev_id}",
            "expected_output": f"Structured {', '.join(ordered_fields) if ordered_fields else 'analysis'} payload",
            "dependencies": [prev_id],
            "execution_order": order,
            "component_config_hints": llm_hints,
            "requirement_ids": _reqs_for("processing") + _reqs_for("constraint"),
        })
        prev_id = t_llm_id
        order += 1

    # 5. Condition Tasks (from exact extracted thresholds, OR resume score threshold)
    condition_indices: List[int] = []
    if thresholds:
        for th in thresholds:
            t_cond_id = f"T{order}"
            cond_hints = {
                "operator": th["operator"],
                "leftOperand": th["field"],
                "rightOperand": th["value"],
            }
            tasks.append({
                "task_id": t_cond_id,
                "task_name": f"Filter {th['field']} ({th['operator']} {th['value']})",
                "description": f"Evaluate condition: {th['field']} {th['operator']} {th['value']}.",
                "component": "Condition",
                "input": f"Extracted {th['field']} from {prev_id}",
                "expected_output": f"Boolean routing decision for {th['field']} {th['operator']} {th['value']}",
                "dependencies": [prev_id],
                "execution_order": order,
                "component_config_hints": cond_hints,
                "requirement_ids": _reqs_for("threshold", th["field"]) or _reqs_for("threshold"),
            })
            condition_indices.append(len(tasks) - 1)
            prev_id = t_cond_id
            order += 1
    elif is_resume or _has_keyword(p_lower, ["condition", "threshold"]):
        t_cond_id = f"T{order}"
        tasks.append({
            "task_id": t_cond_id,
            "task_name": "Check Evaluation Threshold",
            "description": "Evaluate conditional threshold rule to determine routing.",
            "component": "Condition",
            "input": f"Score from {prev_id}",
            "expected_output": "Boolean branching decision (true/false)",
            "dependencies": [prev_id],
            "execution_order": order,
            "component_config_hints": {
                "operator": "greater_than_or_equal",
                "leftOperand": "fit_score",
                "rightOperand": 7.0,
            },
            "requirement_ids": _reqs_for("threshold") or _reqs_for("processing"),
        })
        condition_indices.append(len(tasks) - 1)
        prev_id = t_cond_id
        order += 1

    # 6. Human Approval BEFORE any protected external tool operation AND before Output (never when excluded)
    if (requires_approval or is_resume) and "human_approval" not in excluded_caps:
        t_app_id = f"T{order}"
        tasks.append({
            "task_id": t_app_id,
            "task_name": "Human Approval Checkpoint",
            "description": "Mandatory human-in-the-loop gate before protected actions and terminal output.",
            "component": "Human Approval",
            "input": f"Payload from {prev_id}",
            "expected_output": "Explicit human approval or rejection decision",
            "dependencies": [prev_id],
            "execution_order": order,
            "component_config_hints": {
                "promptMessage": f"Approve workflow step for '{objective[:60]}' before continuing.",
                "timeoutMinutes": 1440,
                "defaultAction": "reject",
            },
            "requirement_ids": _reqs_for("approval"),
        })
        prev_id = t_app_id
        order += 1

    # 7. Protected External Tools (http_request, web_search) AFTER Human Approval
    for tl in post_approval_tools:
        t_tool_id = f"T{order}"
        tasks.append({
            "task_id": t_tool_id,
            "task_name": f"Execute External Tool ({tl})",
            "description": f"Invoke registered M4 external tool '{tl}'.",
            "component": "Tool",
            "input": f"Approved payload from {prev_id}",
            "expected_output": f"Execution response from '{tl}'",
            "dependencies": [prev_id],
            "execution_order": order,
            "component_config_hints": {"toolName": tl, "method": "POST", "timeoutSeconds": 30},
            "requirement_ids": _reqs_for("tool", "toolName") or _reqs_for("processing"),
        })
        prev_id = t_tool_id
        order += 1

    # 8. Final Output Task (strictly valid M3 outputFormat!)
    t_out_id = f"T{order}"
    out_hints: Dict[str, Any] = {
        "outputFormat": output_format,
        "includeExecutionMetrics": True,
    }
    if ordered_fields:
        out_hints["requiredFields"] = list(ordered_fields)

    tasks.append({
        "task_id": t_out_id,
        "task_name": "Deliver JSON Output" if output_format == "json" else "Generate Final Output",
        "description": f"Format and emit final deliverable strictly in '{output_format}' format.",
        "component": "Output",
        "input": f"Validated results from {prev_id}",
        "expected_output": f"Final {output_format} deliverable" + (f" with fields {ordered_fields}" if ordered_fields else ""),
        "dependencies": [prev_id],
        "execution_order": order,
        "component_config_hints": out_hints,
        "requirement_ids": _reqs_for("output"),
    })

    # Populate explicit branch targets on Condition tasks pointing to downstream task
    for c_idx in condition_indices:
        cond_task = tasks[c_idx]
        next_task = tasks[c_idx + 1] if c_idx + 1 < len(tasks) else tasks[-1]
        next_tid = next_task["task_id"]
        cond_task["branch_conditions"] = {"true": next_tid, "false": t_out_id}
        cond_task["component_config_hints"]["true_target"] = next_tid
        cond_task["component_config_hints"]["false_target"] = t_out_id

    return tasks


# ---------------------------------------------------------------------------
# Strict Workflow Plan Validation Function (BRIEF-2-01)
# ---------------------------------------------------------------------------
def _validate_component_config(tid: str, comp: str, hints: Dict[str, Any], registered_tools: List[str]) -> Tuple[List[str], List[str]]:
    """Validates typed per-component config parameters aligned with Member 3 components.py."""
    errs: List[str] = []
    acts: List[str] = []

    if comp == "Input":
        inp_type = hints.get("inputType")
        if inp_type is not None and inp_type not in ("text", "json", "file_url"):
            errs.append(f"Invalid Input.inputType '{inp_type}' in task '{tid}'. Allowed: text, json, file_url.")
            acts.append(f"Set task '{tid}' inputType to 'text', 'json', or 'file_url'.")

    elif comp == "Document Reader":
        chunk_size = hints.get("chunkSize", 1000)
        chunk_overlap = hints.get("chunkOverlap", 200)
        if not isinstance(chunk_size, int) or not (50 <= chunk_size <= 10000):
            errs.append(f"Document Reader task '{tid}' chunkSize must be an integer in [50, 10000].")
            acts.append(f"Set task '{tid}' chunkSize between 50 and 10000.")
        elif not isinstance(chunk_overlap, int) or chunk_overlap < 0 or chunk_overlap >= chunk_size:
            errs.append(f"Document Reader task '{tid}' chunkOverlap ({chunk_overlap}) must be in [0, chunkSize).")
            acts.append(f"Ensure chunkOverlap < chunkSize on task '{tid}'.")

    elif comp == "LLM":
        temp = hints.get("temperature", 0.7)
        if not isinstance(temp, (int, float)) or not (0.0 <= float(temp) <= 1.0):
            errs.append(f"LLM task '{tid}' temperature '{temp}' out of bounds [0.0, 1.0].")
            acts.append(f"Set temperature between 0.0 and 1.0 on task '{tid}'.")
        resp_fmt = hints.get("responseFormat")
        if resp_fmt is not None and resp_fmt not in ("text", "json_object"):
            errs.append(f"LLM task '{tid}' invalid responseFormat '{resp_fmt}'. Allowed: text, json_object.")
            acts.append(f"Set responseFormat to 'text' or 'json_object' on task '{tid}'.")

    elif comp == "Tool":
        tool_name = str(hints.get("toolName") or hints.get("tool") or "").strip()
        reg_lower = {t.lower(): t for t in registered_tools}
        if not tool_name or tool_name.lower() not in reg_lower:
            errs.append(
                f"Unregistered tool '{tool_name}' in task '{tid}'. "
                f"Registered M4 tools are: {', '.join(registered_tools)}."
            )
            acts.append(f"Configure task '{tid}' to use a registered M4 tool: {', '.join(registered_tools)}.")

    elif comp == "Condition":
        op = hints.get("operator")
        if op is not None and str(op).lower() not in SUPPORTED_CONDITION_OPERATORS:
            errs.append(f"Unsupported Condition operator '{op}' in task '{tid}'.")
            acts.append(f"Use a supported M3/M4 condition operator on task '{tid}'.")
        if "leftOperand" in hints and not str(hints["leftOperand"]).strip():
            errs.append(f"Condition task '{tid}' has empty leftOperand.")
            acts.append(f"Provide non-empty leftOperand on task '{tid}'.")

    elif comp == "Human Approval":
        timeout_mins = hints.get("timeoutMinutes")
        if timeout_mins is not None and (not isinstance(timeout_mins, int) or not (1 <= timeout_mins <= 1440)):
            errs.append(f"Human Approval task '{tid}' timeoutMinutes must be in [1, 1440].")
            acts.append(f"Set timeoutMinutes between 1 and 1440 on task '{tid}'.")
        default_act = hints.get("defaultAction")
        if default_act is not None and default_act not in ("reject", "escalate", "proceed"):
            errs.append(f"Human Approval task '{tid}' invalid defaultAction '{default_act}'.")
            acts.append(f"Set defaultAction to 'reject', 'escalate', or 'proceed' on task '{tid}'.")

    elif comp == "Output":
        out_fmt = hints.get("outputFormat") or hints.get("format")
        if out_fmt is not None and out_fmt not in ("markdown", "json", "raw_text", "file_download"):
            errs.append(
                f"Invalid Output format '{out_fmt}' in task '{tid}'. "
                "Allowed canonical outputFormat values: markdown, json, raw_text, file_download."
            )
            acts.append(f"Set outputFormat on task '{tid}' to one of: markdown, json, raw_text, file_download.")

    return errs, acts


def validate_workflow_plan(
    tasks: List[Dict[str, Any]],
    requirements: Optional[Dict[str, Any]] = None,
    context: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, List[str], List[str]]:
    """
    Strict typed, topological, port, tool, branch, and approval domination validator (BRIEF-2-01).
    Returns (is_valid, validation_errors, corrective_actions).
    """
    errors: List[str] = []
    actions: List[str] = []
    requirements = requirements or {}
    context = context or {}

    registered_tools = get_registered_tools(context.get("registered_tools"))

    if not tasks:
        errors.append("Workflow plan has no tasks defined.")
        actions.append("Decompose requirements into executable tasks.")
        return False, errors, actions

    # 1. Unique Task IDs
    seen_ids: Set[str] = set()
    duplicate_ids: Set[str] = set()
    for t in tasks:
        tid = str(t.get("task_id") or t.get("step_id") or t.get("id") or "").strip()
        if not tid:
            errors.append("Encountered task without a task_id.")
            actions.append("Assign a unique task_id (e.g. T1, T2) to every task.")
        elif tid in seen_ids:
            duplicate_ids.add(tid)
        else:
            seen_ids.add(tid)

    if duplicate_ids:
        errors.append(f"Duplicate task ID(s) detected: {', '.join(sorted(duplicate_ids))}.")
        actions.append("Ensure each task possesses a unique, distinct task_id.")

    task_map = {
        str(t.get("task_id") or t.get("step_id") or t.get("id") or "").strip(): t
        for t in tasks
        if (t.get("task_id") or t.get("step_id") or t.get("id"))
    }
    all_task_ids = set(task_map.keys())

    # 2. Strict Canonical Components + 3. Typed Config & M4 Tool Registry
    for t in tasks:
        tid = str(t.get("task_id") or t.get("step_id") or t.get("id") or "Unknown").strip()
        comp = str(t.get("component") or t.get("component_type") or "").strip()
        if comp not in SUPPORTED_COMPONENTS_LIST:
            errors.append(
                f"Invalid component type '{comp}' in task '{tid}'. "
                f"Supported canonical components are: {', '.join(SUPPORTED_COMPONENTS_LIST)}."
            )
            actions.append(
                f"Replace invalid component '{comp}' in task '{tid}' with one of {SUPPORTED_COMPONENTS_LIST}."
            )
            continue

        hints = dict(t.get("component_config_hints") or {})
        cfg = dict(t.get("config") or {})
        merged_cfg = {**hints, **cfg}
        if "toolName" not in merged_cfg and t.get("toolName"):
            merged_cfg["toolName"] = t["toolName"]
        if "tool" not in merged_cfg and t.get("tool"):
            merged_cfg["tool"] = t["tool"]

        cfg_errs, cfg_acts = _validate_component_config(tid, comp, merged_cfg, registered_tools)
        errors.extend(cfg_errs)
        actions.extend(cfg_acts)

    # 4. Dependency References (Missing, Self, Circular)
    for t in tasks:
        tid = str(t.get("task_id") or "Unknown").strip()
        deps = t.get("dependencies") or []
        if not isinstance(deps, list):
            errors.append(f"Task '{tid}' dependencies must be a list of task IDs.")
            actions.append(f"Format dependencies of task '{tid}' as a list.")
            continue

        for dep in deps:
            dep_str = str(dep).strip()
            if dep_str == tid:
                errors.append(f"Task '{tid}' has a self-referencing dependency on itself.")
                actions.append(f"Remove task '{tid}' from its own dependencies list.")
            elif dep_str not in all_task_ids:
                errors.append(f"Task '{tid}' references non-existent dependency '{dep_str}'.")
                actions.append(f"Remove or fix invalid dependency '{dep_str}' on task '{tid}'.")

    # Cycle Detection (DFS)
    graph = {
        tid: [str(d).strip() for d in (t.get("dependencies") or []) if str(d).strip() in all_task_ids]
        for tid, t in task_map.items()
    }
    visited: Dict[str, int] = {}
    cycle_detected: List[str] = []

    def dfs_cycle(curr: str, path: List[str]) -> bool:
        visited[curr] = 1
        path.append(curr)
        for dep in graph.get(curr, []):
            if dep == curr:
                continue
            if visited.get(dep, 0) == 1:
                cycle_idx = path.index(dep) if dep in path else 0
                if not cycle_detected:
                    cycle_detected.extend(path[cycle_idx:] + [dep])
                return True
            elif visited.get(dep, 0) == 0:
                if dfs_cycle(dep, path):
                    return True
        path.pop()
        visited[curr] = 2
        return False

    for node in all_task_ids:
        if visited.get(node, 0) == 0:
            if dfs_cycle(node, []):
                break

    if cycle_detected:
        errors.append(f"Circular dependency detected in tasks: {' -> '.join(cycle_detected)}.")
        actions.append("Refactor task dependencies to form a valid Directed Acyclic Graph (DAG).")

    # 5. Port Validation Between Connected Components
    for t in tasks:
        tid = str(t.get("task_id") or "Unknown").strip()
        comp = str(t.get("component") or "").strip()
        deps = [str(d).strip() for d in (t.get("dependencies") or []) if str(d).strip() in task_map]

        if comp == "Input" and deps:
            errors.append(
                f"Task '{tid}' of type 'Input' cannot have upstream dependencies "
                f"because 'Input' components have no input ports."
            )
            actions.append(f"Remove dependencies {deps} from root 'Input' task '{tid}'.")

        for dep in deps:
            dep_task = task_map.get(dep)
            if dep_task and str(dep_task.get("component", "")).strip() == "Output":
                errors.append(
                    f"Task '{tid}' depends on task '{dep}' of type 'Output', "
                    f"but 'Output' produces no outputs (invalid port connection)."
                )
                actions.append(f"Disconnect task '{tid}' from terminal 'Output' task '{dep}'.")

        hints = {**(t.get("component_config_hints") or {}), **(t.get("config") or {})}
        if "source_port" in hints and "target_port" in hints and deps:
            src_port = hints["source_port"]
            tgt_port = hints["target_port"]
            dep_comp = str(task_map[deps[0]].get("component", "")).strip()
            if dep_comp in CANONICAL_PORTS and src_port not in CANONICAL_PORTS[dep_comp]["outputs"]:
                errors.append(
                    f"Invalid output port '{src_port}' referenced from upstream task '{deps[0]}' ({dep_comp})."
                )
                actions.append(f"Select a valid output port from {CANONICAL_PORTS[dep_comp]['outputs']}.")
            if comp in CANONICAL_PORTS and tgt_port not in CANONICAL_PORTS[comp]["inputs"]:
                errors.append(f"Invalid input port '{tgt_port}' on task '{tid}' ({comp}).")
                actions.append(f"Select a valid input port from {CANONICAL_PORTS[comp]['inputs']}.")

    # 6. Explicit Branch Targets for Condition Nodes
    for t in tasks:
        tid = str(t.get("task_id") or "Unknown").strip()
        comp = str(t.get("component") or "").strip()
        if comp == "Condition":
            hints = {**(t.get("component_config_hints") or {}), **(t.get("config") or {})}
            branches = t.get("branch_conditions") or {}
            true_target = hints.get("true_target") or branches.get("true")
            false_target = hints.get("false_target") or branches.get("false")

            if true_target is not None or false_target is not None:
                if not true_target or not false_target:
                    errors.append(
                        f"Condition task '{tid}' has incomplete branch targets (both true_target and false_target are required)."
                    )
                    actions.append(
                        f"Specify valid task IDs for both 'true_target' and 'false_target' in Condition task '{tid}'."
                    )
                else:
                    for b_lbl, b_tgt in (("true_target", true_target), ("false_target", false_target)):
                        b_str = str(b_tgt).strip()
                        if b_str == tid:
                            errors.append(f"Condition task '{tid}' {b_lbl} cannot branch to itself.")
                            actions.append(f"Point {b_lbl} of '{tid}' to a downstream task ID.")
                        elif b_str not in all_task_ids:
                            errors.append(f"Condition task '{tid}' {b_lbl} '{b_tgt}' does not exist.")
                            actions.append(f"Point {b_lbl} of '{tid}' to an existing task ID.")
            else:
                downstream = [
                    other_t.get("task_id")
                    for other_t in tasks
                    if tid in [str(d).strip() for d in (other_t.get("dependencies") or [])]
                ]
                if len(downstream) < 1:
                    errors.append(
                        f"Condition task '{tid}' is missing explicit branch targets for true/false pathways."
                    )
                    actions.append(
                        f"Define downstream target tasks or explicit true_target and false_target for Condition task '{tid}'."
                    )

    # 7. Mandatory Human Approval Domination Across Output AND Protected External Operations
    constraints = requirements.get("constraints", []) if isinstance(requirements, dict) else []
    non_excl_constraints = [
        str(c) for c in constraints if not str(c).lower().startswith(("explicitly excluded", "explicitly prohibited"))
    ]
    constraints_positive = _strip_negated_clauses(" ".join(non_excl_constraints)).lower()
    explicit_approval_required = (
        context.get("require_human_approval") is True
        or bool(requirements.get("requires_approval"))
        or any(w in constraints_positive for w in ["approval", "human", "sign-off", "signoff", "manager", "review"])
        or any(str(t.get("component", "")).strip() == "Human Approval" for t in tasks)
    )

    if explicit_approval_required:
        approval_tasks = [t["task_id"] for t in tasks if str(t.get("component", "")).strip() == "Human Approval"]
        if not approval_tasks:
            errors.append(
                "Mandatory human approval is required by constraints, but no 'Human Approval' component exists in the workflow plan."
            )
            actions.append("Add a 'Human Approval' task to gate execution before protected actions and terminal delivery.")
        else:
            forward: Dict[str, List[str]] = {tid: [] for tid in all_task_ids}
            for tid, t in task_map.items():
                for dep in t.get("dependencies") or []:
                    dep_s = str(dep).strip()
                    if dep_s in forward:
                        forward[dep_s].append(tid)

            root_nodes = [tid for tid, t in task_map.items() if not t.get("dependencies")]
            output_nodes = [tid for tid, t in task_map.items() if str(t.get("component", "")).strip() == "Output"]
            protected_tool_nodes = [
                tid
                for tid, t in task_map.items()
                if str(t.get("component", "")).strip() == "Tool"
                and is_protected_external_tool(
                    str({**(t.get("component_config_hints") or {}), **(t.get("config") or {})}.get("toolName", ""))
                )
            ]
            sinks = list(dict.fromkeys(output_nodes + protected_tool_nodes))
            if not sinks:
                sinks = [tid for tid, children in forward.items() if not children]

            approval_set = set(approval_tasks)
            bypass_paths: List[List[str]] = []

            def find_paths(curr: str, target: str, current_path: List[str]):
                if curr == target:
                    if not any(node in approval_set for node in current_path):
                        bypass_paths.append(list(current_path))
                    return
                for nxt in forward.get(curr, []):
                    if nxt not in current_path:
                        current_path.append(nxt)
                        find_paths(nxt, target, current_path)
                        current_path.pop()

            for r in root_nodes:
                for sink in sinks:
                    if r != sink:
                        find_paths(r, sink, [r])

            if bypass_paths:
                first_bypass = bypass_paths[0]
                errors.append(
                    f"Approval bypass detected: execution path {' -> '.join(first_bypass)} reaches protected operation or Output without passing through Human Approval gate."
                )
                actions.append(
                    "Ensure mandatory Human Approval dominates every execution pathway leading to protected external tools and terminal Output."
                )

    # 8. Deterministic Constraint Preservation Check (if typed_constraints provided)
    typed_constraints = requirements.get("typed_constraints") or []
    if typed_constraints and tasks:
        out_tasks = [t for t in tasks if str(t.get("component", "")).strip() == "Output"]
        cond_tasks = [t for t in tasks if str(t.get("component", "")).strip() == "Condition"]
        llm_tasks = [t for t in tasks if str(t.get("component", "")).strip() == "LLM"]

        for tc in typed_constraints:
            ctype = tc.get("constraint_type")
            if ctype == "output_format" and tc.get("value") and out_tasks:
                expected_fmt = tc["value"]
                actual_fmts = [
                    ({**(ot.get("component_config_hints") or {}), **(ot.get("config") or {})}.get("outputFormat"))
                    for ot in out_tasks
                ]
                if actual_fmts and all(af is not None and af != expected_fmt for af in actual_fmts):
                    errors.append(
                        f"Constraint mismatch: required outputFormat '{expected_fmt}' not satisfied by Output node config ({actual_fmts})."
                    )
                    actions.append(f"Configure Output node outputFormat to '{expected_fmt}'.")
            elif ctype == "output_fields" and tc.get("values") and (llm_tasks or out_tasks):
                req_fields = tc["values"]
                configured_fields = set()
                for tk in llm_tasks + out_tasks:
                    cfg = {**(tk.get("component_config_hints") or {}), **(tk.get("config") or {})}
                    configured_fields.update(cfg.get("requiredFields") or [])
                if configured_fields and not all(rf in configured_fields for rf in req_fields):
                    missing = [rf for rf in req_fields if rf not in configured_fields]
                    errors.append(
                        f"Constraint mismatch: exact requested output fields missing from node configuration: {missing}."
                    )
                    actions.append(f"Include exact fields {req_fields} in LLM/Output node configuration.")
            elif ctype in ("numeric_threshold", "restriction") and tc.get("target_field") and tc.get("operator") and tc.get("value") is not None:
                tf = tc["target_field"]
                if tf == "excluded_capabilities":
                    excl_vals = set(tc.get("values") or (tc.get("value") if isinstance(tc.get("value"), list) else []))
                    cap_to_comp = {"llm": "LLM", "document_reader": "Document Reader", "human_approval": "Human Approval", "tools": "Tool"}
                    for cap_key, comp_label in cap_to_comp.items():
                        if cap_key in excl_vals and any(str(tk.get("component", "")).strip() == comp_label for tk in tasks):
                            errors.append(
                                f"Explicitly excluded capability '{comp_label}' cannot be included in the workflow plan."
                            )
                            actions.append(f"Remove forbidden '{comp_label}' task(s) from the execution plan.")
                elif tf != "contract_references":
                    has_matching_cond = any(
                        str({**(ct.get("component_config_hints") or {}), **(ct.get("config") or {})}.get("leftOperand", "")).lower() == str(tf).lower()
                        and {**(ct.get("component_config_hints") or {}), **(ct.get("config") or {})}.get("rightOperand") == tc["value"]
                        for ct in cond_tasks
                    )
                    if not cond_tasks or not has_matching_cond:
                        errors.append(
                            f"Missing executable Condition branch for constraint '{tf} {tc['operator']} {tc['value']}'."
                        )
                        actions.append(
                            f"Add a Condition task enforcing '{tf} {tc['operator']} {tc['value']}'."
                        )

    is_valid = len(errors) == 0
    return is_valid, errors, actions


# ---------------------------------------------------------------------------
# LangGraph Nodes Implementation (Nodes 1..7)
# ---------------------------------------------------------------------------
def requirement_input_node(state: RequirementAnalysisState) -> RequirementAnalysisState:
    """Node 1: Captures immutable original_text and normalizes clarification answers & context."""
    original_text = (state.get("original_text") or state.get("description") or "").strip()
    clarification_answers = state.get("clarification_answers") or {}
    context = state.get("context") or {}

    clean_answers = {
        str(k).strip(): str(v).strip()
        for k, v in clarification_answers.items()
        if str(v).strip()
    }

    return {
        "description": original_text,
        "original_text": original_text,
        "source_text_digest": compute_sha256(" ".join(original_text.split())),
        "clarification_answers": clean_answers,
        "clarification_fingerprint": compute_sha256(clean_answers),
        "context": context,
        "errors": [],
        "validation_notes": [],
        "validation_errors": [],
        "corrective_actions": [],
        "issues": [],
        "contradictions": [],
        "unsupported_capabilities": [],
    }


def requirement_analysis_node(state: RequirementAnalysisState) -> RequirementAnalysisState:
    """
    Node 2: Extracts structured requirements using Gemini (if available & valid)
    and merges deterministic exact constraints so fields/thresholds/approvals are never lost.
    """
    original_text = state.get("original_text") or state.get("description", "")
    clarification_answers = state.get("clarification_answers", {})
    context = state.get("context", {})
    registered_tools = get_registered_tools(context.get("registered_tools"))

    # Always run deterministic constraint extraction so exact fields, numbers, contradictions,
    # and unsupported capabilities are never discarded even if LLM responds loosely.
    det = _heuristic_requirement_analysis(original_text, clarification_answers, registered_tools=registered_tools)

    prompt = f"""
Analyze this natural-language agent requirement cleanly. Preserve exact field names, output format, numeric thresholds, and approval rules.
Original Description (immutable):
"{original_text}"

Clarification Answers:
{json.dumps(clarification_answers, indent=2)}

Registered M4 Tools Allowed: {registered_tools}

Respond ONLY in valid JSON with keys: project_objective, inputs, processing, outputs, tools, constraints, functional, non_functional.
"""
    system_instruction = (
        "You are the AgentForge AI Requirement Analysis Engine. Preserve exact ordered field names, numeric bounds, and approvals."
    )

    # Support mocked `call_gemini_json` in unit tests as well as full provenance transport
    if state.get("offline"):
        provider_res = GeminiProviderResult(
            success=False, ai_provider="deterministic_engine", provider="deterministic_engine",
            provider_outcome="deterministic_fallback", source_mode="deterministic_fallback",
            is_fallback=True, attempts=0,
        )
    elif call_gemini_json is not _default_call_gemini_json:
        mocked_data = call_gemini_json(
            prompt=prompt,
            system_instruction=system_instruction,
            temperature=0.2,
        )
        if mocked_data and isinstance(mocked_data, dict):
            provider_res = GeminiProviderResult(
                success=True,
                data=mocked_data,
                ai_provider="google-gemini",
                provider="google-gemini",
                model_used=getattr(settings, "GEMINI_DEFAULT_MODEL", "gemini-2.5-flash"),
                model=getattr(settings, "GEMINI_DEFAULT_MODEL", "gemini-2.5-flash"),
                provider_outcome="mocked",
                source_mode="mocked_provider",
                is_fallback=False,
            )
        else:
            provider_res = GeminiProviderResult(
                success=False,
                ai_provider="deterministic_engine",
                provider="deterministic_engine",
                provider_outcome="deterministic_fallback",
                source_mode="deterministic_fallback",
                is_fallback=True,
            )
    else:
        provider_res = call_gemini_json_with_provenance(
            prompt=prompt,
            system_instruction=system_instruction,
            temperature=0.2,
        )

    if provider_res.success and isinstance(provider_res.data, dict) and "project_objective" in provider_res.data:
        g = provider_res.data
        project_objective = g.get("project_objective", det["project_objective"])
        # Keep display tools from Gemini while normalizing executable M4 tool names cleanly
        raw_tools = g.get("tools") or det["tools"]
        exec_tools = list(det["tools"])
        for rt in raw_tools:
            rtl = str(rt).lower()
            if rtl in [t.lower() for t in registered_tools] and rt not in exec_tools:
                exec_tools.append(rt)
            elif any(k in rtl for k in ("api", "http", "webhook", "slack", "email", "erp")) and "http_request" in registered_tools:
                if "http_request" not in exec_tools:
                    exec_tools.append("http_request")
        requirements = {
            "inputs": g.get("inputs") or det["inputs"],
            "processing": g.get("processing") or det["processing"],
            "outputs": g.get("outputs") or det["outputs"],
            "tools": raw_tools,
            "executable_tools": exec_tools,
            "constraints": list(dict.fromkeys((g.get("constraints") or []) + det["constraints"])),
            "functional": g.get("functional") or det["functional"],
            "non_functional": g.get("non_functional") or det["non_functional"],
            "requirement_records": det.get("requirement_records", []),
            "typed_constraints": det.get("typed_constraints", []),
            "ordered_fields": det.get("ordered_fields", []),
            "contract_refs": det.get("contract_refs", []),
            "thresholds": det.get("thresholds", []),
            "output_format": det.get("output_format", "markdown"),
            "excluded_capabilities": det.get("excluded_capabilities", []),
            "is_echo": det.get("is_echo", False),
            "has_doc": det.get("has_doc", False),
            "requires_approval": det.get("requires_approval", False),
        }
        ai_provider = provider_res.ai_provider
        model_used = provider_res.model_used
        source_mode = provider_res.source_mode
        provider_outcome = provider_res.provider_outcome
        transport_timeout = provider_res.transport_timeout
    else:
        project_objective = det["project_objective"]
        requirements = {
            "inputs": det["inputs"],
            "processing": det["processing"],
            "outputs": det["outputs"],
            "tools": det["tools"],
            "constraints": det["constraints"],
            "functional": det["functional"],
            "non_functional": det["non_functional"],
            "requirement_records": det.get("requirement_records", []),
            "typed_constraints": det.get("typed_constraints", []),
            "ordered_fields": det.get("ordered_fields", []),
            "contract_refs": det.get("contract_refs", []),
            "thresholds": det.get("thresholds", []),
            "output_format": det.get("output_format", "markdown"),
            "excluded_capabilities": det.get("excluded_capabilities", []),
            "is_echo": det.get("is_echo", False),
            "has_doc": det.get("has_doc", False),
            "requires_approval": det.get("requires_approval", False),
        }
        ai_provider = "deterministic_engine"
        model_used = None
        source_mode = "deterministic_fallback"
        provider_outcome = provider_res.provider_outcome or "deterministic_fallback"
        transport_timeout = provider_res.transport_timeout

    return {
        "project_objective": project_objective,
        "requirements": requirements,
        "contradictions": det.get("contradictions", []),
        "unsupported_capabilities": det.get("unsupported_capabilities", []),
        "ai_provider": ai_provider,
        "model_used": model_used,
        "source_mode": source_mode,
        "provider_outcome": provider_outcome,
        "transport_timeout": transport_timeout,
    }


def task_decomposition_node(state: RequirementAnalysisState) -> RequirementAnalysisState:
    """Node 3: Decomposes requirements into ordered tasks preserving exact constraints."""
    objective = state.get("project_objective", "")
    requirements = state.get("requirements", {})
    original_text = state.get("original_text") or state.get("description", "")

    if state.get("tasks"):
        raw_tasks = state["tasks"]
    elif state.get("context", {}).get("tasks"):
        raw_tasks = state["context"]["tasks"]
    else:
        # When contradictions or unsupported capabilities exist, skip drafting deceptive ready tasks
        if state.get("contradictions") or state.get("unsupported_capabilities"):
            raw_tasks = []
        else:
            raw_tasks = _heuristic_task_decomposition(objective, requirements, original_text)

    return {"tasks": raw_tasks}


def component_selection_node(state: RequirementAnalysisState) -> RequirementAnalysisState:
    """
    Node 4: Strictly normalizes known aliases to the 7 canonical components.
    NEVER silently converts unknown component types into LLM.
    """
    tasks = state.get("tasks", [])
    selected_components_set: Set[str] = set()
    sanitized_tasks: List[Dict[str, Any]] = []

    normalization_map = {
        "input": "Input",
        "fileinput": "Input",
        "prompt": "Input",
        "user_input": "Input",
        "llm": "LLM",
        "ai": "LLM",
        "model": "LLM",
        "assistant": "LLM",
        "gemini": "LLM",
        "document reader": "Document Reader",
        "documentreader": "Document Reader",
        "document_reader": "Document Reader",
        "reader": "Document Reader",
        "pdf_reader": "Document Reader",
        "parser": "Document Reader",
        "tool": "Tool",
        "condition": "Condition",
        "branch": "Condition",
        "decision": "Condition",
        "human approval": "Human Approval",
        "humanapproval": "Human Approval",
        "human_approval": "Human Approval",
        "approval": "Human Approval",
        "review": "Human Approval",
        "output": "Output",
        "sink": "Output",
        "export": "Output",
    }

    for task in tasks:
        raw_comp = str(
            task.get("component") or task.get("component_type") or task.get("required_component") or ""
        ).strip()
        comp_lower = raw_comp.lower()

        matched_comp = normalization_map.get(comp_lower)
        if not matched_comp:
            for canonical in SUPPORTED_COMPONENTS_LIST:
                if canonical.lower() == comp_lower:
                    matched_comp = canonical
                    break

        if matched_comp:
            canonical_comp = matched_comp
            selected_components_set.add(canonical_comp)
        else:
            # Preserve unknown type cleanly so validation rejects it strictly
            canonical_comp = raw_comp or "UnknownComponent"

        sanitized_task = dict(task)
        sanitized_task["component"] = canonical_comp
        sanitized_task["component_type"] = canonical_comp
        sanitized_task["required_component"] = canonical_comp
        if not sanitized_task.get("description") and sanitized_task.get("task_description"):
            sanitized_task["description"] = sanitized_task["task_description"]
        sanitized_tasks.append(sanitized_task)

    required_components = [c for c in SUPPORTED_COMPONENTS_LIST if c in selected_components_set]
    return {
        "tasks": sanitized_tasks,
        "selected_components": required_components,
    }


def requirement_validation_node(state: RequirementAnalysisState) -> RequirementAnalysisState:
    """
    Node 5: Enforces clarification for contradictions, unsupported tools, or missing I/O,
    and executes strict workflow plan validation before allowing `ready`.
    """
    original_text = state.get("original_text") or state.get("description", "")
    clarification_answers = state.get("clarification_answers", {})
    requirements = state.get("requirements", {})
    context = state.get("context", {})
    tasks = state.get("tasks", [])
    contradictions = state.get("contradictions", [])
    unsupported_capabilities = state.get("unsupported_capabilities", [])
    registered_tools = get_registered_tools(context.get("registered_tools"))

    # Tier 1: Contradictions, unsupported capabilities, and missing input/output specifications
    clarification_questions = _detect_missing_and_clarifications(
        original_text,
        clarification_answers,
        extracted_requirements=requirements,
        contradictions=contradictions,
        unsupported_capabilities=unsupported_capabilities,
        registered_tools=registered_tools,
    )

    if clarification_questions and not context.get("tasks"):
        return {
            "is_valid": False,
            "status": "needs_clarification",
            "clarification_questions": clarification_questions,
            "validation_errors": contradictions + ([f"Unsupported capability: {', '.join(unsupported_capabilities)}"] if unsupported_capabilities else []),
            "corrective_actions": [q["question"] for q in clarification_questions],
            "confidence_score": 0.45 if contradictions or unsupported_capabilities else 0.55,
            "validation_notes": ["Requirements require clarification before a valid workflow plan can be constructed."],
        }

    # Tier 2: Strict Structural, Typed, Port, Tool, Branch, and Approval Validation (BRIEF-2-01)
    is_valid, validation_errors, corrective_actions = validate_workflow_plan(
        tasks=tasks,
        requirements=requirements,
        context=context,
    )

    if not is_valid:
        issues = [
            {
                "code": "PLAN_VALIDATION_ERROR",
                "severity": "error",
                "task_id": None,
                "message": err,
                "corrective_action": corrective_actions[i] if i < len(corrective_actions) else "Fix offending task configuration.",
            }
            for i, err in enumerate(validation_errors)
        ]
        return {
            "is_valid": False,
            "status": "invalid",
            "clarification_questions": [],
            "validation_errors": validation_errors,
            "corrective_actions": corrective_actions,
            "issues": issues,
            "confidence_score": 0.0,
            "validation_notes": validation_errors,
        }

    # If user explicitly supplied synthetic tasks and there are still missing clarifications
    if clarification_questions:
        return {
            "is_valid": False,
            "status": "needs_clarification",
            "clarification_questions": clarification_questions,
            "validation_errors": [],
            "corrective_actions": [],
            "confidence_score": 0.55,
            "validation_notes": ["Missing input or output specifications require clarification."],
        }

    required_approvals = [
        str(t.get("task_id"))
        for t in tasks
        if str(t.get("component", "")).strip() == "Human Approval"
    ]

    return {
        "is_valid": True,
        "status": "ready",
        "clarification_questions": [],
        "validation_errors": [],
        "corrective_actions": [],
        "issues": [],
        "required_approvals": required_approvals,
        "confidence_score": 0.95,
        "validation_notes": ["Requirements and workflow plan passed all strict typed, topological, and security checks."],
    }


def route_after_validation(state: RequirementAnalysisState) -> str:
    """Conditional routing edge: routes to planning ONLY if valid and status == 'ready'."""
    if state.get("is_valid", False) and state.get("status") == "ready":
        return "planning"
    return "output"


def planning_node(state: RequirementAnalysisState) -> RequirementAnalysisState:
    """
    Node 6: Finalizes execution ordering, Member 3 config/next_steps/connections,
    traceable acceptance criteria, edge cases, test scenarios, and canonical digests.
    """
    tasks = state.get("tasks", [])
    objective = state.get("project_objective", "Custom AI Agent Workflow")
    selected_components = state.get("selected_components", [])
    original_text = state.get("original_text") or state.get("description", "")
    requirements = state.get("requirements", {})
    clarification_answers = state.get("clarification_answers", {})

    ordered_tasks = []
    for idx, t in enumerate(tasks, start=1):
        task_item = dict(t)
        task_item["execution_order"] = idx
        ordered_tasks.append(task_item)

    enriched_tasks = _enrich_next_steps_and_branches(ordered_tasks)
    connections = _build_connections_from_tasks(enriched_tasks)

    architecture_summary = (
        f"Execution plan for '{objective}' with {len(enriched_tasks)} ordered steps "
        f"utilizing canonical components: {', '.join(selected_components)}."
    )

    acceptance_criteria, edge_cases, test_scenarios = _synthesize_traceable_criteria_and_tests(
        objective=objective,
        requirements=requirements,
        tasks=enriched_tasks,
        original_text=original_text,
    )
    assumptions = _heuristic_assumptions(objective, requirements)

    digests = compute_baseline_digests(
        original_text=original_text,
        clarification_answers=clarification_answers,
        requirements=requirements,
        acceptance_criteria=acceptance_criteria,
        edge_cases=edge_cases,
        test_scenarios=test_scenarios,
    )

    return {
        "tasks": enriched_tasks,
        "connections": connections,
        "architecture_summary": architecture_summary,
        "acceptance_criteria": state.get("acceptance_criteria") or acceptance_criteria,
        "edge_cases": state.get("edge_cases") or edge_cases,
        "test_scenarios": state.get("test_scenarios") or test_scenarios,
        "assumptions": state.get("assumptions") or assumptions,
        "baseline_id": digests["baseline_id"],
        "baseline_digest": digests["baseline_digest"],
        "source_text_digest": digests["source_text_digest"],
        "clarification_fingerprint": digests["clarification_fingerprint"],
        "plan_id": f"plan-{digests['baseline_digest'][:12]}",
        "status": "ready",
    }


def output_node(state: RequirementAnalysisState) -> RequirementAnalysisState:
    """
    Node 7: Packages the final versioned ExecutionPlanResponse envelope.
    Guarantees invalid or unclarified plans are NEVER marked as ready.
    """
    objective = state.get("project_objective", "Custom AI Agent Workflow")
    original_text = state.get("original_text") or state.get("description", "")
    status = state.get("status", "ready")
    validation_errors = state.get("validation_errors", [])
    corrective_actions = state.get("corrective_actions", [])

    if validation_errors and status != "needs_clarification":
        status = "invalid"
        is_valid = False
        confidence_score = 0.0
    elif status == "invalid":
        is_valid = False
        confidence_score = 0.0
    elif status == "needs_clarification":
        is_valid = False
        confidence_score = state.get("confidence_score", 0.5)
    else:
        status = "ready"
        is_valid = True
        confidence_score = state.get("confidence_score", 0.95)

    req_dict = state.get("requirements", {})
    requirements = RequirementsBreakdown(
        inputs=req_dict.get("inputs", []),
        processing=req_dict.get("processing", []),
        outputs=req_dict.get("outputs", []),
        expected_outputs=req_dict.get("outputs", []),
        tools=req_dict.get("tools", []),
        constraints=req_dict.get("constraints", []),
        functional=req_dict.get("functional", []),
        non_functional=req_dict.get("non_functional", []),
        requirement_records=req_dict.get("requirement_records", []),
        typed_constraints=req_dict.get("typed_constraints", []),
    )

    # Strictly clear executable tasks, connections, and components whenever status != "ready" or not is_valid
    # so Member 3 never generates graphs from needs_clarification, contradictory, or invalid plans (Defect C/D).
    tasks_out: List[TaskDecompositionItem] = []
    if status == "ready" and is_valid:
        for t in state.get("tasks", []):
            try:
                tasks_out.append(TaskDecompositionItem(**t))
            except Exception as e:
                logger.warning(f"Failed to validate task item {t}: {e}")

    connections_out = (
        [WorkflowConnectionSpec(**c) for c in state.get("connections", [])]
        if (status == "ready" and is_valid)
        else []
    )
    issues_out = [
        ValidationIssueSpec(**iss) for iss in state.get("issues", [])
    ]

    clarification_questions = [
        ClarificationQuestion(**q) for q in state.get("clarification_questions", [])
    ]

    acceptance_criteria_out = [AcceptanceCriterion(**ac) for ac in state.get("acceptance_criteria", [])]
    edge_cases_out = [EdgeCaseScenario(**ec) for ec in state.get("edge_cases", [])]
    test_scenarios_out = [TestScenario(**ts) for ts in state.get("test_scenarios", [])]

    selected_comps = state.get("selected_components", [])
    valid_comps: List[str] = (
        [c for c in selected_comps if c in SUPPORTED_COMPONENTS_LIST]
        if (status == "ready" and is_valid)
        else []
    )
    required_approvals_out = (
        list(state.get("required_approvals", []))
        if (status == "ready" and is_valid)
        else []
    )

    # Always compute canonical baseline digests from serialized Pydantic models
    # so returned baseline_id/digest match RequirementBaselineService.save_immutable_baseline() bit-for-bit.
    digests = compute_baseline_digests(
        original_text=original_text,
        clarification_answers=state.get("clarification_answers", {}),
        requirements=requirements.model_dump(),
        acceptance_criteria=[ac.model_dump() for ac in acceptance_criteria_out],
        edge_cases=[ec.model_dump() for ec in edge_cases_out],
        test_scenarios=[ts.model_dump() for ts in test_scenarios_out],
    )
    baseline_id = digests["baseline_id"]
    baseline_digest = digests["baseline_digest"]
    source_text_digest = digests["source_text_digest"]
    clarification_fp = digests["clarification_fingerprint"]

    final_response = ExecutionPlanResponse(
        schema_version="1.1.0",
        contract_version="1.1.0",
        plan_id=state.get("plan_id") or f"plan-{baseline_digest[:12]}",
        baseline_id=baseline_id,
        baseline_digest=baseline_digest,
        name=objective[:100] if objective else "Synthesized Agent Workflow",
        description=state.get("architecture_summary") or objective,
        goal=objective,
        version="1.0.0",
        project_objective=objective,
        original_text=original_text,
        source_text_digest=source_text_digest,
        clarification_fingerprint=clarification_fp,
        clarification_answers=state.get("clarification_answers", {}),
        status=status,
        plan_state=status,
        is_valid=is_valid,
        validation_errors=validation_errors,
        corrective_actions=corrective_actions,
        issues=issues_out,
        contradictions=state.get("contradictions", []),
        unsupported_capabilities=state.get("unsupported_capabilities", []),
        required_approvals=required_approvals_out,
        requirements=requirements,
        tasks=tasks_out,
        steps=tasks_out,
        execution_plan=tasks_out,
        connections=connections_out,
        required_components=valid_comps,
        components=valid_comps,
        clarification_questions=clarification_questions,
        acceptance_criteria=acceptance_criteria_out,
        edge_cases=edge_cases_out,
        test_scenarios=test_scenarios_out,
        assumptions=state.get("assumptions", []),
        confidence_score=confidence_score,
        architecture_summary=state.get("architecture_summary"),
        ai_provider=state.get("ai_provider", "deterministic_engine"),
        provider=state.get("ai_provider", "deterministic_engine"),
        model_used=state.get("model_used"),
        model=state.get("model_used"),
        source_mode=state.get("source_mode", "deterministic_fallback"),
        provider_outcome=state.get("provider_outcome", "deterministic_fallback"),
        transport_timeout=state.get("transport_timeout"),
    )

    return {"final_plan": final_response.model_dump()}


# ---------------------------------------------------------------------------
# Compatibility shim for legacy patches to `call_gemini_json` in tests
# ---------------------------------------------------------------------------
def _default_call_gemini_json(*args, **kwargs):
    """Compatibility wrapper allowing existing test patches on `call_gemini_json`."""
    res = call_gemini_json_with_provenance(*args, **kwargs)
    return res.data if res.success else None


call_gemini_json = _default_call_gemini_json


# ---------------------------------------------------------------------------
# LangGraph Workflow Construction
# ---------------------------------------------------------------------------
def build_requirement_analysis_graph():
    """Builds and compiles the 7-node LangGraph StateGraph with conditional routing."""
    workflow = StateGraph(RequirementAnalysisState)

    workflow.add_node("requirement_input", requirement_input_node)
    workflow.add_node("requirement_analysis", requirement_analysis_node)
    workflow.add_node("task_decomposition", task_decomposition_node)
    workflow.add_node("component_selection", component_selection_node)
    workflow.add_node("requirement_validation", requirement_validation_node)
    workflow.add_node("planning", planning_node)
    workflow.add_node("output", output_node)

    workflow.add_edge(START, "requirement_input")
    workflow.add_edge("requirement_input", "requirement_analysis")
    workflow.add_edge("requirement_analysis", "task_decomposition")
    workflow.add_edge("task_decomposition", "component_selection")
    workflow.add_edge("component_selection", "requirement_validation")

    workflow.add_conditional_edges(
        "requirement_validation",
        route_after_validation,
        {
            "planning": "planning",
            "output": "output",
        },
    )

    workflow.add_edge("planning", "output")
    workflow.add_edge("output", END)

    return workflow.compile()


requirement_graph = build_requirement_analysis_graph()


class RequirementAnalysisService:
    """Service wrapping the LangGraph AI Planning Workflow for Member 2."""

    def __init__(self):
        self.graph = requirement_graph

    def validate_plan(
        self,
        tasks: List[Dict[str, Any]],
        requirements: Optional[Dict[str, Any]] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> Tuple[bool, List[str], List[str]]:
        """Directly validates a workflow plan draft."""
        return validate_workflow_plan(tasks, requirements or {}, context or {})

    def analyze_requirements(
        self,
        description: str,
        clarification_answers: Optional[Dict[str, str]] = None,
        context: Optional[Dict[str, Any]] = None,
        *,
        offline: bool = False,
    ) -> ExecutionPlanResponse:
        """Executes the 7-node LangGraph AI requirement analysis workflow."""
        initial_context = context or {}
        initial_state: RequirementAnalysisState = {
            "description": description,
            "original_text": description,
            "clarification_answers": clarification_answers or {},
            "context": initial_context,
            "offline": offline,
        }
        if "tasks" in initial_context:
            initial_state["tasks"] = initial_context["tasks"]

        result = self.graph.invoke(initial_state)
        final_dict = result.get("final_plan") or {}
        return ExecutionPlanResponse(**final_dict)

from typing import Any, Dict, List, Optional, Set, Tuple

from app.schemas.testing import (
    ExpectedOutcome,
    StructuredAcceptanceCriterionInput,
    StructuredEdgeCaseInput,
    StructuredRequirementsInput,
    StructuredTestScenarioInput,
    TestCaseSchema,
    TestCategory,
    TypedOutputAssertion,
)
from app.services.validation.node_catalog import get_node_definition
from app.services.validation.workflow_validator import (
    _extract_node_config,
    _extract_node_label,
    _extract_node_type,
)


class StructuredRequirementError(ValueError):
    """Raised when structured requirement input contains malformed or duplicate identifiers."""


def _normalize_input_type(raw_input_type: Any) -> str:
    """Normalize Input node inputType to canonical values: text, json, or file_url."""
    if not isinstance(raw_input_type, str) or not raw_input_type.strip():
        return "text"
    val = raw_input_type.strip().lower()
    if val in ("text", "json", "file_url"):
        return val
    if "file" in val or "pdf" in val or "doc" in val or "url" in val:
        return "file_url"
    if "json" in val or "object" in val or "struct" in val:
        return "json"
    return "text"


class TestCaseGenerator:
    """Generates deterministic Normal, Invalid, and Edge test cases for validated workflows."""

    def generate(
        self,
        nodes: List[Dict[str, Any]],
        edges: List[Dict[str, Any]],
        requirement: Optional[str] = None,
        workflow_name: str = "Workflow",
        categories: Optional[List[TestCategory]] = None,
        structured_requirements: Optional[StructuredRequirementsInput] = None,
    ) -> Tuple[List[TestCaseSchema], str, str, bool]:
        """Generate test cases (4-tuple backward-compatible signature)."""
        meta = self.generate_detailed(
            nodes=nodes,
            edges=edges,
            requirement=requirement,
            workflow_name=workflow_name,
            categories=categories,
            structured_requirements=structured_requirements,
        )
        return (
            meta["test_cases"],
            meta["requirement_used"],
            meta["input_type_detected"],
            meta["input_required"],
        )

    def generate_detailed(
        self,
        nodes: List[Dict[str, Any]],
        edges: List[Dict[str, Any]],
        requirement: Optional[str] = None,
        workflow_name: str = "Workflow",
        categories: Optional[List[TestCategory]] = None,
        structured_requirements: Optional[StructuredRequirementsInput] = None,
    ) -> Dict[str, Any]:
        """Generate test cases from structured requirements or heuristic fallback with full metadata."""
        selected_categories: Set[TestCategory] = (
            set(categories) if categories else {"normal", "invalid", "edge", "boundary", "conditional", "approval"}
        )

        input_node = self._find_input_node(nodes)
        input_config = _extract_node_config(input_node) if input_node else {}
        input_type = _normalize_input_type(input_config.get("inputType"))
        input_required = bool(input_config.get("required", True))
        input_field = str(input_config.get("inputField") or "input")

        downstream_types = self._collect_downstream_types(nodes)
        condition_nodes = [n for n in nodes if _extract_node_type(n) == "Condition"]
        doc_reader_nodes = [n for n in nodes if _extract_node_type(n) == "Document Reader"]
        approval_nodes = [n for n in nodes if _extract_node_type(n) == "Human Approval"]
        output_nodes = [n for n in nodes if _extract_node_type(n) == "Output"]

        output_format = "markdown"
        if output_nodes:
            out_cfg = _extract_node_config(output_nodes[0])
            output_format = str(out_cfg.get("outputFormat") or out_cfg.get("format") or "markdown")

        if structured_requirements is not None:
            effective_req = (
                requirement.strip()
                if isinstance(requirement, str) and requirement.strip()
                else (
                    structured_requirements.project_objective.strip()
                    if structured_requirements.project_objective
                    else self._resolve_requirement(
                        requirement=None,
                        workflow_name=workflow_name,
                        input_type=input_type,
                        downstream_types=downstream_types,
                    )
                )
            )
            (
                cases,
                covered_ids,
                partial_ids,
                unverifiable_ids,
                ambiguous_refs,
                unknown_refs,
                ref_warnings,
            ) = self._generate_from_structured_requirements(
                structured=structured_requirements,
                selected_categories=selected_categories,
                input_type=input_type,
                input_field=input_field,
                condition_nodes=condition_nodes,
                approval_nodes=approval_nodes,
            )
            return {
                "test_cases": cases,
                "requirement_used": effective_req,
                "input_type_detected": input_type,
                "input_required": input_required,
                "requirement_source": "caller_provided_structured",
                "criterion_ids_covered": covered_ids,
                "partially_verifiable_criterion_ids": partial_ids,
                "unverifiable_criterion_ids": unverifiable_ids,
                "ambiguous_reference_ids": ambiguous_refs,
                "unknown_reference_ids": unknown_refs,
                "reference_warnings": ref_warnings,
            }

        requirement_used = self._resolve_requirement(
            requirement=requirement,
            workflow_name=workflow_name,
            input_type=input_type,
            downstream_types=downstream_types,
        )

        test_cases: List[TestCaseSchema] = []

        if "normal" in selected_categories:
            test_cases.extend(
                self._generate_normal_cases(
                    input_type=input_type,
                    input_required=input_required,
                    input_field=input_field,
                    requirement_used=requirement_used,
                    downstream_types=downstream_types,
                    doc_reader_nodes=doc_reader_nodes,
                    condition_nodes=condition_nodes,
                    output_format=output_format,
                )
            )

        if "invalid" in selected_categories:
            test_cases.extend(
                self._generate_invalid_cases(
                    input_type=input_type,
                    input_required=input_required,
                    input_field=input_field,
                )
            )

        if "edge" in selected_categories:
            test_cases.extend(
                self._generate_edge_cases(
                    input_type=input_type,
                    input_required=input_required,
                    input_field=input_field,
                    condition_nodes=condition_nodes,
                    doc_reader_nodes=doc_reader_nodes,
                )
            )

        if "boundary" in selected_categories:
            test_cases.extend(
                self._generate_boundary_cases(
                    input_type=input_type,
                    input_field=input_field,
                    condition_nodes=condition_nodes,
                )
            )

        if "conditional" in selected_categories:
            test_cases.extend(
                self._generate_conditional_cases(
                    input_type=input_type,
                    input_field=input_field,
                    condition_nodes=condition_nodes,
                )
            )

        if "approval" in selected_categories:
            test_cases.extend(
                self._generate_approval_cases(
                    input_type=input_type,
                    input_field=input_field,
                    approval_nodes=approval_nodes,
                )
            )

        # Heuristic prose is useful for case coverage but must not masquerade as
        # deterministic proof.  Only graph-supported input rejection and the
        # explicit conditional/approval helpers below create typed expectations.
        test_cases = [self._constrain_heuristic_case(case) for case in test_cases]

        return {
            "test_cases": test_cases,
            "requirement_used": requirement_used,
            "input_type_detected": input_type,
            "input_required": input_required,
            "requirement_source": "heuristic_fallback",
            "criterion_ids_covered": [],
            "partially_verifiable_criterion_ids": [],
            "unverifiable_criterion_ids": [],
            "ambiguous_reference_ids": [],
            "unknown_reference_ids": [],
            "reference_warnings": [],
        }

    def _find_input_node(self, nodes: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        for node in nodes:
            if _extract_node_type(node) == "Input":
                return node
        return None

    def _collect_downstream_types(self, nodes: List[Dict[str, Any]]) -> List[str]:
        seen: List[str] = []
        for node in nodes:
            ntype = _extract_node_type(node)
            if ntype and ntype not in seen:
                seen.append(ntype)
        return seen

    def _resolve_requirement(
        self,
        requirement: Optional[str],
        workflow_name: str,
        input_type: str,
        downstream_types: List[str],
    ) -> str:
        if isinstance(requirement, str) and requirement.strip():
            return requirement.strip()
        pipeline = " -> ".join(downstream_types) if downstream_types else "Input -> Output"
        return (
            f"Inferred requirement for '{workflow_name}': Accept '{input_type}' input "
            f"and process through pipeline ({pipeline})."
        )

    def _generate_normal_cases(
        self,
        input_type: str,
        input_required: bool,
        input_field: str,
        requirement_used: str,
        downstream_types: List[str],
        doc_reader_nodes: List[Dict[str, Any]],
        condition_nodes: List[Dict[str, Any]],
        output_format: str,
    ) -> List[TestCaseSchema]:
        cases: List[TestCaseSchema] = []
        has_approval = "Human Approval" in downstream_types
        approval_note = " Pauses at Human Approval gate for sign-off." if has_approval else ""

        if input_type == "text":
            cases.append(
                TestCaseSchema(
                    test_case_id="tc-normal-1",
                    name="Valid Standard Text Input",
                    description=(
                        f"Verifies normal end-to-end execution with valid text matching requirement: "
                        f"{requirement_used[:120]}"
                    ),
                    category="normal",
                    sample_input={
                        input_field: (
                            f"Sample request aligned with workflow requirement: {requirement_used[:160]}"
                        )
                    },
                    expected_behavior=(
                        f"Workflow processes text input successfully through {len(downstream_types)} "
                        f"component stage(s) and produces '{output_format}' output.{approval_note}"
                    ),
                    status="NOT_RUN",
                )
            )
        elif input_type == "json":
            cases.append(
                TestCaseSchema(
                    test_case_id="tc-normal-1",
                    name="Valid Structured JSON Input",
                    description="Verifies normal execution with a well-formed JSON object payload.",
                    category="normal",
                    sample_input={
                        input_field: {
                            "query": requirement_used[:120],
                            "priority": "normal",
                            "metadata": {"source": "automated_test"},
                        }
                    },
                    expected_behavior=(
                        f"Workflow parses structured JSON input and returns valid '{output_format}' output."
                        f"{approval_note}"
                    ),
                    status="NOT_RUN",
                )
            )
        elif input_type == "file_url":
            doc_def = get_node_definition("Document Reader") or {}
            supported_exts = doc_def.get("defaultConfig", {}).get(
                "supportedExtensions", [".pdf", ".txt", ".md", ".docx"]
            )
            ext = supported_exts[0] if supported_exts else ".pdf"
            cases.append(
                TestCaseSchema(
                    test_case_id="tc-normal-1",
                    name=f"Valid Document URL Input ({ext})",
                    description=f"Verifies normal execution with a valid {ext} document reference.",
                    category="normal",
                    sample_input={
                        input_field: f"https://example.com/documents/sample_input{ext}",
                        "mime_type": "application/pdf" if ext == ".pdf" else "text/plain",
                    },
                    expected_behavior=(
                        f"Workflow ingests the {ext} document, processes content, and delivers "
                        f"'{output_format}' output.{approval_note}"
                    ),
                    status="NOT_RUN",
                )
            )

        if not input_required:
            cases.append(
                TestCaseSchema(
                    test_case_id="tc-normal-2",
                    name="Optional Input Omitted",
                    description="Verifies workflow handles omitted input gracefully when required=False.",
                    category="normal",
                    sample_input={},
                    expected_behavior=(
                        "Workflow proceeds using default Input configuration without raising a missing-input error."
                    ),
                    status="NOT_RUN",
                )
            )

        if condition_nodes:
            cond_cfg = _extract_node_config(condition_nodes[0])
            cond_label = _extract_node_label(condition_nodes[0])
            left_op = cond_cfg.get("leftOperand") or cond_cfg.get("fieldToCheck") or "status"
            right_op = cond_cfg.get("rightOperand") or cond_cfg.get("targetValue") or "success"
            cases.append(
                TestCaseSchema(
                    test_case_id=f"tc-normal-{len(cases) + 1}",
                    name=f"Condition True-Branch Match ({cond_label})",
                    description=f"Verifies normal routing when '{left_op}' satisfies target '{right_op}'.",
                    category="normal",
                    sample_input={
                        input_field: (
                            {str(left_op): right_op}
                            if input_type == "json"
                            else f"Input expected to satisfy {left_op}={right_op}"
                        )
                    },
                    expected_behavior=f"Condition node '{cond_label}' evaluates to true branch and completes.",
                    status="NOT_RUN",
                )
            )

        return cases

    def _generate_invalid_cases(
        self,
        input_type: str,
        input_required: bool,
        input_field: str,
    ) -> List[TestCaseSchema]:
        cases: List[TestCaseSchema] = []

        if input_required:
            empty_val: Any = {} if input_type == "json" else ""
            cases.append(
                TestCaseSchema(
                    test_case_id=f"tc-invalid-{len(cases) + 1}",
                    name="Empty Required Input",
                    description="Verifies that an empty input is rejected when Input node has required=True.",
                    category="invalid",
                    sample_input={input_field: empty_val},
                    expected_behavior="Workflow rejects empty required input with a clear validation error.",
                    status="NOT_RUN",
                )
            )

        cases.append(
            TestCaseSchema(
                test_case_id=f"tc-invalid-{len(cases) + 1}",
                name="Null Input Value",
                description="Verifies safe error handling when input value is null/None.",
                category="invalid",
                sample_input={input_field: None},
                expected_behavior="Workflow rejects or safely handles null input without unhandled exceptions.",
                status="NOT_RUN",
            )
        )

        if input_type == "text":
            cases.append(
                TestCaseSchema(
                    test_case_id=f"tc-invalid-{len(cases) + 1}",
                    name="Incorrect Data Type (Numeric Instead of Text)",
                    description="Verifies type validation when a number is supplied instead of text.",
                    category="invalid",
                    sample_input={input_field: 987654321},
                    expected_behavior="Workflow rejects non-string input or reports an input type mismatch error.",
                    status="NOT_RUN",
                )
            )
        elif input_type == "json":
            cases.append(
                TestCaseSchema(
                    test_case_id=f"tc-invalid-{len(cases) + 1}",
                    name="Malformed JSON String Instead of Object",
                    description="Verifies error handling when malformed JSON text is passed instead of a JSON object.",
                    category="invalid",
                    sample_input={input_field: "{invalid_json: [1, 2,"},
                    expected_behavior="Workflow rejects malformed JSON payload with a structured parse/validation error.",
                    status="NOT_RUN",
                )
            )
        elif input_type == "file_url":
            cases.append(
                TestCaseSchema(
                    test_case_id=f"tc-invalid-{len(cases) + 1}",
                    name="Invalid / Non-URL File Reference",
                    description="Verifies rejection of a malformed file URL or unsupported protocol.",
                    category="invalid",
                    sample_input={input_field: "not_a_valid_url_or_path"},
                    expected_behavior="Workflow rejects invalid file URL and reports an ingestion error.",
                    status="NOT_RUN",
                )
            )

        return cases

    def _generate_edge_cases(
        self,
        input_type: str,
        input_required: bool,
        input_field: str,
        condition_nodes: List[Dict[str, Any]],
        doc_reader_nodes: List[Dict[str, Any]],
    ) -> List[TestCaseSchema]:
        cases: List[TestCaseSchema] = []

        if input_type == "text":
            cases.append(
                TestCaseSchema(
                    test_case_id="tc-edge-1",
                    name="Very Short Single-Character Input",
                    description="Tests minimum non-empty text boundary (1 character).",
                    category="edge",
                    sample_input={input_field: "a"},
                    expected_behavior="Workflow handles minimal text gracefully without crashing.",
                    status="NOT_RUN",
                )
            )
            cases.append(
                TestCaseSchema(
                    test_case_id="tc-edge-2",
                    name="Very Long Text Payload",
                    description="Tests handling of a large 5,000-character text payload.",
                    category="edge",
                    sample_input={input_field: "Long workflow input segment. " * 175},
                    expected_behavior="Workflow processes or chunks large text within timeout without truncation errors.",
                    status="NOT_RUN",
                )
            )
            cases.append(
                TestCaseSchema(
                    test_case_id="tc-edge-3",
                    name="Special & Unicode Characters",
                    description="Tests resilience against punctuation, symbols, and multi-byte Unicode/emoji text.",
                    category="edge",
                    sample_input={
                        input_field: "Résumé — 日本語テスト 🚀 <script> & symbols: !@#$%^&*()"
                    },
                    expected_behavior="Workflow preserves UTF-8 encoding and escapes special characters safely.",
                    status="NOT_RUN",
                )
            )
        elif input_type == "json":
            cases.append(
                TestCaseSchema(
                    test_case_id="tc-edge-1",
                    name="Deeply Nested JSON with Unicode Values",
                    description="Tests nested JSON structure with special characters and boundary numeric values.",
                    category="edge",
                    sample_input={
                        input_field: {
                            "level1": {"level2": {"score": 0, "max_val": 999999999}},
                            "unicode_note": "Résumé — 日本語テスト 🚀",
                        }
                    },
                    expected_behavior="Workflow traverses nested JSON keys and preserves Unicode values safely.",
                    status="NOT_RUN",
                )
            )
            if not input_required:
                cases.append(
                    TestCaseSchema(
                        test_case_id="tc-edge-2",
                        name="Empty JSON Object (Optional Input)",
                        description="Tests boundary empty JSON object `{}` when input is optional.",
                        category="edge",
                        sample_input={input_field: {}},
                        expected_behavior="Workflow handles empty JSON object using defaults without failing.",
                        status="NOT_RUN",
                    )
                )
        elif input_type == "file_url":
            cases.append(
                TestCaseSchema(
                    test_case_id="tc-edge-1",
                    name="URL with Query Params & Encoded Characters",
                    description="Tests document URL containing query strings and percent-encoded spaces.",
                    category="edge",
                    sample_input={
                        input_field: "https://example.com/files/sample%20report%20v2.pdf?download=1&token=abc"
                    },
                    expected_behavior="Workflow parses encoded URL query parameters and locates the document.",
                    status="NOT_RUN",
                )
            )
            if doc_reader_nodes:
                cases.append(
                    TestCaseSchema(
                        test_case_id="tc-edge-2",
                        name="Large Document Boundary (Chunking Stress)",
                        description="Tests Document Reader chunking behavior on a large multi-page document URL.",
                        category="edge",
                        sample_input={
                            input_field: "https://example.com/files/large_100page_document.pdf"
                        },
                        expected_behavior="Document Reader chunks content according to chunkSize and chunkOverlap.",
                        status="NOT_RUN",
                    )
                )

        if condition_nodes:
            cond_cfg = _extract_node_config(condition_nodes[0])
            cond_label = _extract_node_label(condition_nodes[0])
            right_op = cond_cfg.get("rightOperand") or cond_cfg.get("targetValue") or "0"
            cases.append(
                TestCaseSchema(
                    test_case_id=f"tc-edge-{len(cases) + 1}",
                    name=f"Condition Boundary Value ({cond_label})",
                    description=f"Tests exact boundary threshold '{right_op}' on Condition node '{cond_label}'.",
                    category="edge",
                    sample_input={
                        input_field: (
                            {"boundary_value": right_op}
                            if input_type == "json"
                            else f"Boundary test value: {right_op}"
                        )
                    },
                    expected_behavior=f"Condition node '{cond_label}' deterministically routes boundary value.",
                    status="NOT_RUN",
                )
            )

        return cases

    @staticmethod
    def _constrain_heuristic_case(case: TestCaseSchema) -> TestCaseSchema:
        """Mark unsupported heuristic expectations as non-deterministic.

        Required Input configuration is structural evidence that malformed input
        should be safely rejected, so invalid generated cases receive that typed
        expectation.  A successful run alone cannot prove any other prose
        expectation, including a normal or edge case's claimed output quality.
        """
        if case.typed_assertions:
            return case
        if case.category == "invalid":
            return case.model_copy(
                update={
                    "expected_outcome": "SAFE_REJECTION",
                    "typed_assertions": [
                        TypedOutputAssertion(
                            assertion_type="safe_rejection",
                            expected_value="SAFE_REJECTION",
                        )
                    ],
                    "deterministic_verifiable": True,
                    "verification_limitation": None,
                }
            )
        return case.model_copy(
            update={
                "expected_outcome": "UNVERIFIABLE_SEMANTIC",
                "deterministic_verifiable": False,
                "verification_limitation": (
                    "This heuristic case has no graph- or requirement-supplied typed assertion; "
                    "execution status alone cannot verify its expected behavior."
                ),
            }
        )

    def _generate_boundary_cases(
        self,
        input_type: str,
        input_field: str,
        condition_nodes: List[Dict[str, Any]],
    ) -> List[TestCaseSchema]:
        """Generate a stable boundary definition without inventing an output assertion."""
        if condition_nodes:
            config = _extract_node_config(condition_nodes[0])
            left = str(config.get("leftOperand") or config.get("fieldToCheck") or "value")
            boundary = config.get("rightOperand") or config.get("targetValue")
            if boundary is not None:
                sample = (
                    {input_field: {left: boundary}}
                    if input_type == "json"
                    else {input_field: f"Boundary value: {boundary}"}
                )
                description = f"Tests the configured condition boundary value '{boundary}'."
            else:
                sample = {input_field: "x" * 1024}
                description = "Tests a bounded long-input value when the condition has no configured threshold."
        elif input_type == "json":
            sample = {input_field: {"boundary": 0}}
            description = "Tests a minimal structured boundary payload."
        elif input_type == "file_url":
            sample = {input_field: "https://example.com/files/boundary.pdf?size=0"}
            description = "Tests a boundary document reference without asserting provider output."
        else:
            sample = {input_field: "x" * 1024}
            description = "Tests a bounded long-text input without inventing a semantic output assertion."

        return [
            TestCaseSchema(
                test_case_id="tc-boundary-1",
                name="Boundary Input Definition",
                description=description,
                category="boundary",
                sample_input=sample,
                expected_behavior="Observe configured boundary handling; no exact output is inferred.",
                status="NOT_RUN",
            )
        ]

    def _generate_conditional_cases(
        self,
        input_type: str,
        input_field: str,
        condition_nodes: List[Dict[str, Any]],
    ) -> List[TestCaseSchema]:
        """Generate conditional cases; assert a branch only for an unambiguous JSON equality rule."""
        if not condition_nodes:
            return []
        config = _extract_node_config(condition_nodes[0])
        label = _extract_node_label(condition_nodes[0])
        left = config.get("leftOperand") or config.get("fieldToCheck")
        right = config.get("rightOperand") or config.get("targetValue")
        operator = str(config.get("operator") or "equals").strip().lower()
        can_assert_true_branch = (
            input_type == "json"
            and isinstance(left, str)
            and bool(left.strip())
            and right is not None
            and operator in {"equals", "equal", "==", "eq"}
        )
        assertions: List[TypedOutputAssertion] = []
        if can_assert_true_branch:
            assertions = [
                TypedOutputAssertion(assertion_type="execution_status", expected_value="SUCCESS"),
                TypedOutputAssertion(assertion_type="conditional_branch", expected_branch="true"),
            ]
            sample = {input_field: {left: right}}
            limitation = None
        else:
            sample = {input_field: f"Input for condition '{label}'"}
            limitation = (
                "The graph does not provide an unambiguous JSON equality input/branch mapping; "
                "no typed branch assertion was inferred."
            )
        return [
            TestCaseSchema(
                test_case_id="tc-conditional-1",
                name=f"Conditional Branch Definition ({label})",
                description=f"Covers configured branch behavior for condition node '{label}'.",
                category="conditional",
                sample_input=sample,
                expected_behavior="Follow the configured condition branch.",
                status="NOT_RUN",
                expected_outcome="SUCCESS" if assertions else "UNVERIFIABLE_SEMANTIC",
                typed_assertions=assertions,
                deterministic_verifiable=bool(assertions),
                verification_limitation=limitation,
            )
        ]

    def _generate_approval_cases(
        self,
        input_type: str,
        input_field: str,
        approval_nodes: List[Dict[str, Any]],
    ) -> List[TestCaseSchema]:
        """Generate a typed approval-paused definition when the graph has an approval gate."""
        if not approval_nodes:
            return []
        label = _extract_node_label(approval_nodes[0])
        sample: Dict[str, Any] = (
            {input_field: {"approval": "requested"}}
            if input_type == "json"
            else {input_field: "Request requiring human approval."}
        )
        return [
            TestCaseSchema(
                test_case_id="tc-approval-1",
                name=f"Human Approval Pause ({label})",
                description=f"Verifies that the graph reaches Human Approval node '{label}' and pauses.",
                category="approval",
                sample_input=sample,
                expected_behavior="Execution pauses awaiting a human approval decision.",
                status="NOT_RUN",
                expected_outcome="WAITING_FOR_APPROVAL",
                typed_assertions=[
                    TypedOutputAssertion(
                        assertion_type="approval_state",
                        expected_approval_state="WAITING_FOR_APPROVAL",
                    )
                ],
                deterministic_verifiable=True,
            )
        ]

    def _generate_from_structured_requirements(
        self,
        structured: StructuredRequirementsInput,
        selected_categories: Set[TestCategory],
        input_type: str,
        input_field: str,
        condition_nodes: List[Dict[str, Any]],
        approval_nodes: List[Dict[str, Any]],
    ) -> Tuple[
        List[TestCaseSchema],
        List[str],
        List[str],
        List[str],
        List[str],
        List[str],
        List[str],
    ]:
        """Ingest Member 2 structured criteria, test scenarios, and edge cases into traceable test cases."""
        seen_criterion_ids: Set[str] = set()
        criteria_by_id: Dict[str, StructuredAcceptanceCriterionInput] = {}
        criteria_by_req_id: Dict[str, List[StructuredAcceptanceCriterionInput]] = {}

        for ac in structured.acceptance_criteria:
            cid = ac.id.strip() if isinstance(ac.id, str) else ""
            if not cid:
                raise StructuredRequirementError("AcceptanceCriterion contains an empty or malformed 'id'.")
            if cid in seen_criterion_ids:
                raise StructuredRequirementError(f"Duplicate AcceptanceCriterion id '{cid}' found.")
            seen_criterion_ids.add(cid)
            criteria_by_id[cid] = ac
            if isinstance(ac.requirement_id, str) and ac.requirement_id.strip():
                criteria_by_req_id.setdefault(ac.requirement_id.strip(), []).append(ac)

        seen_test_ids: Set[str] = set()
        scenarios_by_criterion_id: Dict[str, List[StructuredTestScenarioInput]] = {}
        unlinked_scenarios: List[StructuredTestScenarioInput] = []
        ambiguous_refs: List[str] = []
        unknown_refs: List[str] = []
        ref_warnings: List[str] = []

        for ts in structured.test_scenarios:
            tid = ts.test_id.strip() if isinstance(ts.test_id, str) else ""
            if not tid:
                raise StructuredRequirementError("TestScenario contains an empty or malformed 'test_id'.")
            if tid in seen_test_ids:
                raise StructuredRequirementError(f"Duplicate TestScenario test_id '{tid}' found.")
            seen_test_ids.add(tid)

            raw_ref = ts.requirement_id.strip() if isinstance(ts.requirement_id, str) and ts.requirement_id.strip() else None
            if raw_ref is None:
                unlinked_scenarios.append(ts)
            elif raw_ref in criteria_by_id:
                scenarios_by_criterion_id.setdefault(raw_ref, []).append(ts)
            elif raw_ref in criteria_by_req_id:
                matching_criteria = criteria_by_req_id[raw_ref]
                if len(matching_criteria) == 1:
                    scenarios_by_criterion_id.setdefault(matching_criteria[0].id.strip(), []).append(ts)
                else:
                    if tid not in ambiguous_refs:
                        ambiguous_refs.append(tid)
                    matched_cids = ", ".join(c.id for c in matching_criteria)
                    ref_warnings.append(
                        f"TestScenario '{tid}' references requirement_id '{raw_ref}', which is shared by "
                        f"multiple criteria ({matched_cids}); cannot attribute to a single criterion."
                    )
                    unlinked_scenarios.append(ts)
            else:
                if tid not in unknown_refs:
                    unknown_refs.append(tid)
                ref_warnings.append(
                    f"TestScenario '{tid}' references unknown or orphaned requirement/criterion ID '{raw_ref}'."
                )
                unlinked_scenarios.append(ts)

        cases: List[TestCaseSchema] = []
        covered_ids: List[str] = []
        partial_ids: List[str] = []
        unverifiable_ids: List[str] = []

        # 1. Process AcceptanceCriteria (including multiple linked TestScenarios per criterion)
        for cid, ac in criteria_by_id.items():
            linked = scenarios_by_criterion_id.get(cid, [])
            if linked:
                det_count = 0
                non_det_count = 0
                for idx, ts in enumerate(linked, start=1):
                    tc = self._build_case_from_test_scenario(
                        ts=ts,
                        criterion=ac,
                        index=idx,
                        input_type=input_type,
                        input_field=input_field,
                        condition_nodes=condition_nodes,
                        approval_nodes=approval_nodes,
                    )
                    if tc.category in selected_categories:
                        cases.append(tc)
                    if tc.deterministic_verifiable:
                        det_count += 1
                    else:
                        non_det_count += 1

                if det_count > 0 and non_det_count == 0:
                    covered_ids.append(cid)
                elif det_count > 0 and non_det_count > 0:
                    partial_ids.append(cid)
                else:
                    unverifiable_ids.append(cid)
            else:
                tc = self._build_case_from_criterion(
                    ac=ac,
                    input_type=input_type,
                    input_field=input_field,
                    condition_nodes=condition_nodes,
                    approval_nodes=approval_nodes,
                )
                if tc.category in selected_categories:
                    cases.append(tc)
                if tc.deterministic_verifiable:
                    covered_ids.append(cid)
                else:
                    unverifiable_ids.append(cid)

        # 2. Process unlinked / ambiguous / orphaned TestScenarios
        for idx, ts in enumerate(unlinked_scenarios, start=1):
            tc = self._build_case_from_test_scenario(
                ts=ts,
                criterion=None,
                index=idx,
                input_type=input_type,
                input_field=input_field,
                condition_nodes=condition_nodes,
                approval_nodes=approval_nodes,
            )
            if tc.category in selected_categories:
                cases.append(tc)

        # 3. Process EdgeCaseScenarios
        seen_ec_ids: Set[str] = set()
        for ec in structured.edge_cases:
            ec_id = ec.scenario_id.strip() if isinstance(ec.scenario_id, str) else ""
            if not ec_id:
                raise StructuredRequirementError("EdgeCaseScenario contains an empty or malformed 'scenario_id'.")
            if ec_id in seen_ec_ids:
                raise StructuredRequirementError(f"Duplicate EdgeCaseScenario scenario_id '{ec_id}' found.")
            seen_ec_ids.add(ec_id)

            tc = self._build_case_from_edge_case(
                ec=ec,
                input_type=input_type,
                input_field=input_field,
            )
            if tc.category in selected_categories:
                cases.append(tc)

        return cases, covered_ids, partial_ids, unverifiable_ids, ambiguous_refs, unknown_refs, ref_warnings

    def _normalize_sample_input(
        self, raw_input: Any, input_type: str, input_field: str
    ) -> Dict[str, Any]:
        if isinstance(raw_input, dict):
            return raw_input
        if raw_input is None or raw_input == "":
            if input_type == "json":
                return {input_field: {"sample": "structured_payload"}}
            if input_type == "file_url":
                return {input_field: "https://example.com/files/sample.pdf"}
            return {input_field: "Sample requirement input"}
        return {input_field: raw_input}

    def _build_case_from_criterion(
        self,
        ac: StructuredAcceptanceCriterionInput,
        input_type: str,
        input_field: str,
        condition_nodes: List[Dict[str, Any]],
        approval_nodes: List[Dict[str, Any]],
    ) -> TestCaseSchema:
        assertions: List[TypedOutputAssertion] = []
        category: TestCategory = "normal"
        expected_outcome: ExpectedOutcome = "SUCCESS"

        if ac.expected_type:
            assertions.append(
                TypedOutputAssertion(assertion_type="output_type", expected_type=ac.expected_type)
            )
        if ac.required_fields:
            assertions.append(
                TypedOutputAssertion(assertion_type="required_fields", required_fields=ac.required_fields)
            )
        if ac.expected_value is not None:
            assertions.append(
                TypedOutputAssertion(assertion_type="exact_value", expected_value=ac.expected_value)
            )
        if ac.min_value is not None or ac.max_value is not None:
            category = "boundary"
            assertions.append(
                TypedOutputAssertion(
                    assertion_type="numeric_range",
                    min_value=ac.min_value,
                    max_value=ac.max_value,
                )
            )
        if ac.min_length is not None or ac.max_length is not None:
            category = "boundary"
            assertions.append(
                TypedOutputAssertion(
                    assertion_type="length_range",
                    min_value=float(ac.min_length) if ac.min_length is not None else None,
                    max_value=float(ac.max_length) if ac.max_length is not None else None,
                )
            )
        if ac.expected_branch:
            category = "conditional"
            assertions.append(
                TypedOutputAssertion(assertion_type="conditional_branch", expected_branch=ac.expected_branch)
            )
        if ac.expected_approval_state:
            category = "approval"
            if ac.expected_approval_state == "WAITING_FOR_APPROVAL":
                expected_outcome = "WAITING_FOR_APPROVAL"
            elif ac.expected_approval_state == "REJECTED":
                expected_outcome = "SAFE_REJECTION"
            assertions.append(
                TypedOutputAssertion(
                    assertion_type="approval_state",
                    expected_approval_state=ac.expected_approval_state,
                )
            )

        if assertions:
            assertions.insert(
                0,
                TypedOutputAssertion(assertion_type="execution_status", expected_value=expected_outcome),
            )
            deterministic = True
            limitation = None
        else:
            deterministic = False
            expected_outcome = "UNVERIFIABLE_SEMANTIC"
            limitation = (
                f"Criterion '{ac.id}' is expressed in natural language without typed assertion metadata; "
                "cannot be deterministically verified by execution status alone."
            )

        sample_input = self._normalize_sample_input(ac.sample_input, input_type, input_field)
        return TestCaseSchema(
            test_case_id=f"tc-{ac.id.lower()}",
            name=f"[{ac.id}] {ac.criteria[:60]}",
            description=ac.description or ac.criteria,
            category=category,
            sample_input=sample_input,
            expected_behavior=ac.pass_condition or ac.criteria,
            status="NOT_RUN",
            criterion_id=ac.id,
            requirement_id=ac.requirement_id,
            generation_source="structured_requirement",
            expected_outcome=expected_outcome,
            typed_assertions=assertions,
            deterministic_verifiable=deterministic,
            verification_limitation=limitation,
        )

    def _build_case_from_test_scenario(
        self,
        ts: StructuredTestScenarioInput,
        criterion: Optional[StructuredAcceptanceCriterionInput],
        index: int,
        input_type: str,
        input_field: str,
        condition_nodes: List[Dict[str, Any]],
        approval_nodes: List[Dict[str, Any]],
    ) -> TestCaseSchema:
        assertions: List[TypedOutputAssertion] = []
        status_upper = str(ts.expected_status or "SUCCESS").strip().upper()
        category: TestCategory = "normal"
        expected_outcome: ExpectedOutcome = "SUCCESS"
        has_concrete_assertion = False

        if ts.scenario_type == "negative" or status_upper in ("FAILED", "FAILURE", "ERROR", "REJECTED"):
            category = "invalid"
            expected_outcome = "SAFE_REJECTION"
            assertions.append(
                TypedOutputAssertion(assertion_type="safe_rejection", expected_value=status_upper)
            )
            has_concrete_assertion = True
        elif status_upper == "WAITING_FOR_APPROVAL":
            category = "approval"
            expected_outcome = "WAITING_FOR_APPROVAL"
            assertions.append(
                TypedOutputAssertion(
                    assertion_type="approval_state",
                    expected_approval_state="WAITING_FOR_APPROVAL",
                )
            )
            has_concrete_assertion = True
        elif ts.scenario_type == "edge_case":
            category = "edge"

        if isinstance(ts.expected_output, dict) and ts.expected_output:
            assertions.append(
                TypedOutputAssertion(assertion_type="output_type", expected_type="dict")
            )
            assertions.append(
                TypedOutputAssertion(
                    assertion_type="required_fields",
                    required_fields=list(ts.expected_output.keys()),
                )
            )
            if ts.assert_exact_output is True:
                for field_key, field_val in ts.expected_output.items():
                    assertions.append(
                        TypedOutputAssertion(
                            assertion_type="exact_value",
                            target_field=field_key,
                            expected_value=field_val,
                        )
                    )
            has_concrete_assertion = True
        elif ts.assert_exact_output is True and ts.expected_output not in (None, ""):
            assertions.append(
                TypedOutputAssertion(assertion_type="exact_value", expected_value=ts.expected_output)
            )
            has_concrete_assertion = True

        if criterion is not None:
            if criterion.expected_value is not None:
                assertions.append(
                    TypedOutputAssertion(assertion_type="exact_value", expected_value=criterion.expected_value)
                )
                has_concrete_assertion = True
            if criterion.required_fields:
                assertions.append(
                    TypedOutputAssertion(assertion_type="required_fields", required_fields=criterion.required_fields)
                )
                has_concrete_assertion = True
            if criterion.expected_branch:
                category = "conditional"
                assertions.append(
                    TypedOutputAssertion(
                        assertion_type="conditional_branch",
                        expected_branch=criterion.expected_branch,
                    )
                )
                has_concrete_assertion = True
            if criterion.expected_approval_state and category != "approval":
                category = "approval"
                assertions.append(
                    TypedOutputAssertion(
                        assertion_type="approval_state",
                        expected_approval_state=criterion.expected_approval_state,
                    )
                )
                has_concrete_assertion = True
            if criterion.min_value is not None or criterion.max_value is not None:
                category = "boundary"
                assertions.append(
                    TypedOutputAssertion(
                        assertion_type="numeric_range",
                        min_value=criterion.min_value,
                        max_value=criterion.max_value,
                    )
                )
                has_concrete_assertion = True

        if has_concrete_assertion:
            if expected_outcome == "SUCCESS":
                assertions.insert(
                    0,
                    TypedOutputAssertion(assertion_type="execution_status", expected_value="SUCCESS"),
                )
            deterministic = True
            limitation = None
        else:
            deterministic = False
            expected_outcome = "UNVERIFIABLE_SEMANTIC"
            limitation = (
                f"TestScenario '{ts.test_id}' has illustrative/semantic expected_output without "
                "deterministic machine-checkable assertions; execution success alone cannot verify it."
            )

        sample_input = self._normalize_sample_input(ts.test_input, input_type, input_field)
        cid = criterion.id if criterion else None
        req_id = criterion.requirement_id if criterion else ts.requirement_id
        tc_id = f"tc-{cid.lower()}-{ts.test_id.lower()}" if cid else f"tc-{ts.test_id.lower()}"

        return TestCaseSchema(
            test_case_id=tc_id,
            name=f"[{ts.test_id}] {ts.test_description[:60]}",
            description=ts.test_description,
            category=category,
            sample_input=sample_input,
            expected_behavior=ts.pass_fail_condition,
            status="NOT_RUN",
            criterion_id=cid,
            requirement_id=req_id,
            source_scenario_id=ts.test_id,
            generation_source="structured_requirement",
            expected_outcome=expected_outcome,
            typed_assertions=assertions,
            deterministic_verifiable=deterministic,
            verification_limitation=limitation,
        )

    def _build_case_from_edge_case(
        self,
        ec: StructuredEdgeCaseInput,
        input_type: str,
        input_field: str,
    ) -> TestCaseSchema:
        outcome: ExpectedOutcome = ec.expected_outcome or "SAFE_REJECTION"
        assertions = [
            TypedOutputAssertion(
                assertion_type="safe_rejection" if outcome == "SAFE_REJECTION" else "execution_status",
                expected_value=outcome,
            )
        ]
        sample_input = self._normalize_sample_input(
            ec.sample_input if ec.sample_input is not None else ec.input_condition,
            input_type,
            input_field,
        )
        return TestCaseSchema(
            test_case_id=f"tc-ec-{ec.scenario_id.lower()}",
            name=f"[{ec.scenario_id}] {ec.description[:60]}",
            description=ec.description,
            category="edge",
            sample_input=sample_input,
            expected_behavior=f"Handle input condition '{ec.input_condition}' with {outcome}.",
            status="NOT_RUN",
            source_scenario_id=ec.scenario_id,
            generation_source="structured_requirement",
            expected_outcome=outcome,
            typed_assertions=assertions,
            deterministic_verifiable=True,
            verification_limitation=None,
        )

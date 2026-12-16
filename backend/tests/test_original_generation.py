import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services.testing.test_case_generator import TestCaseGenerator

class RevisionScopedClient:
    def __init__(self, client):
        self.client = client
        self.revisions = {}

    def post(self, path, **kwargs):
        if path.endswith('/tests/generate'):
            workflow_id = path.split('/')[4]
            body = dict(kwargs.pop('json', None) or {})
            body['workflow_revision_id'] = self.revisions.get(workflow_id, 'missing-revision')
            kwargs['json'] = body
        response = self.client.post(path, **kwargs)
        if path == '/api/v1/workflows' and response.status_code == 201:
            body = response.json()
            self.revisions[body['id']] = body['active_revision_id']
        return response

    def __getattr__(self, name):
        return getattr(self.client, name)


@pytest.fixture(autouse=True)
def use_isolated_client(client):
    globals()['client'] = RevisionScopedClient(client)


def _create_workflow(input_type="text", required=True, description="Summarize customer tickets.", valid=True):
    nodes = [
        {
            "id": "input-1",
            "type": "customWorkflow",
            "data": {
                "label": "Workflow Input",
                "componentType": "Input",
                "config": {
                    "inputType": input_type,
                    "required": required,
                },
            },
        },
        {
            "id": "llm-1",
            "type": "customWorkflow",
            "data": {
                "label": "AI Model (Gemini)",
                "componentType": "LLM",
                "config": {
                    "model": "gemini-1.5-pro",
                    "systemPrompt": "Process the input accurately." if valid else "",
                    "temperature": 0.5,
                },
            },
        },
        {
            "id": "output-1",
            "type": "customWorkflow",
            "data": {
                "label": "Workflow Output",
                "componentType": "Output",
                "config": {"outputFormat": "markdown"},
            },
        },
    ]
    edges = [
        {
            "id": "edge-1",
            "source": "input-1",
            "target": "llm-1",
            "sourceHandle": "output",
            "targetHandle": "prompt",
        },
        {
            "id": "edge-2",
            "source": "llm-1",
            "target": "output-1",
            "sourceHandle": "response",
            "targetHandle": "input",
        },
    ]
    payload = {
        "name": f"Test Gen Workflow ({input_type})",
        "description": description,
        "version": "1.0.0",
        "nodes": nodes,
        "edges": edges,
        "tags": ["test-gen"],
    }
    res = client.post("/api/v1/workflows", json=payload)
    assert res.status_code == 201
    return res.json()["id"]


def test_generate_tests_text_input_all_categories_and_structure():
    wf_id = _create_workflow(input_type="text", required=True)
    try:
        res = client.post(f"/api/v1/workflows/{wf_id}/tests/generate", json={})
        assert res.status_code == 200
        body = res.json()

        assert body["workflow_id"] == wf_id
        assert body["input_type_detected"] == "text"
        assert body["input_required"] is True
        assert body["validation_passed"] is True
        assert body["validation_readiness_score"] == 100
        assert body["requirement_used"] == "Summarize customer tickets."
        assert body["total_tests"] == len(body["test_cases"])
        assert body["total_tests"] >= 3

        categories = {tc["category"] for tc in body["test_cases"]}
        assert categories == {"normal", "invalid", "edge", "boundary"}

        for tc in body["test_cases"]:
            assert set(tc.keys()) >= {
                "test_case_id",
                "name",
                "description",
                "category",
                "sample_input",
                "expected_behavior",
                "status",
            }
            assert tc["status"] == "NOT_RUN"
            assert isinstance(tc["sample_input"], dict)

        normal_cases = [tc for tc in body["test_cases"] if tc["category"] == "normal"]
        assert isinstance(normal_cases[0]["sample_input"]["input"], str)
    finally:
        client.delete(f"/api/v1/workflows/{wf_id}")


def test_generate_tests_json_input_type():
    wf_id = _create_workflow(input_type="json", required=True)
    try:
        res = client.post(f"/api/v1/workflows/{wf_id}/tests/generate")
        assert res.status_code == 200
        body = res.json()
        assert body["input_type_detected"] == "json"

        normal_cases = [tc for tc in body["test_cases"] if tc["category"] == "normal"]
        assert isinstance(normal_cases[0]["sample_input"]["input"], dict)

        invalid_cases = [tc for tc in body["test_cases"] if tc["category"] == "invalid"]
        assert any("JSON" in tc["name"] or "Malformed" in tc["name"] for tc in invalid_cases)
    finally:
        client.delete(f"/api/v1/workflows/{wf_id}")


def test_generate_tests_file_url_input_type():
    wf_id = _create_workflow(input_type="file_url", required=True)
    try:
        res = client.post(f"/api/v1/workflows/{wf_id}/tests/generate")
        assert res.status_code == 200
        body = res.json()
        assert body["input_type_detected"] == "file_url"

        normal_cases = [tc for tc in body["test_cases"] if tc["category"] == "normal"]
        assert normal_cases[0]["sample_input"]["input"].startswith("https://")
    finally:
        client.delete(f"/api/v1/workflows/{wf_id}")


def test_generate_tests_optional_input():
    wf_id = _create_workflow(input_type="text", required=False)
    try:
        res = client.post(f"/api/v1/workflows/{wf_id}/tests/generate")
        assert res.status_code == 200
        body = res.json()
        assert body["input_required"] is False

        normal_cases = [tc for tc in body["test_cases"] if tc["category"] == "normal"]
        assert any(tc["sample_input"] == {} for tc in normal_cases)

        invalid_cases = [tc for tc in body["test_cases"] if tc["category"] == "invalid"]
        assert not any(tc["name"] == "Empty Required Input" for tc in invalid_cases)
    finally:
        client.delete(f"/api/v1/workflows/{wf_id}")


def test_generate_tests_empty_description_fallback():
    wf_id = _create_workflow(input_type="text", required=True, description="")
    try:
        res = client.post(f"/api/v1/workflows/{wf_id}/tests/generate")
        assert res.status_code == 200
        body = res.json()
        assert "Inferred requirement" in body["requirement_used"]
        assert body["total_tests"] >= 3
        assert all(tc["status"] == "NOT_RUN" for tc in body["test_cases"])
    finally:
        client.delete(f"/api/v1/workflows/{wf_id}")


def test_generate_tests_requirement_override():
    wf_id = _create_workflow(input_type="text", required=True, description="Old requirement")
    try:
        override_text = "Extract invoice total and tax amount from receipt text."
        res = client.post(
            f"/api/v1/workflows/{wf_id}/tests/generate",
            json={"requirement": override_text},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["requirement_used"] == override_text
        normal_cases = [tc for tc in body["test_cases"] if tc["category"] == "normal"]
        assert override_text[:40] in normal_cases[0]["sample_input"]["input"]
    finally:
        client.delete(f"/api/v1/workflows/{wf_id}")


def test_generate_tests_invalid_workflow_returns_400():
    wf_id = _create_workflow(input_type="text", required=True, valid=False)
    try:
        res = client.post(f"/api/v1/workflows/{wf_id}/tests/generate")
        assert res.status_code == 400
        detail = res.json()["detail"]
        assert "validation_errors" in detail
        assert any(e["issue_type"] == "MISSING_LLM_PROMPT" for e in detail["validation_errors"])
    finally:
        client.delete(f"/api/v1/workflows/{wf_id}")


def test_generate_tests_nonexistent_workflow_returns_404():
    res = client.post("/api/v1/workflows/does-not-exist-999/tests/generate")
    assert res.status_code == 404


def test_heuristic_generation_covers_boundary_conditional_and_approval_without_inventing_outputs():
    nodes = [
        {"id": "input", "type": "Input", "config": {"inputType": "json", "required": True}},
        {
            "id": "condition",
            "type": "Condition",
            "config": {"leftOperand": "score", "rightOperand": 7, "operator": "equals"},
        },
        {"id": "approval", "type": "Human Approval", "config": {"promptMessage": "Approve?"}},
        {"id": "output", "type": "Output", "config": {"outputFormat": "json"}},
    ]
    meta = TestCaseGenerator().generate_detailed(nodes=nodes, edges=[], workflow_name="Bounded fixture")
    cases = {case.category: case for case in meta["test_cases"] if case.category in {"boundary", "conditional", "approval"}}

    assert set(cases) == {"boundary", "conditional", "approval"}
    assert cases["boundary"].test_case_id == "tc-boundary-1"
    assert cases["boundary"].status == "NOT_RUN"
    assert cases["boundary"].deterministic_verifiable is False
    assert cases["conditional"].sample_input == {"input": {"score": 7}}
    assert [item.assertion_type for item in cases["conditional"].typed_assertions] == [
        "execution_status", "conditional_branch"
    ]
    assert cases["approval"].expected_outcome == "WAITING_FOR_APPROVAL"
    assert [item.assertion_type for item in cases["approval"].typed_assertions] == ["approval_state"]
    assert all(case.status == "NOT_RUN" for case in meta["test_cases"])


def test_heuristic_generation_is_stable_and_does_not_treat_prose_as_proof():
    nodes = [
        {"id": "input", "type": "Input", "config": {"inputType": "text", "required": True}},
        {"id": "output", "type": "Output", "config": {"outputFormat": "markdown"}},
    ]
    first = TestCaseGenerator().generate_detailed(nodes=nodes, edges=[], workflow_name="Stable")
    second = TestCaseGenerator().generate_detailed(nodes=nodes, edges=[], workflow_name="Stable")

    assert [case.test_case_id for case in first["test_cases"]] == [case.test_case_id for case in second["test_cases"]]
    normal = next(case for case in first["test_cases"] if case.category == "normal")
    assert normal.deterministic_verifiable is False
    assert normal.expected_outcome == "UNVERIFIABLE_SEMANTIC"
    invalid = next(case for case in first["test_cases"] if case.category == "invalid")
    assert invalid.expected_outcome == "SAFE_REJECTION"
    assert invalid.typed_assertions[0].assertion_type == "safe_rejection"


def test_structured_requirements_ingestion_traceability_and_typed_assertions():
    wf_id = _create_workflow(input_type="json", required=True)
    try:
        payload = {
            "structured_requirements": {
                "project_objective": "Evaluate candidate fit and route approvals.",
                "acceptance_criteria": [
                    {
                        "id": "AC1",
                        "requirement_id": "REQ-1",
                        "criteria": "Return JSON scorecard with score and summary",
                        "pass_condition": "Output contains score and summary",
                    },
                    {
                        "id": "AC2",
                        "requirement_id": "REQ-2",
                        "criteria": "Score must stay within 0 to 100",
                        "min_value": 0.0,
                        "max_value": 100.0,
                        "sample_input": {"input": {"score": 100}},
                    },
                    {
                        "id": "AC3",
                        "requirement_id": "REQ-3",
                        "criteria": "Route high scores to approved branch",
                        "expected_branch": "true",
                        "sample_input": {"input": {"score": 85}},
                    },
                    {
                        "id": "AC4",
                        "requirement_id": "REQ-4",
                        "criteria": "Pause for human approval before hiring offer",
                        "expected_approval_state": "WAITING_FOR_APPROVAL",
                        "sample_input": {"input": {"candidate_id": "c-42"}},
                    },
                    {
                        "id": "AC5",
                        "requirement_id": "REQ-5",
                        "criteria": "The tone should feel empathetic and encouraging",
                    },
                ],
                "test_scenarios": [
                    {
                        "test_id": "TS1",
                        "requirement_id": "AC1",
                        "test_description": "Valid candidate JSON produces scorecard",
                        "test_input": {"input": {"skills": ["Python"]}},
                        "expected_output": {"score": 90, "summary": "Strong"},
                        "expected_status": "SUCCESS",
                        "pass_fail_condition": "Scorecard returned",
                        "scenario_type": "positive",
                    },
                    {
                        "test_id": "TS2",
                        "requirement_id": "AC1",
                        "test_description": "Empty candidate payload is safely rejected",
                        "test_input": {"input": {}},
                        "expected_output": "",
                        "expected_status": "FAILED",
                        "pass_fail_condition": "Safe rejection on empty payload",
                        "scenario_type": "negative",
                    },
                ],
                "edge_cases": [
                    {
                        "scenario_id": "EC1",
                        "description": "Null payload boundary",
                        "input_condition": "null input",
                        "expected_outcome": "SAFE_REJECTION",
                    }
                ],
            }
        }
        res = client.post(f"/api/v1/workflows/{wf_id}/tests/generate", json=payload)
        assert res.status_code == 200
        body = res.json()

        assert body["requirement_source"] == "caller_provided_structured"
        assert body["authoritative_requirement_binding"] is False
        assert set(body["criterion_ids_covered"]) == {"AC1", "AC2", "AC3", "AC4"}
        assert body["unverifiable_criterion_ids"] == ["AC5"]

        tcs = body["test_cases"]
        assert all(tc["status"] == "NOT_RUN" for tc in tcs)

        # Multiple tests linked to AC1
        ac1_tests = [tc for tc in tcs if tc["criterion_id"] == "AC1"]
        assert len(ac1_tests) == 2
        assert {tc["source_scenario_id"] for tc in ac1_tests} == {"TS1", "TS2"}
        ts1 = next(tc for tc in ac1_tests if tc["source_scenario_id"] == "TS1")
        assert ts1["category"] == "normal"
        assert ts1["expected_outcome"] == "SUCCESS"
        assert any(a["assertion_type"] == "required_fields" and set(a["required_fields"]) == {"score", "summary"} for a in ts1["typed_assertions"])

        ts2 = next(tc for tc in ac1_tests if tc["source_scenario_id"] == "TS2")
        assert ts2["category"] == "invalid"
        assert ts2["expected_outcome"] == "SAFE_REJECTION"

        # Boundary, Conditional, Approval, Unverifiable, Edge
        ac2 = next(tc for tc in tcs if tc["criterion_id"] == "AC2")
        assert ac2["category"] == "boundary"
        assert any(a["assertion_type"] == "numeric_range" and a["min_value"] == 0.0 and a["max_value"] == 100.0 for a in ac2["typed_assertions"])

        ac3 = next(tc for tc in tcs if tc["criterion_id"] == "AC3")
        assert ac3["category"] == "conditional"
        assert any(a["assertion_type"] == "conditional_branch" and a["expected_branch"] == "true" for a in ac3["typed_assertions"])

        ac4 = next(tc for tc in tcs if tc["criterion_id"] == "AC4")
        assert ac4["category"] == "approval"
        assert ac4["expected_outcome"] == "WAITING_FOR_APPROVAL"
        assert any(a["assertion_type"] == "approval_state" and a["expected_approval_state"] == "WAITING_FOR_APPROVAL" for a in ac4["typed_assertions"])

        ac5 = next(tc for tc in tcs if tc["criterion_id"] == "AC5")
        assert ac5["deterministic_verifiable"] is False
        assert ac5["expected_outcome"] == "UNVERIFIABLE_SEMANTIC"
        assert ac5["verification_limitation"] is not None

        ec1 = next(tc for tc in tcs if tc["source_scenario_id"] == "EC1")
        assert ec1["category"] == "edge"
        assert ec1["expected_outcome"] == "SAFE_REJECTION"
    finally:
        client.delete(f"/api/v1/workflows/{wf_id}")


def test_duplicate_or_malformed_criterion_ids_rejected():
    wf_id = _create_workflow(input_type="text", required=True)
    try:
        dup_payload = {
            "structured_requirements": {
                "acceptance_criteria": [
                    {"id": "AC1", "criteria": "First"},
                    {"id": "AC1", "criteria": "Duplicate"},
                ]
            }
        }
        res_dup = client.post(f"/api/v1/workflows/{wf_id}/tests/generate", json=dup_payload)
        assert res_dup.status_code == 400
        assert "Duplicate AcceptanceCriterion id" in res_dup.json()["detail"]

        empty_payload = {
            "structured_requirements": {
                "acceptance_criteria": [
                    {"id": "   ", "criteria": "Missing ID"},
                ]
            }
        }
        res_empty = client.post(f"/api/v1/workflows/{wf_id}/tests/generate", json=empty_payload)
        assert res_empty.status_code == 400
        assert "empty or malformed" in res_empty.json()["detail"]
    finally:
        client.delete(f"/api/v1/workflows/{wf_id}")


def test_missing_structured_requirements_uses_heuristic_fallback():
    wf_id = _create_workflow(input_type="text", required=True)
    try:
        res = client.post(f"/api/v1/workflows/{wf_id}/tests/generate", json={})
        assert res.status_code == 200
        body = res.json()
        assert body["requirement_source"] == "heuristic_fallback"
        assert body["authoritative_requirement_binding"] is False
        assert body["criterion_ids_covered"] == []
        assert body["executed_verified_criterion_ids"] == []
        assert all(tc["generation_source"] == "heuristic_fallback" for tc in body["test_cases"])
        assert all(tc["status"] == "NOT_RUN" for tc in body["test_cases"])
    finally:
        client.delete(f"/api/v1/workflows/{wf_id}")


def test_requirement_to_criterion_mapping_ambiguous_unknown_and_partial_coverage():
    wf_id = _create_workflow(input_type="json", required=True)
    try:
        payload = {
            "structured_requirements": {
                "acceptance_criteria": [
                    {"id": "AC_SINGLE", "requirement_id": "FR_UNIQUE", "criteria": "Unique FR mapping"},
                    {"id": "AC_S1", "requirement_id": "FR_SHARED", "criteria": "First shared criterion"},
                    {"id": "AC_S2", "requirement_id": "FR_SHARED", "criteria": "Second shared criterion"},
                    {"id": "AC_PARTIAL", "requirement_id": "FR_PARTIAL", "criteria": "Partially verifiable criterion"},
                ],
                "test_scenarios": [
                    {
                        "test_id": "TS_UNIQ",
                        "requirement_id": "FR_UNIQUE",
                        "test_description": "Exact output check via unique FR",
                        "test_input": {"input": {"x": 1}},
                        "expected_output": {"score": 95, "status": "ok"},
                        "assert_exact_output": True,
                        "expected_status": "SUCCESS",
                        "pass_fail_condition": "Exact match required",
                        "scenario_type": "positive",
                    },
                    {
                        "test_id": "TS_AMB",
                        "requirement_id": "FR_SHARED",
                        "test_description": "Shared FR reference is ambiguous",
                        "test_input": {"input": {"x": 2}},
                        "expected_output": {"ok": True},
                        "expected_status": "SUCCESS",
                        "pass_fail_condition": "Returns ok",
                        "scenario_type": "positive",
                    },
                    {
                        "test_id": "TS_ORPHAN",
                        "requirement_id": "REQ-DOES-NOT-EXIST",
                        "test_description": "Orphaned reference",
                        "test_input": {"input": {"x": 3}},
                        "expected_output": "Illustrative text only",
                        "expected_status": "SUCCESS",
                        "pass_fail_condition": "Looks good",
                        "scenario_type": "positive",
                    },
                    {
                        "test_id": "TS_P1",
                        "requirement_id": "AC_PARTIAL",
                        "test_description": "Deterministic part",
                        "test_input": {"input": {"x": 4}},
                        "expected_output": {"total": 10},
                        "assert_exact_output": True,
                        "expected_status": "SUCCESS",
                        "pass_fail_condition": "total == 10",
                        "scenario_type": "positive",
                    },
                    {
                        "test_id": "TS_P2",
                        "requirement_id": "AC_PARTIAL",
                        "test_description": "Semantic illustrative part",
                        "test_input": {"input": {"x": 5}},
                        "expected_output": "Helpful and polite summary",
                        "expected_status": "SUCCESS",
                        "pass_fail_condition": "Tone is polite",
                        "scenario_type": "positive",
                    },
                ],
            }
        }
        res = client.post(f"/api/v1/workflows/{wf_id}/tests/generate", json=payload)
        assert res.status_code == 200
        body = res.json()

        assert body["executed_verified_criterion_ids"] == []
        assert body["criterion_ids_covered"] == ["AC_SINGLE"]
        assert body["partially_verifiable_criterion_ids"] == ["AC_PARTIAL"]
        assert set(body["unverifiable_criterion_ids"]) == {"AC_S1", "AC_S2"}
        assert body["ambiguous_reference_ids"] == ["TS_AMB"]
        assert body["unknown_reference_ids"] == ["TS_ORPHAN"]
        assert len(body["reference_warnings"]) == 2

        tcs = body["test_cases"]
        assert all(tc["status"] == "NOT_RUN" for tc in tcs)

        ts_uniq = next(tc for tc in tcs if tc["source_scenario_id"] == "TS_UNIQ")
        assert ts_uniq["criterion_id"] == "AC_SINGLE"
        assert ts_uniq["requirement_id"] == "FR_UNIQUE"
        # Exact expected values preserved (not weakened to required_fields only)
        assert any(
            a["assertion_type"] == "exact_value" and a["target_field"] == "score" and a["expected_value"] == 95
            for a in ts_uniq["typed_assertions"]
        )

        ts_amb = next(tc for tc in tcs if tc["source_scenario_id"] == "TS_AMB")
        assert ts_amb["criterion_id"] is None
        assert ts_amb["requirement_id"] == "FR_SHARED"

        ts_orphan = next(tc for tc in tcs if tc["source_scenario_id"] == "TS_ORPHAN")
        assert ts_orphan["criterion_id"] is None
        assert ts_orphan["deterministic_verifiable"] is False
        assert ts_orphan["expected_outcome"] == "UNVERIFIABLE_SEMANTIC"
    finally:
        client.delete(f"/api/v1/workflows/{wf_id}")


def test_invalid_typed_assertions_and_contradictions_rejected():
    from pydantic import ValidationError
    from app.schemas.testing import TestCaseSchema, TypedOutputAssertion

    with pytest.raises(ValidationError):
        TypedOutputAssertion(assertion_type="unknown_type")

    with pytest.raises(ValidationError):
        TypedOutputAssertion(assertion_type="numeric_range")

    with pytest.raises(ValidationError):
        TypedOutputAssertion(assertion_type="numeric_range", min_value=10.0, max_value=5.0)

    with pytest.raises(ValidationError):
        TypedOutputAssertion(assertion_type="length_range", min_value=-1.0, max_value=5.0)

    with pytest.raises(ValidationError):
        TypedOutputAssertion(assertion_type="exact_value")

    with pytest.raises(ValidationError):
        TypedOutputAssertion(assertion_type="conditional_branch", expected_branch="   ")

    with pytest.raises(ValidationError):
        TypedOutputAssertion(assertion_type="approval_state")

    with pytest.raises(ValidationError):
        TestCaseSchema(
            test_case_id="tc-bad",
            name="Bad",
            description="Contradictory",
            category="normal",
            sample_input={"input": "x"},
            expected_behavior="Fail",
            expected_outcome="SUCCESS",
            typed_assertions=[TypedOutputAssertion(assertion_type="safe_rejection", expected_value="FAILED")],
        )

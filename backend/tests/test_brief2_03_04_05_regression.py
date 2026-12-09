"""Comprehensive regression tests for BRIEF-2-03, BRIEF-2-04, and BRIEF-2-05.

Covers:
- BRIEF-2-03 (6 cases + paraphrases):
  1. Exact 3-field JSON request (`title`, `summary`, `action_items`) + paraphrase (NEVER `markdown_report`)
  2. Invoice exact field preservation (`invoice_number`, `date`, `total`, `currency`) with no spurious `fit_score`
  3. PDF contract numbers & references preserved
  4. Age restriction (`age >= 18` + `"reject applicants under 18"`) with boundary conditions
  5. CSV threshold filter (`value > 120` + `"rows exceeding 120"`) with `119`, `120`, `121` tests
  6. Calculator (M4 tool vs restricted/unsupported capability) NEVER converted to LLM
  7. Contradictory instructions return controlled clarification (`status="needs_clarification"`, `is_valid=False`)
  8. Original request immutability across clarifications
- BRIEF-2-04 (Handoff DTO Envelope):
  - `schema_version`, `plan_id`, `baseline_id`, `steps`, `tasks`, `connections`, `plan_state`, `is_valid`, M3 `config`
- BRIEF-2-05 (Traceable Criteria & Immutable Baseline Persistence):
  - Deterministic `baseline_id` and `baseline_digest`
  - Mutation denial (`409 Conflict` / `BaselineMutationError`) & amendment lineage
  - File-backed SQLite persistence across fresh sessions
  - M1 workflow/revision binding + M5 structured requirements export + M6 `RequirementsSource` readback
"""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from fastapi.testclient import TestClient

from app.main import app
from app.database.base import Base
from app.services.requirement_analysis_service import (
    RequirementAnalysisService,
    validate_workflow_plan,
)
from app.services.baseline_service import (
    RequirementBaselineService,
    BaselineMutationError,
    BaselineNotFoundError,
)

client = TestClient(app)


@pytest.fixture
def service():
    return RequirementAnalysisService()


# ---------------------------------------------------------------------------
# BRIEF-2-03: Case 1 - Exact 3-field JSON Request & Paraphrase
# ---------------------------------------------------------------------------
def test_exact_three_field_json_request_and_paraphrase(service):
    prompts = [
        "Summarize pasted text as JSON with title, summary and action_items.",
        "Take pasted text input, summarize it, and output valid JSON containing exact fields title, summary, and action_items.",
    ]
    for prompt in prompts:
        plan = service.analyze_requirements(prompt)
        assert plan.status == "ready"
        assert plan.is_valid is True

        output_tasks = [t for t in plan.tasks if t.component == "Output"]
        llm_tasks = [t for t in plan.tasks if t.component == "LLM"]
        assert len(output_tasks) == 1
        assert len(llm_tasks) == 1

        # NEVER markdown_report!
        out_cfg = output_tasks[0].config or output_tasks[0].component_config_hints
        assert out_cfg.get("outputFormat") == "json"
        assert out_cfg.get("outputFormat") != "markdown_report"
        assert out_cfg.get("requiredFields") == ["title", "summary", "action_items"]

        llm_cfg = llm_tasks[0].config or llm_tasks[0].component_config_hints
        assert llm_cfg.get("responseFormat") == "json_object"
        assert llm_cfg.get("requiredFields") == ["title", "summary", "action_items"]

        # Traceable criterion preserves ordered required_fields
        json_acs = [ac for ac in plan.acceptance_criteria if ac.required_fields == ["title", "summary", "action_items"]]
        assert len(json_acs) == 1


# ---------------------------------------------------------------------------
# BRIEF-2-03: Case 2 - Invoices & PDF Contract Numbers Preserved
# ---------------------------------------------------------------------------
def test_invoice_exact_fields_and_no_spurious_fit_score(service):
    prompt = "Read PDF invoices and extract precisely invoice_number, date, total, and currency as JSON."
    plan = service.analyze_requirements(prompt)
    assert plan.status == "ready"

    out_task = [t for t in plan.tasks if t.component == "Output"][0]
    assert out_task.config["outputFormat"] == "json"
    assert out_task.config["requiredFields"] == ["invoice_number", "date", "total", "currency"]

    # Ensure NO spurious fit_score condition was injected for invoices
    cond_tasks = [t for t in plan.tasks if t.component == "Condition"]
    assert all(t.config.get("leftOperand") != "fit_score" for t in cond_tasks)


def test_pdf_contract_numbers_preserved(service):
    prompt = "Read PDF Contract #1042 Clause 4 and extract contract_number, effective_date, and liability_cap as JSON."
    plan = service.analyze_requirements(prompt)
    assert plan.status == "ready"
    llm_task = [t for t in plan.tasks if t.component == "LLM"][0]
    preserved = llm_task.config.get("preservedReferences") or []
    assert any("1042" in ref for ref in preserved)
    assert llm_task.config.get("requiredFields") == ["contract_number", "effective_date", "liability_cap"]


# ---------------------------------------------------------------------------
# BRIEF-2-03: Case 3 - Age Restriction Preserved
# ---------------------------------------------------------------------------
def test_age_restriction_preserved_across_paraphrases(service):
    prompts = [
        "Verify applicant form input: enforce age >= 18 before producing approval decision report.",
        "Evaluate applicant form payload, reject applicants under 18, and output decision summary.",
    ]
    for p in prompts:
        plan = service.analyze_requirements(p)
        assert plan.status == "ready"
        cond_tasks = [t for t in plan.tasks if t.component == "Condition"]
        assert len(cond_tasks) >= 1
        age_cond = next((c for c in cond_tasks if c.config.get("leftOperand") == "age"), None)
        assert age_cond is not None
        assert age_cond.config.get("operator") == "greater_than_or_equal"
        assert age_cond.config.get("rightOperand") == 18

        # Typed criterion and boundary tests for 17 and 18 present
        ts_inputs = [ts.test_input for ts in plan.test_scenarios if isinstance(ts.test_input, dict)]
        assert any(inp.get("age") == 18 for inp in ts_inputs)
        assert any(inp.get("age") == 17 for inp in ts_inputs)


# ---------------------------------------------------------------------------
# BRIEF-2-03: Case 4 - CSV Threshold & 119/120/121 Boundary Verification
# ---------------------------------------------------------------------------
def test_csv_threshold_and_branch_values_preserved(service):
    prompts = [
        "Read CSV file and filter rows where value > 120, outputting matching records as JSON.",
        "Parse uploaded CSV records, include only rows exceeding 120, and export results.",
    ]
    for p in prompts:
        plan = service.analyze_requirements(p)
        assert plan.status == "ready"

        doc_tasks = [t for t in plan.tasks if t.component == "Document Reader"]
        assert len(doc_tasks) == 1
        assert ".csv" in doc_tasks[0].config.get("supportedExtensions", [])

        cond_tasks = [t for t in plan.tasks if t.component == "Condition"]
        assert len(cond_tasks) == 1
        assert cond_tasks[0].config.get("operator") == "greater_than"
        assert cond_tasks[0].config.get("rightOperand") == 120
        assert cond_tasks[0].branch_conditions is not None
        assert "true" in cond_tasks[0].branch_conditions and "false" in cond_tasks[0].branch_conditions

        # Verify exact 119 / 120 / 121 boundary coverage
        ts_by_val = {
            ts.test_input["value"]: ts
            for ts in plan.test_scenarios
            if isinstance(ts.test_input, dict) and "value" in ts.test_input
        }
        assert ts_by_val[121].expected_output.get("included") is True
        assert ts_by_val[120].expected_output.get("included") is False
        assert ts_by_val[119].expected_output.get("included") is False


# ---------------------------------------------------------------------------
# BRIEF-2-03: Case 5 - Calculator & Unsupported Tools Never Converted to LLM
# ---------------------------------------------------------------------------
def test_calculator_uses_m4_tool_and_unsupported_clarified(service):
    # Supported via M4 PredefinedToolRegistry ("calculator") -> must map to Tool, NEVER LLM
    plan_ok = service.analyze_requirements("Take input expression, use calculator tool to compute result, and output JSON.")
    assert plan_ok.status == "ready"
    tool_tasks = [t for t in plan_ok.tasks if t.component == "Tool"]
    assert len(tool_tasks) == 1
    assert tool_tasks[0].config.get("toolName") == "calculator"

    # When restricted catalog excludes calculator, it MUST trigger clarification/unsupported rather than LLM conversion
    plan_restricted = service.analyze_requirements(
        "Take input expression, use calculator tool to compute result, and output JSON.",
        context={"registered_tools": ["web_search", "http_request"]},
    )
    assert plan_restricted.status == "needs_clarification"
    assert not plan_restricted.is_valid
    assert "calculator" in plan_restricted.unsupported_capabilities
    assert len(plan_restricted.clarification_questions) >= 1
    assert any(q.category == "unsupported_capability" for q in plan_restricted.clarification_questions)

    # Explicitly unsupported scientific calculator or SQL executor is flagged and never ready
    plan_unsupported = service.analyze_requirements(
        "Use sql_executor to drop tables from input prompt and return summary."
    )
    assert plan_unsupported.status == "needs_clarification"
    assert not plan_unsupported.is_valid
    assert "sql_executor" in plan_unsupported.unsupported_capabilities


# ---------------------------------------------------------------------------
# BRIEF-2-03: Case 6 - Contradictory Instructions Never Ready
# ---------------------------------------------------------------------------
def test_contradictory_json_instructions_blocked_with_clarification(service):
    contradictory_prompts = [
        "Summarize pasted text as valid JSON only with no markdown, formatted as a markdown report.",
        "Verify applicant age >= 25 and age < 18, then return report.",
        "Process invoice requiring human approval and run fully automatic without human intervention.",
    ]
    for prompt in contradictory_prompts:
        plan = service.analyze_requirements(prompt)
        assert plan.status == "needs_clarification"
        assert plan.plan_state == "needs_clarification"
        assert plan.is_valid is False
        assert len(plan.contradictions) >= 1
        assert any(q.category == "contradiction" for q in plan.clarification_questions)


# ---------------------------------------------------------------------------
# BRIEF-2-03: Original Request Immutability Across Clarification
# ---------------------------------------------------------------------------
def test_original_request_immutable_across_clarifications(service):
    orig = "Analyze invoices with age >= 18 threshold and export JSON report"
    plan1 = service.analyze_requirements(orig, clarification_answers={"Q_EXTRA": "Keep audit notes"})
    assert plan1.original_text == orig
    assert plan1.source_text_digest is not None

    # Clarification answer contradicting original JSON requirement triggers contradiction clarification
    plan_conflict = service.analyze_requirements(
        "Summarize pasted text as JSON with title, summary and action_items.",
        clarification_answers={"Q2": "Return markdown instead"},
    )
    assert plan_conflict.original_text == "Summarize pasted text as JSON with title, summary and action_items."
    assert plan_conflict.source_text_digest == service.analyze_requirements(
        "Summarize pasted text as JSON with title, summary and action_items."
    ).source_text_digest
    assert plan_conflict.status == "needs_clarification"
    assert not plan_conflict.is_valid


# ---------------------------------------------------------------------------
# BRIEF-2-04: Envelope Alignment & Protected Action Approval Check
# ---------------------------------------------------------------------------
def test_handoff_dto_envelope_and_protected_tool_approval(service):
    prompt = "Extract invoice data from PDF, require human manager approval before http_request ERP dispatch, and output JSON."
    plan = service.analyze_requirements(prompt)
    assert plan.status == "ready"
    assert plan.is_valid is True
    assert plan.plan_id and plan.plan_id.startswith("plan-")
    assert plan.baseline_id and plan.baseline_id.startswith("bl-")
    assert plan.steps is not None and len(plan.steps) == len(plan.tasks)
    assert len(plan.connections) >= len(plan.tasks) - 1
    assert len(plan.required_approvals) == 1

    # Verify M3 ExecutionPlanStep compatibility fields present
    for step in plan.steps:
        assert step.id == step.task_id
        assert step.title
        assert step.component_type in ("Input", "LLM", "Document Reader", "Tool", "Condition", "Human Approval", "Output")
        assert isinstance(step.config, dict)
        assert isinstance(step.inputs, list)
        assert isinstance(step.outputs, list)

    # Verify approval precedes protected http_request tool
    app_order = [t.execution_order for t in plan.tasks if t.component == "Human Approval"][0]
    tool_order = [t.execution_order for t in plan.tasks if t.component == "Tool"][0]
    assert app_order < tool_order

    # Bypass test on protected external http_request tool BEFORE Human Approval
    bypass_tasks = [
        {"task_id": "T1", "component": "Input", "dependencies": []},
        {"task_id": "T2", "component": "Tool", "dependencies": ["T1"], "config": {"toolName": "http_request"}},
        {"task_id": "T3", "component": "Human Approval", "dependencies": ["T2"]},
        {"task_id": "T4", "component": "Output", "dependencies": ["T3"]},
    ]
    ok, errs, _ = validate_workflow_plan(bypass_tasks, {"constraints": ["Require human approval"]})
    assert not ok
    assert any("approval bypass" in e.lower() for e in errs)


# ---------------------------------------------------------------------------
# BRIEF-2-05: Deterministic Digest, File-Backed Persistence, Lineage & M5/M6 Lookup
# ---------------------------------------------------------------------------
def test_traceable_criteria_and_file_backed_immutable_baseline(tmp_path):
    db_file = tmp_path / "test_baselines.db"
    engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    service = RequirementAnalysisService()
    prompt = "Summarize pasted text as JSON with title, summary and action_items."
    plan = service.analyze_requirements(prompt)

    # 1. Deterministic digests
    plan_repeat = service.analyze_requirements(prompt)
    assert plan.baseline_id == plan_repeat.baseline_id
    assert plan.baseline_digest == plan_repeat.baseline_digest

    # 2. Save in DB Session 1 & bind to workflow/revision
    db1 = SessionLocal()
    try:
        svc1 = RequirementBaselineService(db1)
        saved = svc1.save_immutable_baseline(
            original_text=plan.original_text,
            project_objective=plan.project_objective,
            clarification_answers=plan.clarification_answers,
            requirements=plan.requirements.model_dump(),
            acceptance_criteria=[ac.model_dump() for ac in plan.acceptance_criteria],
            edge_cases=[ec.model_dump() for ec in plan.edge_cases],
            test_scenarios=[ts.model_dump() for ts in plan.test_scenarios],
            plan_snapshot=plan.model_dump(),
        )
        svc1.bind_workflow_revision(saved.baseline_id, workflow_id="wf-100", revision_id="rev-1", expected_digest=saved.baseline_digest)

        # Reject binding altered/stale digest to same workflow/revision
        with pytest.raises(BaselineMutationError):
            svc1.bind_workflow_revision(saved.baseline_id, workflow_id="wf-100", revision_id="rev-1", expected_digest="stale_digest_xyz")
    finally:
        db1.close()

    # 3. Read back from fresh DB Session 2 (simulating process restart) for M6 & M5
    db2 = SessionLocal()
    try:
        svc2 = RequirementBaselineService(db2)
        # M6 RequirementsSource lookup
        orig_reqs = svc2.get_original_requirements(workflow_id="wf-100", revision_id="rev-1")
        assert orig_reqs.description == prompt
        assert len(orig_reqs.acceptance_criteria) == len(plan.acceptance_criteria)
        assert orig_reqs.baseline_id == plan.baseline_id

        # M5 StructuredRequirementsInput export
        m5_payload = svc2.get_structured_requirements_for_testing(workflow_id="wf-100", revision_id="rev-1")
        assert m5_payload["baseline_id"] == plan.baseline_id
        ac_ids = {ac["id"] for ac in m5_payload["acceptance_criteria"]}
        req_ids = {ac["requirement_id"] for ac in m5_payload["acceptance_criteria"]}
        assert all(ts["requirement_id"] in ac_ids or ts["requirement_id"] in req_ids for ts in m5_payload["test_scenarios"])

        # Unscoped/missing workflow lookup fails cleanly
        with pytest.raises(BaselineNotFoundError):
            svc2.get_original_requirements(workflow_id="wf-nonexistent", revision_id="rev-1")

        # Altered criterion creates distinct baseline_id with lineage
        altered_criteria = [ac.model_dump() for ac in plan.acceptance_criteria]
        altered_criteria[0]["criteria"] = "Modified criterion assertion text"
        amended = svc2.save_immutable_baseline(
            original_text=plan.original_text,
            project_objective=plan.project_objective,
            clarification_answers=plan.clarification_answers,
            requirements=plan.requirements.model_dump(),
            acceptance_criteria=altered_criteria,
            edge_cases=[ec.model_dump() for ec in plan.edge_cases],
            test_scenarios=[ts.model_dump() for ts in plan.test_scenarios],
            parent_baseline_id=plan.baseline_id,
        )
        assert amended.baseline_id != plan.baseline_id
        assert amended.baseline_digest != plan.baseline_digest
        assert amended.parent_baseline_id == plan.baseline_id
    finally:
        db2.close()
    engine.dispose()


def test_api_baseline_endpoints_and_catalog():
    """Verify HTTP /api/v1/agents/catalog, /analyze persistence, /baselines/bind, and /baselines lookup."""
    cat_res = client.get("/api/v1/agents/catalog")
    assert cat_res.status_code == 200
    cat_data = cat_res.json()
    assert "calculator" in cat_data["registered_tools"]
    assert "web_search" in cat_data["registered_tools"]
    assert "http_request" in cat_data["registered_tools"]

    analyze_res = client.post(
        "/api/v1/agents/analyze",
        json={"description": "Summarize pasted text as JSON with title, summary and action_items."},
    )
    assert analyze_res.status_code == 200
    plan_data = analyze_res.json()
    assert plan_data["status"] == "ready"
    assert plan_data["is_valid"] is True
    b_id = plan_data["baseline_id"]
    b_digest = plan_data["baseline_digest"]

    bind_res = client.post(
        "/api/v1/agents/baselines/bind",
        json={"baseline_id": b_id, "workflow_id": "api-wf-1", "revision_id": "api-rev-1", "baseline_digest": b_digest},
    )
    assert bind_res.status_code == 201

    read_res = client.get("/api/v1/agents/baselines/api-wf-1/api-rev-1")
    assert read_res.status_code == 200
    assert read_res.json()["baseline_id"] == b_id

    stale_res = client.get("/api/v1/agents/baselines/api-wf-1/api-rev-1?expected_digest=stale_bad_digest")
    assert stale_res.status_code == 409

    missing_res = client.get("/api/v1/agents/baselines/unknown-wf/rev-1")
    assert missing_res.status_code == 404


def test_exact_three_fields_colon_phrase_and_task_req_links(service):
    """Verify 'exactly three fields: title, summary, action_items' preserves all 3 fields & REQ links."""
    plan = service.analyze_requirements(
        "Summarize pasted text as JSON only with exactly three fields: title, summary, action_items."
    )
    assert plan.status == "ready"
    assert plan.is_valid is True
    assert plan.schema_version == "1.1.0"
    assert plan.contract_version == "1.1.0"
    llm = next(t for t in plan.tasks if t.component == "LLM")
    out = next(t for t in plan.tasks if t.component == "Output")
    assert llm.config["requiredFields"] == ["title", "summary", "action_items"]
    assert out.config["requiredFields"] == ["title", "summary", "action_items"]
    assert out.config["outputFormat"] == "json"
    for task in plan.tasks:
        assert len(task.requirement_ids) >= 1


def test_no_external_effects_echo_emits_exact_input_to_output(service):
    """Defect B/F: Explicit no-external-effects echo emits only Input -> Output and one named edge."""
    prompts = [
        "Build an echo workflow for pasted text in raw_text format with no Document Reader, no LLM, no tools, no Human Approval, and no external effects.",
        "Echo pasted user text directly in raw_text output with no external effects.",
        "Echo user input text verbatim to output.",
    ]
    for prompt in prompts:
        plan = service.analyze_requirements(prompt)
        assert plan.status == "ready"
        assert plan.plan_state == "ready"
        assert plan.is_valid is True
        assert [t.component for t in plan.tasks] == ["Input", "Output"]
        assert plan.required_components == ["Input", "Output"]
        assert plan.tasks[1].config["outputFormat"] == "raw_text"
        assert len(plan.connections) == 1
        conn = plan.connections[0]
        assert conn.id == "conn_T1_T2"
        assert conn.source == "T1" and conn.target == "T2"
        assert conn.source_handle == "output" and conn.target_handle == "input"
        assert conn.condition is None
        assert plan.tasks[0].requirement_ids == ["REQ-01"]
        assert plan.tasks[1].requirement_ids == ["REQ-02"]
        assert [r.requirement_id for r in plan.requirements.requirement_records] == ["REQ-01", "REQ-02"]
    explicit_excl_plan = service.analyze_requirements(prompts[0])
    excl_constraints = [c for c in explicit_excl_plan.requirements.typed_constraints if c.constraint_type == "restriction"]
    assert len(excl_constraints) == 1
    assert excl_constraints[0].target_field == "excluded_capabilities"
    assert set(excl_constraints[0].values) >= {"document_reader", "llm", "tools", "human_approval"}


def test_clarification_and_contradictions_emit_no_executable_tasks(service):
    """Defect A/C/D: needs_clarification & contradictory prompts never return ready or executable tasks."""
    non_ready_prompts = [
        "Help",
        "Make a bot",
        "Summarize pasted text as JSON only and plain text only.",
        "Echo user text without LLM and also use LLM to summarize it.",
        "Read uploaded PDF contract without Document Reader.",
        "Call external webhook with no external effects.",
    ]
    for prompt in non_ready_prompts:
        plan = service.analyze_requirements(prompt)
        assert plan.status == "needs_clarification", f"Expected non-ready for: {prompt}"
        assert plan.plan_state == "needs_clarification"
        assert plan.is_valid is False
        assert plan.tasks == []
        assert plan.steps == []
        assert plan.execution_plan == []
        assert plan.connections == []
        assert len(plan.clarification_questions) >= 1


def test_csv_amount_boundary_emits_both_branch_connections(service):
    """Verify named CSV 'amount > 120' emits Condition and both 'true' and 'false' connection edges."""
    plan = service.analyze_requirements("Filter uploaded CSV rows where amount > 120 and return the results.")
    assert plan.status == "ready"
    cond = next(t for t in plan.tasks if t.component == "Condition")
    assert cond.config["leftOperand"] == "amount"
    assert cond.config["operator"] == "greater_than"
    assert cond.config["rightOperand"] == 120
    assert cond.branch_conditions == {"true": "T5", "false": "T5"}
    branch_conns = {c.condition: (c.source_handle, c.target_handle) for c in plan.connections if c.source == cond.task_id}
    assert branch_conns == {"true": ("true", "input"), "false": ("false", "input")}


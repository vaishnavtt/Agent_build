# Member 3 Baseline Preservation Handoff (`Member 2` → `Member 3`)

- **Verified Member 3 Branch / SHA:** `origin/feat/member-3-workflow-generation` @ `4995afc97d15ab56a0dbc06e7f3da68554238f4d`
- **Verified Producer Response Reused:** `evidence/member-2/corrected_ready_echo.json` (`baseline_id: "bl-cfcce7d439f725a5"`, `baseline_digest: "cfcce7d439f725a5a315a03369d4c3814c0ba5f8892450b7f4fa3f1afebf9959"`) & `evidence/member-2/contradictory_response.json`

---

## 1. Verified Alignment (`Member 3` @ `4995afc`)

Member 3 already enforces and preserves Member 2's contract cleanly:
1. **Strict Schema & Readiness Gate (`member2_ingress.py`):**
   - `official_schema_errors(echo_plan)` -> `[]`
   - `prepare_official_plan(echo_plan)` extracts `requirements_baseline: {"baseline_id": "bl-cfcce7d439f725a5", "baseline_digest": "cfcce7d439f725a5a315a03369d4c3814c0ba5f8892450b7f4fa3f1afebf9959"}` matching `RequirementsBaselineReference` (`^bl-[0-9a-f]{16}$`, `^[0-9a-f]{64}$`) and preserves exact edge `conn_T1_T2` (`output` -> `input`).
   - Non-ready Contradictory plan is rejected at `POST /api/v1/workflows/generate` with **HTTP `422` `EXECUTION_PLAN_NOT_READY`** (`clarification_count: 1`, `validation_error_count: 1`).
2. **In-Process Graph & Round-Trip Preservation Verified:**
   - `WorkflowGenerator.generate(prepared, explicit_connections=connections)` -> `workflow.requirements_baseline` matches `prepared["requirements_baseline"]`.
   - `to_workflow_definition` / `from_workflow_definition`, `to_react_flow` / `from_react_flow`, and `modifier.update_node_config` all preserve the identical `requirements_baseline` in `metadata["requirements_baseline"]` and root carrier without mutating it.
3. **Fail-Closed Public Persistence Gate (`_require_authoritative_baseline_verification`):**
   - `POST /api/v1/workflows/generate` currently returns **HTTP `503` `BASELINE_VERIFICATION_UNAVAILABLE`** on Echo because Member 1 authoritative verification is not yet present.

---

## 2. Remaining Cross-Member Binding Required from Member 3 (Do Not Edit by Member 2)

1. Once Member 1 ships authoritative baseline registration/lookup (`member1_baseline_interface_handoff.md`), replace `_require_authoritative_baseline_verification()` stub in `backend/app/api/v1/endpoints/workflows.py` with a live Member 1 lookup verifying `(baseline_id, baseline_digest)` authority and ownership.
2. When Member 3's save flow calls Member 1 `POST /api/v1/workflows` / `PUT /api/v1/workflows/{id}`, forward `requirements_baseline` so `workflow_baseline_bindings` (or Member 1's revision baseline column) is populated automatically on save (`workflow_baseline_bindings` is `0` for public `/workflows/generate` right now because `/workflows/generate` returns `WorkflowCreate` unsaved).
3. Propagate/preserve `requirements` / `acceptance_criteria` references alongside `requirements_baseline` (via Member 1 lookup by `baseline_id`/`revision_id`), without regenerating criteria or mutating `baseline_digest`.

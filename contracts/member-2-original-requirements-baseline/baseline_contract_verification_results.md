# Original Requirements Baseline Contract Verification Results

- **Producer Branch:** `member-2` (Base audited commit: `87eaa34f368c8adda1f610d55cd708f0f7f9811b`)
- **Execution-Plan Compatibility Version:** `1.1.0` (`shared/execution_plan.schema.json`)
- **Baseline Producer Schema Version:** `1.0.0` (`OriginalRequirementsBaselinePayload`)

---

## 1. Automated Test Results

| Suite | Command | Result | Scope |
|---|---|---|---|
| **Backend Pytest Suite** | `python -B -m pytest backend/tests -v -p no:cacheprovider` | **`80 passed in 11.46s`** (exit code `0`) | Includes all 7 new tests in `backend/tests/test_original_requirements_baseline.py` plus all 73 existing unit/API/validation/Gemini/regression tests. |
| **Frontend Handoff Suite** | `node --experimental-strip-types --test tests/handoff.test.mjs` | **`5/5 passed`** (exit code `0`) | Verified stale-input invalidation, ready gating, DTO forwarding, 422 rejection handling, and empty workflow rejection. |

---

## 2. Live API & Cross-Member Contract Checks

| Check | Target Commit / Source | Outcome | Evidence |
|---|---|---|---|
| Exported Schema & Registration Payload Validation | `OriginalRequirementsBaselinePayload.model_json_schema()` | **PASS** | `baseline_registration_request.json` validated cleanly against `original_requirements_baseline.schema.json`; `baseline_id="bl-cfcce7d439f725a5"`, `baseline_digest="cfcce7d439f725a5a315a03369d4c3814c0ba5f8892450b7f4fa3f1afebf9959"`, `baseline_authority="local_compatibility_only"`. |
| Ready Echo Live Capture | `evidence/member-2/corrected_ready_echo.json` | **PASS** | HTTP `200`, `status="ready"`, `is_valid=True`, `tasks=[Input, Output]`, `connections=[conn_T1_T2]`, `REQ-01`/`REQ-02`, `AC1`/`AC2`, `CON-01`/`CON-02`. |
| Contradictory Live Capture | `evidence/member-2/contradictory_response.json` | **PASS** | HTTP `200`, `status="needs_clarification"`, `is_valid=False`, `tasks=[]`, `connections=[]`, `Q_C1`. |
| Member 1 Authoritative Baseline Endpoints | `origin/feat/m2-backend-workflow-crud` @ `6165c83ab765adb70c867e75657fb1a15226243e` | **BLOCKED** | Inspected `backend/app/api/v1/router.py` (`has_m1_baselines = False`); no baseline models or register/retrieve endpoints exist yet on M1. |
| Local M2 Compatibility Store Bind & Lookup | `POST /api/v1/agents/baselines/bind`, `GET /api/v1/agents/baselines/...` | **PASS** (`local_compatibility_only`) | HTTP `201` bind & HTTP `200` lookup captured in `baseline_registration_actual_response.json` and `baseline_retrieval_actual_response.json`. |
| Member 3 Official Schema & Generator Carrier | `origin/feat/member-3-workflow-generation` @ `4995afc97d15ab56a0dbc06e7f3da68554238f4d` | **PASS** (in-process) / **FAIL-CLOSED 503** (public HTTP) | `official_schema_errors(echo)=[]`; `prepare_official_plan` + `WorkflowGenerator.generate` + canonical/ReactFlow/modifier round trips all preserve exact `requirements_baseline` and edge `conn_T1_T2`. Public `POST /api/v1/workflows/generate` returns HTTP `503 BASELINE_VERIFICATION_UNAVAILABLE` on Echo (awaiting M1) and HTTP `422 EXECUTION_PLAN_NOT_READY` on Contradictory. |
| Member 5 Consumer Schema | `origin/member-5` @ `a114aee5c0e9ee0ca1f89d36e9758d4ad16d283` | **PASS** | `StructuredRequirementsInput.model_validate` accepted local baseline readback cleanly (`criteria_ids=['AC1', 'AC2']`). |
| Member 6 Repair Consumer Envelope | `origin/feature/member6-self-repair` @ `52b0e5d87d5285bfc5f2aad6d57527a193508fdf` | **PASS** (shape check) | Canonical `metadata["requirements_baseline"]` from M3 matches M6 `_baseline` exact key set `{"baseline_id", "baseline_digest"}`. Production `RequirementsSource` awaits M1. |

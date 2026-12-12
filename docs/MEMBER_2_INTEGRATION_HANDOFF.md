# Member 2 Final Integration & Authoritative Baseline Handoff

- **Member 2 Role:** AI Requirement Analysis & Agent Architect
- **Working Integration Branch:** `integration/member2-fixes`
- **Common Integration Base:** `integration/assembly-dec10` (checkpoint `d1a998a7fc31299859811c1c2432099f918830b6`, HEAD `4e0fd3c`)
- **Original Member 2 Published Branch:** `member-2` (`1ad5aeee4a27d296610ea95ffc4bcfe18244d5e7` / `4d98a026a8ee930768a5a636dab510a5e75904fc`)
- **Milestone Targets:** December 14, 2026 (Authorized Echo Milestone) / December 18, 2026 (Final Release)

---

## 1. What Was Already Integrated vs. What Was Completed on `integration/member2-fixes`

### Already Present on `integration/assembly-dec10` (`4e0fd3c`)
- `backend/app/schemas/requirement_analysis.py` (`ExecutionPlanResponse` `1.1.0`, `OriginalRequirementsBaselinePayload` `1.0.0`, `BaselineReference`)
- `backend/app/services/requirement_analysis_service.py` (7-node LangGraph planner, offline deterministic mode, strict validation, contradiction blocking)
- `backend/app/core/gemini_client.py` (modern `google-genai` SDK boundary + redaction + safe fallback)
- `backend/app/services/tool_catalog.py` (registered tools & protected external capabilities)
- `backend/app/services/baseline_payload.py` (pure UTF-8 canonical JSON, `compute_sha256`, `compute_baseline_digests`, `build_original_requirements_baseline_payload`)
- `backend/app/api/v1/endpoints/official_generation.py` & `backend/app/services/official_plan_assembly.py` (`POST /api/v1/workflows/generate`)

### Completed in `integration/member2-fixes` (Member 2 Only — Zero Competing DB Persistence)
1. **Default Mockable Provider Path (`backend/app/services/requirement_analysis_service.py`):** Updated `RequirementAnalysisService.analyze_requirements(..., *, offline: bool = False)` default from `True` to `False` so standard callers and mocked Gemini integration work properly while `official_plan_assembly.analyze_offline` continues passing `offline=True` explicitly.
2. **Gemini Config Alignment (`backend/app/core/config.py`):** Added `GEMINI_REQUEST_TIMEOUT_SECONDS`, `GEMINI_MAX_RETRIES`, `SUPPORTED_GEMINI_MODELS`, and `GEMINI_DEFAULT_MODEL="gemini-2.5-flash"` (keeping `GEMINI_DIAGNOSIS_MODEL=""` untouched for Member 6).
3. **Agreed Baseline Integration Seam (`backend/app/services/baseline_payload.py`):**
   - Added `AuthorizedPlanSource` (`Protocol`: `read(request: Request, baseline_id: str, baseline_digest: str) -> Optional[ExecutionPlanResponse]`) structurally compatible with `official_generation.AuthorizedPlanReader`.
   - Added `BaselineReferenceError`, `BaselineMutationError`, `validate_baseline_reference`, `extract_baseline_reference_from_flat_dto`, `extract_baseline_reference_from_react_flow`, `extract_baseline_reference_from_canonical_graph`, `assert_baseline_preserved_across_stages`.
   - Added `verify_plan_digest_integrity`, `build_authoritative_registration_envelope`, `verify_authorized_plan_readback` (enforcing untouched `1.1.0` / `1.0.0` plans, immutable `REQ-*` and `AC*` IDs, zero digest recalculation on readback, zero criteria regeneration).
   - Added `project_member5_structured_requirements`, `to_member5_structured_requirements_input` (`app.schemas.testing.StructuredRequirementsInput`), `project_member6_original_requirements`, `to_member6_original_requirements` (`app.services.repair.diagnosis.OriginalRequirements`), and fail-closed `Member1AuthorizedPlanAdapter` (`AuthorizedPlanSource` / `AuthorizedPlanReader` adapter).
4. **Member 2 Regression & Integration Tests:**
   - Transferred `backend/tests/test_strict_plan_validation.py` and `backend/tests/test_gemini_modern_boundary.py`.
   - Adapted `backend/tests/test_requirements_baseline_graph_preservation.py` directly against `app.services.workflow.generator` + `prepare_official_plan`.
   - Added `backend/tests/test_member2_authoritative_integration.py` covering Echo `1.1.0` + `1.0.0`, contradictions (`422`), fail-closed `503`, `AuthorizedPlanSource.read(...)` end-to-end (`201`, repeat reads, restart-safe SQLite readback, `403` cross-owner denial, `404` missing, `409` tamper), real Member 5/6 model projections (`StructuredRequirementsInput`, `OriginalRequirements`, `consumer_adapter._baseline`), and real `/api/v1/workflows` SQLite persistence gap verification.

---

## 2. Fail-Closed Guarantees Preserved
- Contradictory plans (`Echo user text without LLM and also use LLM to summarize it.`) and underspecified clarification requests return `status="needs_clarification"`, empty `tasks=[]`, `connections=[]`, raise `BaselineReferenceError` on registration envelope construction, and return **HTTP `422`** from `POST /api/v1/workflows/generate`.
- Valid `ready` plans return **HTTP `503 BASELINE_VERIFICATION_UNAVAILABLE`** when `app.state.authorized_plan_reader` is unconfigured.
- No competing baseline SQLite tables or second Alembic chain were introduced on `integration/member2-fixes`.

---

## 3. Cross-Member Interface Verification & Remaining Blockers

| Dependency | Responsible Owner | Current Status on `integration/assembly-dec10` (`4e0fd3c`) | Interface & Required Action |
|---|---|---|---|
| **M1 Authoritative Baseline Persistence, Registration & Readback** | **Member 1** | **Blocked on integration branch** (`origin/integration/member1-fixes` @ `3c035d8` adds `executions` & `003..005` + Supabase Auth, but lacks `requirement_baselines`, `POST /api/v1/baselines`, and `app.state.authorized_plan_reader`; M1 baseline work on `feat/m2-backend-workflow-crud` is uncommitted/unmerged) | Mount M1 `requirement_baselines` + `workflow_baseline_bindings`, `POST /api/v1/baselines`, `GET /api/v1/workflows/{id}/revisions/{rev}/baseline`, preserve `requirements_baseline` in `WorkflowCreate`/`WorkflowRead`/revisions, and wire `app.state.authorized_plan_reader` returning an object with `.model_dump(mode="json") -> dict` compatible with `AuthorizedPlanSource.read(request, baseline_id, baseline_digest)` & `official_plan_assembly.generate_verified_plan`. **Note:** Because `origin/integration/member1-fixes` uses Alembic revisions `003`–`005`, M1's baseline migration must be renumbered `006` (`down_revision = '005_execution_claim_and_receipt_fields'`) when merged. |
| **M3 Official Generation, Save & Frontend** | **Member 3** | **Internal composition verified; public route fail-closed at M1 boundary** (`official_generation.py` & `WorkflowGenerator` pass) | Expected protocol mismatch noted: `official_generation.py` checks `app.state.authorized_plan_reader` (`AuthorizedPlanReader`), while M2/M1 handoffs name `AuthorizedPlanSource` (`authorized_plan_reader` attribute). Also `generate_verified_plan` calls `authorized_plan.model_dump(mode="json")`, so M1's reader must return `ExecutionPlanResponse` or a dict-wrapper implementing `.model_dump(mode="json")`. Save-time workflow persistence and protected frontend files still depend on M1/M3 integration. |
| **M4 Durable Scoped Execution & Receipts** | **Member 4** | **Blocked by upstream M1/M4 persistence** | Execute persisted authorized Echo revision with server-issued idempotency key and persist restart-safe terminal receipt/logs tied to `(workflow_id, revision_id)`. |
| **M5 Criteria Consumer & Assertions** | **Member 5** | **Contract compatible in isolation; blocked on M1/M4 runtime** | Consume `project_member5_structured_requirements` / M1 scoped baseline lookup preserving untouched `REQ-*` and `AC*` IDs; persist revision/run/digest-bound assertions for Dec 14 milestone. |
| **M6 Recovery Original Requirements** | **Member 6** | **Contract compatible in isolation; repair bindings unconfigured** | Bind `RequirementsSource.get_original_requirements(workflow_id, revision_id)` to M1 authoritative scoped lookup and retain immutable `metadata.requirements_baseline` and `OriginalRequirementsRecord` criteria without regeneration. |

---

## 4. December 14 Authorized Echo Milestone Status
- **Verified on `integration/member2-fixes`:** Official Echo `1.1.0` plan (`REQ-01`/`REQ-02`, `AC1`/`AC2`), canonical UTF-8 SHA-256 `1.0.0` baseline (`bl-cfcce7d439f725a5`), Member 3 two-node `Input -> Output` graph generation with `output -> input` and `raw_text`, fail-closed `422`/`503` protections, and harness-simulated `AuthorizedPlanSource` readback (`201`, repeat reads, restart-safe SQLite readback, `403` denial, `409` tamper).
- **Still Blocked Upstream:** True end-to-end production milestone (M1 persisted workflow + immutable revision + baseline DB binding, M4 durable server-issued execution receipt, and M5 persisted assertions tied to that run) remains **BLOCKED** pending Member 1, Member 3 save integration, Member 4, and Member 5 upstream merges into `integration/assembly-dec10`.

### Detailed Interface & Persistence Gaps Observed (M1 / M2 / M3)
- **Canonical Reference Invariant (2 Keys Strictly):** `canonical_workflow.RequirementsBaselineReference` (`extra="forbid"`), `frontend/src/utils/workflowGeneration.ts` (`baseline()`), and Member 6 `repair/consumer_adapter.py:_baseline()` strictly enforce ONLY `{"baseline_id", "baseline_digest"}` in `requirements_baseline` / `metadata.requirements_baseline`. `baseline_schema_version` (`1.0.0`) and immutable `REQ-*` / `AC*` records are stored in the authoritative baseline record and retrieved by `(baseline_id, baseline_digest)` so canonical graphs remain backward/forward compatible.
- **Persistence Gap Across Common App & `origin/integration/member1-fixes` (`3c035d8`):** `backend/app/schemas/workflow.py` (`WorkflowCreate`, `WorkflowRead`) and `backend/app/models/workflow.py` (`WorkflowModel`, `WorkflowRevisionModel` on `member1-fixes`) omit `requirements_baseline`; `POST /api/v1/workflows` currently drops `requirements_baseline` returned by Member 3's `WorkflowGenerator` / `official_generation` (`canonical_workflow.WorkflowCreate`), and neither `POST /api/v1/baselines` nor `app.state.authorized_plan_reader` is mounted.

---

### Final Verification Results

- **Focused Member 2 & Integration Suite:** `50 passed in 6.57s` (exit code `0`)
- **Full Backend Suite:** `481 passed, 2 skipped in 11.29s` (exit code `0`)
- **Verification Branch:** `integration/member2-fixes`
- **Skipped Tests Note:** The two skipped tests are the existing upstream skips in `backend/tests/test_member6_evidence_preparation.py` (`test_published_failed_receipt_scope_and_non_equivalent_code` and `test_published_rerun_evidence_requires_exact_snapshot_case_and_definition`).

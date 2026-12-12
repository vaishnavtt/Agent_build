# Member 2 Final Integration & Authoritative Baseline Handoff

- **Member 2 Role:** AI Requirement Analysis & Agent Architect
- **Working Integration Branch:** `integration/member2-fixes`
- **Common Integration Base:** `integration/assembly-dec10` (checkpoint `d1a998a7fc31299859811c1c2432099f918830b6`, HEAD `4e0fd3c`)
- **Original Member 2 Published Branch:** `member-2` (`1ad5aeee4a27d296610ea95ffc4bcfe18244d5e7` / `4d98a026a8ee930768a5a636dab510a5e75904fc`)
- **Milestone Targets:** December 14, 2026 (Authorized Echo Milestone) / December 18, 2026 (Final Release)

### Latest Verified Remote Branch SHAs (`git fetch --all --prune`)
| Branch | Verified Remote SHA | Summary |
|---|---|---|
| `origin/integration/member1-fixes` | `3c035d8471260990b882747024d32d00f8b5e82c` | Execution claim/receipt fields (`005`) + Supabase JWT auth; **no baseline tables/routes yet** |
| `origin/integration/member2-fixes` | `b5b82c5374f2501cf830affa1164cefa2f06fc4e` *(parent of this doc update)* | M1 adapter hardening (`_extract_snapshot_dict`, pre/post-validation gates), M5/M6 projections, 482/482 non-skipped backend tests |
| `origin/integration/member3-fixes` | `a84d3b8f3fd7246704fd0f8032b3fd290a4f2396` | Frontend generation & canonical carrier |
| `origin/integration/member4-fixes` | `65c12776c576cf15a57b5600a9764044b5bb9e9c` | Wired `member4_authorized_execution` routes & M1 bindings (`df6cd81`/`65c1277`) on M4 branch; **not yet merged into `assembly-dec10`** |
| `origin/integration/member5-fixes` | `9993b2ab1e07f1fb589185e10519ea7383039d84` | Reliability lab evidence & readiness fixes |
| `origin/integration/member6-fixes` | `333c7e7700de4d4fd86f0ebbfc18f9cf574341f5` | Receipt-backed repair verification (merged at `4e0fd3c`) |
| `origin/integration/assembly-dec10` | `4e0fd3cff9b7c6bb6eb90498697252051949a927` | Common integration target (`d1a998a` in ancestry) |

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
   - Hardened `Member1AuthorizedPlanAdapter.read` (`b5b82c5`) against malformed, corrupted, incomplete, or non-ready stored snapshots:
     1. `_extract_snapshot_dict(stored)` safely handles JSON strings, nested string `plan_snapshot` payloads, Pydantic models, and mappings.
     2. Malformed JSON strings, non-object JSON (lists/scalars), and unsupported snapshot types are rejected with `PermissionError`.
     3. Raw snapshot readiness is checked before Pydantic validation (preventing default/alias backfill from silently repairing corrupted fields).
     4. Required `schema_version == "1.1.0"` and `contract_version == "1.1.0"` are validated.
     5. `status` and `plan_state` must both equal `"ready"`.
     6. `is_valid` must strictly be `True`.
     7. `contradictions`, `validation_errors`, and `unsupported_capabilities` must be empty.
     8. `tasks` must be a non-empty list.
     9. `project_objective` must be a non-empty string.
     10. Post-validation readiness, `baseline_id`/`baseline_digest`, and SHA-256 `verify_plan_digest_integrity` are rechecked.
     11. Existing HTTP error behavior is preserved (`503` unconfigured reader, `403` cross-owner / invalid snapshot, `404` missing baseline, `409` plan mismatch).
     12. Database outages and lookup programming exceptions are never masked as `PermissionError`.
4. **Member 2 Regression & Integration Tests:**
   - Transferred `backend/tests/test_strict_plan_validation.py` and `backend/tests/test_gemini_modern_boundary.py`.
   - Adapted `backend/tests/test_requirements_baseline_graph_preservation.py` directly against `app.services.workflow.generator` + `prepare_official_plan`.
   - Added `backend/tests/test_member2_authoritative_integration.py` covering Echo `1.1.0` + `1.0.0`, contradictions (`422`), fail-closed `503`, `AuthorizedPlanSource.read(...)` end-to-end (`201`, repeat reads, restart-safe SQLite readback, `403` cross-owner denial, `404` missing, `409` tamper), real Member 5/6 model projections (`StructuredRequirementsInput`, `OriginalRequirements`, `consumer_adapter._baseline`), real `/api/v1/workflows` SQLite persistence gap verification (`test_8`), and snapshot hardening regression coverage (`test_9_authorized_plan_adapter_hardening_rejects_corrupt_and_nonready_snapshots`).

---

## 2. Fail-Closed Guarantees Preserved
- Contradictory plans (`Echo user text without LLM and also use LLM to summarize it.`) and underspecified clarification requests return `status="needs_clarification"`, empty `tasks=[]`, `connections=[]`, raise `BaselineReferenceError` on registration envelope construction, and return **HTTP `422`** from `POST /api/v1/workflows/generate`.
- Valid `ready` plans return **HTTP `503 BASELINE_VERIFICATION_UNAVAILABLE`** when `app.state.authorized_plan_reader` is unconfigured.
- No competing baseline SQLite tables or second Alembic chain were introduced on `integration/member2-fixes`.

---

## 3. Cross-Member Interface Verification & Remaining Blockers

| Dependency | Responsible Owner | Current Status on `integration/assembly-dec10` (`4e0fd3c`) | Interface & Required Action |
|---|---|---|---|
| **M1 Authoritative Baseline Persistence, Registration & Readback** | **Member 1** | **Blocked on `origin/integration/member1-fixes` (`3c035d8`) & `integration/assembly-dec10` (`4e0fd3c`)** (`3c035d8` adds Supabase JWT auth, `workflow_revisions`, `executions`, and migrations `003`–`005`, but **lacks** `RequirementBaselineModel`, `WorkflowBaselineBindingModel`, migration `006`, baseline endpoints, workflow/revision `requirements_baseline`, and `app.state.authorized_plan_reader`; Alan's baseline prototype remains uncommitted on local `feat/m2-backend-workflow-crud`) | Implement & push onto `integration/member1-fixes`: (1) `RequirementBaselineModel` & `WorkflowBaselineBindingModel` in `backend/app/models/workflow.py`, (2) Alembic `006_immutable_requirements_baseline` (`down_revision = "005_execution_claim_and_receipt_fields"`), (3) `POST /api/v1/baselines`, `GET /api/v1/baselines/{baseline_id}`, `GET /api/v1/workflows/{workflow_id}/revisions/{revision_id}/baseline`, (4) `requirements_baseline` in `schemas/workflow.py` (`WorkflowBase`/`Create`/`Update`/`Read`/`RevisionRead`) & `WorkflowService` (`create_workflow`, `update_workflow`, `promote_revision`, `restore_revision`), and (5) `app.state.authorized_plan_reader` in `backend/app/main.py` using `Member1AuthorizedPlanAdapter` (returning `ExecutionPlanResponse` `1.1.0` with `.model_dump(mode="json")`). |
| **M3 Official Generation, Save & Frontend** | **Member 3** | **In-memory DTO / React Flow / canonical graph verified; save/reload blocked at M1 persistence** (`WorkflowGenerator` passes; `POST /api/v1/workflows/generate` fails closed with `503`) | Keep `official_generation.py` `app.state.authorized_plan_reader` (`AuthorizedPlanReader`) aligned with `AuthorizedPlanSource.read(request, baseline_id, baseline_digest)` and test `POST /api/v1/workflows/generate` → `POST /api/v1/workflows` → reload → revision updates once Member 1 adds `requirements_baseline` persistence. |
| **M4 Durable Scoped Execution & Receipts** | **Member 4** (plus **Member 1** PATCH immutability fix) | **Published on `origin/integration/member4-fixes` (`65c1277`), NOT yet merged into `integration/assembly-dec10` (`4e0fd3c`)** | On M4's branch (`df6cd81`, `65c1277`), Member 4 merged `integration/member1-fixes` (`3c035d8`), added `member4_authorized_execution.py` + `member4_execution_bindings.py` + `backend/app/engine/*`, and documented an M1-owned strict `xfail` where `PATCH` still permits ordinary owners to overwrite terminal receipts. In the common `assembly-dec10` application (`router.py`), M4's authorized execution routes are **absent**, and durable production receipts are **not verified** in `assembly-dec10`. Requires merging M4 + M1 baseline/immutability fixes into `assembly-dec10`. |
| **M5 Criteria Consumer & Assertions** | **Member 5** | **Schema-verified via `to_member5_structured_requirements_input`; runtime blocked on M1/M4** (`origin/integration/member5-fixes` @ `9993b2a`) | Load authoritative `StructuredRequirementsInput` via Member 1 scoped retrieval and bind persisted assertion outcomes to `(workflow_id, revision_id, baseline_digest)`. |
| **M6 Recovery Original Requirements** | **Member 6** | **Dataclass & canonical `_baseline()` verified (`to_member6_original_requirements`); live `RequirementsSource` unbound** (`origin/integration/member6-fixes` @ `333c7e7`) | Wire `RequirementsSource.get_original_requirements(workflow_id, revision_id)` in `backend/app/services/repair/integration.py` to Member 1's authoritative scoped lookup without regenerating criteria. |

---

## 4. December 14 Authorized Echo Milestone Status
- **Verified on `integration/member2-fixes`:** Official Echo `1.1.0` plan (`REQ-01`/`REQ-02`, `AC1`/`AC2`), canonical UTF-8 SHA-256 `1.0.0` baseline (`bl-cfcce7d439f725a5`), Member 3 two-node `Input -> Output` graph generation with `output -> input` and `raw_text`, fail-closed `422`/`503` protections, and harness-simulated `AuthorizedPlanSource` readback (`201`, repeat reads, restart-safe SQLite readback, `403` denial, `409` tamper).
- **Still Blocked Upstream:** True end-to-end production milestone (M1 persisted workflow + immutable revision + baseline DB binding, M4 durable server-issued execution receipt, and M5 persisted assertions tied to that run) remains **BLOCKED** pending Member 1, Member 3 save integration, Member 4, and Member 5 upstream merges into `integration/assembly-dec10`.

### Detailed Interface & Persistence Gaps Observed (M1 / M2 / M3)
- **Canonical Reference Invariant (2 Keys Strictly):** `canonical_workflow.RequirementsBaselineReference` (`extra="forbid"`), `frontend/src/utils/workflowGeneration.ts` (`baseline()`), and Member 6 `repair/consumer_adapter.py:_baseline()` strictly enforce ONLY `{"baseline_id", "baseline_digest"}` in `requirements_baseline` / `metadata.requirements_baseline`. `baseline_schema_version` (`1.0.0`) and immutable `REQ-*` / `AC*` records are stored in the authoritative baseline record and retrieved by `(baseline_id, baseline_digest)` so canonical graphs remain backward/forward compatible.
- **Persistence Gap Across Common App & `origin/integration/member1-fixes` (`3c035d8`):** `backend/app/schemas/workflow.py` (`WorkflowCreate`, `WorkflowRead`) and `backend/app/models/workflow.py` (`WorkflowModel`, `WorkflowRevisionModel` on `member1-fixes`) omit `requirements_baseline`; `POST /api/v1/workflows` currently drops `requirements_baseline` returned by Member 3's `WorkflowGenerator` / `official_generation` (`canonical_workflow.WorkflowCreate`), and neither `POST /api/v1/baselines` nor `app.state.authorized_plan_reader` is mounted.

---

### Final Verification Results

- **Focused Suite (`b5b82c5374f2501cf830affa1164cefa2f06fc4e`):** `python -B -m pytest backend/tests/test_member2_authoritative_integration.py backend/tests/test_official_plan_assembly.py backend/tests/test_strict_plan_validation.py -q -p no:cacheprovider` → **`24 passed in 7.48s`** (`exit code 0`)
- **Full Backend Suite (`b5b82c5374f2501cf830affa1164cefa2f06fc4e`):** `python -B -m pytest backend/tests -q -p no:cacheprovider` → **`482 passed, 2 skipped in 12.66s`** (`exit code 0`)
- **Diff & Hygiene Check:** `git diff --check` passed (`exit code 0`)
- **Verification Layer Separation:**
  - *Completed Member 2 implementation (`9ad42ee`, `a813ad2`, `b5b82c5`):* Schema `1.1.0`/`1.0.0` planners & envelopes, canonical UTF-8 SHA-256 verification, `AuthorizedPlanSource` / `Member1AuthorizedPlanAdapter` defensive hardening, Member 5/6 model projections, and strict workflow graph validation.
  - *Locally verified functionality:* Official Echo `1.1.0` + `1.0.0`, strict component/DAG/approval validation (`test_strict_plan_validation.py`), Gemini SDK boundary (`test_gemini_modern_boundary.py`), canonical `metadata.requirements_baseline` graph preservation (`test_requirements_baseline_graph_preservation.py`), and `test_9_authorized_plan_adapter_hardening_rejects_corrupt_and_nonready_snapshots`.
  - *Isolated / simulated integration verification:* Simulated SQLite test-harness `AuthorizedPlanSource` & `Member1AuthorizedPlanAdapter` runs (`test_4`, `test_7`, `test_9`) verifying `201`, repeat/restart readback, `403`, `404`, `409`, and outage non-masking.
  - *Production functionality still blocked by upstream dependencies:* Real common-app checks (`test_8`) confirm `/api/v1/baselines/{id}` returns `404`, `/api/v1/workflows/generate` fails closed with `503` (unwired `app.state.authorized_plan_reader`), and `WorkflowRead` drops `requirements_baseline`; full production DB-backed Echo persistence (M1), save/reload/revision binding (M1/M3), durable receipts (M4), persisted assertions (M5), and live `RequirementsSource` lookup (M6) remain **BLOCKED** pending upstream merges.
- **Verification Branch:** `integration/member2-fixes` (latest hardened code commit: `b5b82c5374f2501cf830affa1164cefa2f06fc4e`)
- **Skipped Tests Note:** The two skipped tests are the existing upstream skips in `backend/tests/test_member6_evidence_preparation.py` (`test_published_failed_receipt_scope_and_non_equivalent_code` and `test_published_rerun_evidence_requires_exact_snapshot_case_and_definition`).

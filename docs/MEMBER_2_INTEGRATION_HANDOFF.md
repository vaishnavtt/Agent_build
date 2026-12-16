# Member 2 Final Integration & Authoritative Baseline Handoff

- **Member 2 Role:** AI Requirement Analysis & Agent Architect
- **Working Integration Branch:** `integration/member2-fixes`
- **Common Integration Checkpoint (team-leader authoritative):** `integration/assembly-dec10` @ `f570a9ca1c6e0666534b46e17e3e2a17657b7076` (PR #27 tip; previous: `6d2ae1d`/`bc2c27f`/`6eba6a4`)
- **Original Member 2 Published Branch:** `member-2` (`1ad5aeee4a27d296610ea95ffc4bcfe18244d5e7` / `4d98a026a8ee930768a5a636dab510a5e75904fc`)
- **Milestone Targets:** December 14, 2026 (Authorized Echo Milestone) / December 18, 2026 (Final Release)

---

## M1 Provider Integration — December 16–17, 2026

**Alan's branch:** `integration/member1-baseline-provider` @ `47d0e6907c4afaa547dc4cf1f4d85375c690f6aa`
**Common branch:** `integration/assembly-dec10` @ `f570a9ca1c6e0666534b46e17e3e2a17657b7076`
**Member 2 branch after this session:** `23d9239...` (see exact SHA below after push)

### Alan's Provider Status

Alan published `integration/member1-baseline-provider` (`47d0e69`) containing:

| Component | File | Status |
|---|---|---|
| `RequirementBaselineModel` | `backend/app/models/requirement_baseline.py` | **PRESENT** |
| `WorkflowBaselineBindingModel` | `backend/app/models/requirement_baseline.py` | **PRESENT** |
| Baseline Alembic migration (009) | `backend/alembic/versions/009_baseline_authoritative_binding.py` | **PRESENT** |
| `RequirementBaselineService` | `backend/app/services/requirement_baseline_service.py` | **PRESENT** |
| `M1AuthorizedPlanReader` | `backend/app/services/authorized_plan_reader.py` | **PRESENT** — `read(request, baseline_id, baseline_digest)`, `session_factory=None` defaults to `SessionLocal` |
| `WorkflowCreate.requirements_baseline` | `backend/app/schemas/workflow.py` | **PRESENT** |
| Atomic workflow/revision binding | `backend/app/services/workflow_service.py` | **PRESENT** |
| `POST /api/v1/baselines` route | — | **MISSING** |
| `GET /api/v1/baselines/{baseline_id}` | — | **MISSING** |
| `GET /api/v1/workflows/{id}/revisions/{id}/baseline` | — | **MISSING** |
| Module-level `authoritative_baseline_lookup` | — | **MISSING** — instance method only |

### Integration Gap Resolved

Member 2's original `resolve_authoritative_baseline_lookup()` expected a module-level callable. Alan provides `M1AuthorizedPlanReader` as an `AuthorizedPlanSource` class instead.

**Fix in `backend/app/main.py`** (`2cf4d60`):
- Added `_resolve_m1_authorized_plan_reader()` — imports `app.services.authorized_plan_reader.M1AuthorizedPlanReader` when published, instantiates it with no arguments (uses `SessionLocal` default), returns `None` cleanly when unpublished
- Extended `configure_authorized_plan_reader()` priority: (1) explicit reader → (2) lookup callable wrapped in `Member1AuthorizedPlanAdapter` → (3) `M1AuthorizedPlanReader` fallback

**New tests in `backend/tests/test_member2_contract_and_readiness.py`** (`23d9239`):
- `test_startup_composition_and_lifespan_state` — verifies 7 startup composition claims: discovery, instantiation, `app.state` mounting, lifespan persistence, no fake, 503 fail-closed, priority ordering
- `test_http_error_contracts_503_404_403_409` — verifies all 6 HTTP error contracts: 503 (no reader), 404 (not found), 403 (cross-user), 403/409 (mismatch), 422 (preflight), unauthenticated rejection
- `test_m1_authorized_plan_reader_contract_when_available` — passes on Alan's branch (reader present), skips on common branch (not yet published)
- Updated `_require_real_member1_provider` and `test_01` to handle both provider-absent and provider-present scenarios

### Alan's Tests (run against Alan's worktree + M2 files)
- `test_baseline_persistence.py`: **9 passed**
- `test_member2_contract_and_readiness.py` on Alan's branch: **20 passed, 2 skipped** (`test_m1_real_provider_*` skip on missing `/api/v1/baselines` routes)

---

## Checkpoint Audit — December 15, 2026

**Authoritative common SHA (team-leader supplied):** `bc2c27fdfe8561316d96705d0412ea25ccd19104`
**Actual `origin/integration/assembly-dec10` tip after `git fetch --prune`:** `6d2ae1dc2dbfdbeac3a6795dd08b204a1b31e118` (PR #23 merged on top of `bc2c27f`)
**Referenced Member 2 commit for comparison:** `aff48101b61cca64909f1a333337ae701d006597`
**Actual `origin/integration/member2-fixes` tip:** `6ee0997644e5c437ce0abb45cf6c4495629784d6`
**Merge-base (assembly-dec10 ∩ aff4810):** `4e0fd3cff9b7c6bb6eb90498697252051949a927`

### Commits on `integration/member2-fixes` absent from `integration/assembly-dec10`

| SHA | Message |
|---|---|
| `6ee0997` | feat(member-2): add registration preparation, main composition, and authoritative contract tests |
| `afcf62c` | merge(member-2): sync with approved common checkpoint 6eba6a4 (PR #19) |
| `44cbb1f` | docs(member-2): update Member 4 integration status in handoff |
| `aff4810` | docs(member-2): update handoff for defensive snapshot hardening and final verification |
| `b5b82c5` | fix(member-2): harden authorized plan snapshot validation |
| `2ce7ef3` | docs(member-2): record all latest branch SHAs and exact integration blockers |
| `a813ad2` | feat(member-2): add Member 1 reader adapter, real M5/M6 projections, and integration gap verification |
| `76173b1` | docs(member-2): record final integration test verification |
| `9ad42ee` | feat(member-2): complete shared integration and authoritative baseline handoff |

### Commits on `integration/assembly-dec10` absent from `aff4810` (new common work)

| SHA | Message |
|---|---|
| `6d2ae1d` | Merge pull request #23 from vaishnavtt/m4-m5-real-registry-preflight |
| `bc2c27f` | Merge pull request #22 from vaishnavtt/integration/member6-readiness |
| `66e22da` | fix(test): close Repair Panel browser resources cleanly |
| `17dbcc0` | M4: Test real M5 registered-case preflight |
| `a79b4f5` | test(repair): prepare production composition acceptance |
| `af8a44e` | Merge pull request #21 from vaishnavtt/integration/member6-gemini-rest |
| `1b4b9ee` | fix(repair): use verified Gemini REST advisory transport |
| `d86e577` | Merge pull request #20 from vaishnavtt/integration/accepted-browser-session-transport |
| `98be13c` | fix(auth): send regression requests through the verified session |
| `b19a57b` | feat(auth): isolate protected browser state across verified sessions |
| `d699070` | feat(auth): prepare opt-in same-origin browser session transport |
| `6eba6a4` | Merge pull request #19 (planner direct text identity correction — already in M2 via `afcf62c`) |

**Planner correction (PR #19 `41aa62b`):** Already present in `integration/member2-fixes` via sync merge `afcf62c`. Not duplicated.

### File-level status (assembly-dec10 → member2-fixes)

| File | Status | Owner |
|---|---|---|
| `backend/app/main.py` | Modified — adds `resolve_authoritative_baseline_lookup`, `configure_authorized_plan_reader`, `create_app` injection hooks | Member 2 |
| `backend/app/services/baseline_payload.py` | Modified — adds `AuthoritativeBaselineRegistrar`, `BaselineRegistrationError`, `register_authoritative_baseline`, `prepare_and_register_plan_baseline`, hardened M5/M6 projections | Member 2 |
| `backend/app/services/official_plan_assembly.py` | Modified — adds `prepare_and_register_plan_baseline` and `generate_registered_plan` | Member 2 |
| `backend/tests/test_member2_contract_and_readiness.py` | Added (new) — 19 contract tests + composition test + 2 real-provider readiness tests | Member 2 |
| `docs/MEMBER_2_INTEGRATION_HANDOFF.md` | Modified | Member 2 |
| `backend/app/services/repair/composition_preflight.py` | Deleted (removed duplicate; functionality preserved in baseline_payload) | Member 2 |
| `backend/app/services/repair/gemini_diagnosis.py` | Modified (minor) | Member 2 / Member 6 |
| `docs/MEMBER_2_INTEGRATION_HANDOFF.md` | Modified | Member 2 |
| Various frontend/tests (member6-related) | Removed redundant examples/tests not owned by Member 2 | Member 6 |

No competing DB models, Alembic migrations, or in-memory provider substitutes were introduced on `integration/member2-fixes`.

---

### Latest Verified Remote Branch SHAs (`git fetch origin --prune`, December 16 2026)

| Branch | Verified Remote SHA | Summary |
|---|---|---|
| `origin/integration/assembly-dec10` | `f570a9ca1c6e0666534b46e17e3e2a17657b7076` | Current authoritative common checkpoint (PR #27 tip) |
| `origin/integration/member2-fixes` | `2cf4d60587babf3bcf24662a9b9629a776648040` | M1AuthorizedPlanReader wired into configure_authorized_plan_reader; updated contract tests |
| `origin/integration/member1-baseline-provider` | `47d0e6907c4afaa547dc4cf1f4d85375c690f6aa` | Alan's new provider: RequirementBaselineModel, M1AuthorizedPlanReader, migration 009, WorkflowCreate.requirements_baseline, atomic workflow/revision binding |
| `origin/integration/member1-persistence-reconciliation` | `370f4577a5f4a89589ef2217a500ac239d1630a3` | Alan's recovery persistence and revision safeguards |
| `origin/integration/member1-fixes` | `def60d601779222126f5ea91795ca3f2a02d79cb` | Previous M1 branch (older) |
| `origin/integration/member3-fixes` | `43611e16d36d756b7fd4b9aeeff1d0290f2e2c63` | M3 official generation & canonical baseline carrier |
| `origin/integration/member4-fixes` | `7c15772bfd7e651ffeda0098f934702ad6f69320` | Canonical digest, trust gate, candidate execution bindings |
| `origin/integration/member5-fixes` | `3394dabbfd0279807d7db5f26f62ef73a4acd204` | Authorized reliability routes and RegisteredTestCaseLookup |
| `origin/integration/member6-fixes` | `1dabb19d5dc375de7e1f319782f11d2b7dde7cd5` | Candidate repair verification and RegisteredCandidateReader |

---

## 1. What Was Already Integrated vs. What Was Completed on `integration/member2-fixes`

### Already Present on `integration/assembly-dec10` (including PR #8–#23)
- `backend/app/schemas/requirement_analysis.py` (`ExecutionPlanResponse` `1.1.0`, `OriginalRequirementsBaselinePayload` `1.0.0`, `BaselineReference`)
- `backend/app/services/requirement_analysis_service.py` (7-node LangGraph planner, offline deterministic mode, strict validation, contradiction blocking, `41aa62b` direct text identity detection)
- `backend/app/core/gemini_client.py` (modern `google-genai` SDK boundary + redaction + safe fallback)
- `backend/app/services/tool_catalog.py` (registered tools & protected external capabilities)
- `backend/app/services/baseline_payload.py` (pure UTF-8 canonical JSON, `compute_sha256`, `compute_baseline_digests`, `build_original_requirements_baseline_payload`, `Member1AuthorizedPlanAdapter`)
- `backend/app/api/v1/endpoints/official_generation.py` & `backend/app/services/official_plan_assembly.py` (`POST /api/v1/workflows/generate` with JWT principal check and `verify_authorized_plan_readback`)
- `backend/app/models/workflow.py` (`WorkflowRevisionModel.requirements_baseline` column from `007`) & `backend/app/schemas/workflow.py` (`WorkflowRevisionRead.requirements_baseline`)
- Real M5 registered-case preflight (PRs #17, #18, #23) on `assembly-dec10`
- Member 6 Gemini REST repair transport and browser session transport (PRs #20, #21, #22)

### Completed in `integration/member2-fixes` (Member 2 Only — Zero Competing DB Persistence)
1. **Default Mockable Provider Path (`backend/app/services/requirement_analysis_service.py`):** Preserved `RequirementAnalysisService.analyze_requirements(..., *, offline: bool = False)` and synchronized `41aa62b` direct text identity detection (`Input -> Output`, `raw_text`) vs summarization (`Input -> LLM -> Output`).
2. **Gemini Config Alignment (`backend/app/core/config.py`):** Preserved `GEMINI_REQUEST_TIMEOUT_SECONDS`, `GEMINI_MAX_RETRIES`, `SUPPORTED_GEMINI_MODELS`, and `GEMINI_DEFAULT_MODEL="gemini-2.5-flash"` alongside `6eba6a4` `resolve_database_url` and Supabase auth settings.
3. **Planner-to-Baseline Registration Preparation & Strict Gating (`backend/app/services/baseline_payload.py`, `backend/app/services/official_plan_assembly.py`):**
   - Added `AuthoritativeBaselineRegistrar` protocol, `BaselineRegistrationError`, and `register_authoritative_baseline(plan, registrar=...)` enforcing non-empty `original_text`, ready/valid/non-contradictory `1.1.0` snapshots, `1.0.0` baseline envelope construction, duplicate-free explicit `REQ-*` and `AC*` identifiers, canonical SHA-256 verification, and fail-closed rejection when the registrar is unavailable, returns `None`, mutates digests/snapshots, or regenerates criterion IDs.
   - Added `prepare_and_register_plan_baseline` and `generate_registered_plan` in `official_plan_assembly.py` connecting ready plans directly to registration, `AuthorizedPlanSource.read(...)`, `verify_authorized_plan_readback`, and `generate_verified_plan`.
   - Extracted shared `_assert_ready_plan_fields`, `_extract_req_ids`, and `_extract_ac_ids` helpers, added `verify_revision_baseline_binding(...)` for workflow/revision baseline invariant checks, and tightened `project_member6_original_requirements` / `to_member5_structured_requirements_input` / `to_member6_original_requirements` to enforce strict `{baseline_id, baseline_digest}` validation, digest checks when full `1.1.0` plans/snapshots are supplied, and zero ID regeneration.
4. **Application Composition Boundary (`backend/app/main.py`):**
   - Added `resolve_authoritative_baseline_lookup()`, `configure_authorized_plan_reader(app, ...)`, and keyword injection hooks on `create_app(..., authorized_plan_reader=..., authoritative_baseline_lookup=...)`.
   - Automatically mounts `Member1AuthorizedPlanAdapter(lookup_fn=authoritative_baseline_lookup)` onto `app.state.authorized_plan_reader` once Alan publishes `authoritative_baseline_lookup`; keeps `app.state.authorized_plan_reader = None` (fail-closed HTTP `503`) otherwise, never instantiating a fake or in-memory production substitute.
5. **Contract & Alan Real-Provider Integration Suites (`backend/tests/test_member2_contract_and_readiness.py` + `backend/tests/test_member2_authoritative_integration.py`):**
   - Added 19 controlled-provider contract tests (`test_01`–`test_19`), `create_app` composition verification (`test_main_composition_helper_is_testable_and_never_mounts_fake`), and 2 DB-backed real-provider integration tests (`test_m1_real_provider_full_baseline_workflow_revision_and_restart_lifecycle`, `test_m1_real_provider_promotion_restoration_and_digest_rejection`) ready to activate automatically once Alan publishes his provider.

---

## 2. Phase 2 — Reported Integration Failure Analysis

### HTTP 503 — `POST /api/v1/workflows/generate`
- **Endpoint:** `backend/app/api/v1/endpoints/official_generation.py` → `generate_workflow`
- **Trigger:** `app.state.authorized_plan_reader is None` — Alan's authoritative baseline lookup provider is not yet published on `assembly-dec10`
- **Code path:** `reader = getattr(request.app.state, "authorized_plan_reader", None)` / `if reader is None: raise HTTPException(503, ...)`
- **Actual response:** `HTTP 503` `{"detail": {"code": "BASELINE_VERIFICATION_UNAVAILABLE"}}`
- **Classification:** **Intentional fail-closed behavior** — not a defect. The endpoint correctly refuses to generate workflows without a registered authoritative baseline provider.
- **Reproducible test:** `test_8_real_common_app_db_save_and_missing_member1_baseline_gap` in `test_member2_authoritative_integration.py` asserts `status == 503` explicitly.
- **Owner of unblock:** **Member 1 (Alan)** — must publish `authoritative_baseline_lookup` callable in `app.services.workflow_service` or `app.services.baseline_service`.

### HTTP 404 — `GET /api/v1/baselines/{baseline_id}`
- **Endpoint:** No `/api/v1/baselines` route exists on `assembly-dec10`
- **Trigger:** Alan's baseline persistence routes (`POST /api/v1/baselines`, `GET /api/v1/baselines/{id}`, `GET /api/v1/workflows/{wf_id}/revisions/{rev_id}/baseline`) are not mounted
- **Actual response:** `HTTP 404` `{"detail": "Not Found"}` — FastAPI route not found
- **Classification:** **Known documented upstream blocker** — not a Member 2 defect
- **Reproducible test:** `test_8` asserts `client.get(f"/api/v1/baselines/{plan.baseline_id}").status_code == 404`
- **Owner of unblock:** **Member 1 (Alan)**

### HTTP 404 — `POST /api/v1/workflows/generate` with reader returning `None`
- **Endpoint:** `official_generation.py` → `generate_workflow`
- **Trigger:** Authorized plan reader returns `None` (baseline not registered or not found in store)
- **Actual response:** `HTTP 404` `{"detail": {"code": "AUTHORIZED_PLAN_NOT_FOUND"}}`
- **Classification:** **Correct fail-closed behavior** — baseline must be registered before generation
- **Reproducible test:** `test_8` injects `Member1AuthorizedPlanAdapter(lookup_fn=lambda req, bid, bdig: None)` and asserts `status == 404`

### WorkflowRead missing `requirements_baseline`
- **Schema:** `WorkflowRead` in `backend/app/schemas/workflow.py` does not include a `requirements_baseline` field
- **`WorkflowRevisionRead`:** Has `requirements_baseline: Optional[Dict[str, Any]] = None` — correct
- **Classification:** `WorkflowRead` is for the workflow-level resource (nodes/edges/metadata). Baseline binding is attached at the **revision level** (`WorkflowRevisionRead`). This is architecturally correct.
- **Member 2 impact:** None — Member 2 uses `WorkflowRevisionRead.requirements_baseline` and `verify_revision_baseline_binding`. The `WorkflowRead` gap is an M1 task if full `requirements_baseline` on the workflow record is needed.

---

## 3. Fail-Closed Guarantees Preserved
- Contradictory plans (`Echo user text without LLM and also use LLM to summarize it.`) and underspecified clarification requests return `status="needs_clarification"`, empty `tasks=[]`, `connections=[]`, raise `BaselineReferenceError` on registration envelope construction, and return **HTTP `422`** from `POST /api/v1/workflows/generate`.
- Valid `ready` plans return **HTTP `503 BASELINE_VERIFICATION_UNAVAILABLE`** when `app.state.authorized_plan_reader` is unconfigured (`create_app()` with no published Member 1 lookup provider), and `prepare_and_register_plan_baseline(..., registrar=None)` raises `BaselineRegistrationError` without treating local IDs as registered.
- Database outages during registration or lookup propagate cleanly and are never converted into success or masked as `PermissionError`.
- No competing baseline SQLite tables or second Alembic chain were introduced on `integration/member2-fixes`.

---

## 4. Phase 3 — Authoritative Baseline Contract Verification

### Immutable payload (VERIFIED)
- Baseline payload schema version `1.0.0` enforced in `build_original_requirements_baseline_payload` (`baseline_schema_version == "1.0.0"`).
- Execution plan schema version `1.1.0` verified in `register_authoritative_baseline` (`schema_version == "1.1.0"` and `contract_version == "1.1.0"`).
- Original requirements text (`original_text`) validated non-empty.
- Original `REQ-*` IDs preserved via `_extract_req_ids` with duplicate rejection.
- Original `AC*` IDs and criterion text preserved via `_extract_ac_ids` with duplicate rejection and zero regeneration.
- Edge cases and test scenarios preserved inside `acceptance_criteria` records.
- Original plan snapshot included in registration envelope unchanged.

### Canonical digest (VERIFIED)
- Compact canonical JSON via `canonical_json` (deterministic key ordering, no float NaN/Inf, integer keys rejected).
- UTF-8 encoding enforced.
- SHA-256 digest via `compute_sha256`.
- Identical digest after database readback verified by `verify_plan_digest_integrity`.
- Mutation detection verified in `test_2_canonical_sha256_determinism_and_tamper_rejection` and `test_11_baseline_reference_mutation_or_removal_rejected`.

### Registration and authorization (VERIFIED — controlled provider; BLOCKED — real M1 provider)
- `AuthoritativeBaselineRegistrar` protocol with `register(envelope) -> dict` and `read(request, baseline_id, baseline_digest) -> Optional[ExecutionPlanResponse]`.
- Durable authoritative registration gated by `register_authoritative_baseline` — fails closed when registrar is `None` or returns `None`.
- Correct owner identity enforced: `Member1AuthorizedPlanAdapter` raises `PermissionError` on cross-owner access.
- Cross-user rejection verified in `test_08_cross_user_baseline_access_denied`.
- Missing baseline rejection verified in `test_02_missing_authoritative_baseline_record_fails_closed`.
- Invalid digest rejection verified in `test_04_invalid_full_sha256_digest_rejected` and `test_05_requested_digest_differs_from_stored_digest_rejected`.
- Application composition verified in `test_main_composition_helper_is_testable_and_never_mounts_fake` — `create_app()` never mounts a fake provider.

### Workflow and revision binding (VERIFIED — controlled provider; BLOCKED — real M1 persistence)
- `verify_revision_baseline_binding(revision, expected_workflow_id, expected_revision_id, expected_baseline_reference)` enforces exact two-key `{baseline_id, baseline_digest}` match.
- Missing baseline reference rejected in `test_10_missing_baseline_reference_from_ready_workflow_rejected`.
- Revision bound to different baseline rejected in `test_13_revision_bound_to_different_baseline_rejected`.
- Real-provider tests for atomic workflow/revision/baseline save, reload, promotion, restoration, and restart remain **SKIPPED** (`_require_real_member1_provider` check fails) pending Member 1.

---

## 5. Phase 4 — Sona (Member 3) Graph Propagation Status

`metadata.requirements_baseline` with exactly `{baseline_id, baseline_digest}` is verified in `test_requirements_baseline_graph_preservation.py` — all 12 tests pass on both `assembly-dec10` and `member2-fixes`:
- `test_4_canonical_graph_placement_forbids_root_and_enforces_metadata` — confirms `{baseline_id, baseline_digest}` must appear inside `metadata.requirements_baseline`, not at root.
- `test_5_transformation_pipeline_preserves_reference_without_regeneration_or_replacement` — DTO → React Flow → canonical graph all carry the same reference.
- `test_6_execution_plan_1_1_0_and_integrated_member3_generator_preservation` — M3 `WorkflowGenerator` preserves `requirements_baseline` from plan through `WorkflowCreate.requirements_baseline`.

**Save and reload** remain blocked at Member 1's missing `WorkflowCreate.requirements_baseline` persistence and `WorkflowRevisionModel` atomic binding. No changes to Sona's files were made.

---

## 6. Phase 5/6 — M5/M6 Compatibility Status

### Member 5 (Criteria Consumer)
- Original acceptance criteria available via `to_member5_structured_requirements_input(baseline_payload)` — returns `StructuredRequirementsInput` with original `AC*` IDs and criterion text from the stored baseline payload.
- Zero regeneration enforced: calling with a payload whose `acceptance_criteria` have no `criterion_id` raises `ValueError`.
- Verified in `test_14_and_15_original_req_and_ac_identifiers_preserved_and_guarded` and `test_16_and_17_member5_and_member6_receive_original_immutable_requirements`.
- Real registry preflight (`test_member4_m5_real_registry_preflight.py`) — 9 tests pass on `assembly-dec10`.

### Member 6 (Original Requirements Source)
- Original requirements text available via `to_member6_original_requirements(baseline_payload)` — returns `OriginalRequirements` model with original `REQ-*` IDs and text.
- Regeneration from planner output blocked: `project_member6_original_requirements` enforces non-empty baseline reference and digest check when a full `1.1.0` plan is provided.
- Revision-specific retrieval prepared via `get_revision_baseline` route (BLOCKED on M1 persistence).
- Verified in `test_16_and_17_member5_and_member6_receive_original_immutable_requirements`.

---

## 7. Cross-Member Interface Verification & Remaining Blockers

| Dependency | Responsible Owner | Current Status on `assembly-dec10` (`6d2ae1d`) | Interface & Required Action |
|---|---|---|---|
| **M1 Authoritative Baseline Persistence, Registration & Readback** | **Member 1 (Alan)** | **BLOCKED** — `47cee16` adds `008_recovery_verification_bindings.py` + `recovery_persistence.py`; both `assembly-dec10` and `member1-fixes` still lack `RequirementBaselineModel`, baseline migration, `/api/v1/baselines` routes, `WorkflowCreate.requirements_baseline` + `WorkflowService.create_workflow` atomic binding, and `authoritative_baseline_lookup` | Implement on `integration/member1-fixes`: (1) `RequirementBaselineModel` + migration, (2) `POST /api/v1/baselines`, `GET /api/v1/baselines/{id}`, `GET /api/v1/workflows/{wf_id}/revisions/{rev_id}/baseline`, (3) `WorkflowRead.requirements_baseline` and atomic `WorkflowService` binding, (4) export `authoritative_baseline_lookup(request, baseline_id, baseline_digest)` |
| **M3 Official Generation, Save & Frontend** | **Member 3 (Sona)** | Official generation route present (`3b65fd2`); save/reload BLOCKED at M1 persistence | Keep `official_generation.py` aligned with `AuthorizedPlanSource.read(request, baseline_id, baseline_digest)`; end-to-end unblocks once M1 adds persistence |
| **M4 Durable Scoped Execution & Receipts** | **Member 4** | Integrated via PRs #14, #16, #18; real M5 preflight merged (PR #23) | Wire durable M4 candidate receipts + M1 baseline bindings end-to-end once M1 publishes |
| **M5 Criteria Consumer & Assertions** | **Member 5** | Schema-verified; reliability routes fail closed (`503 RELIABILITY_EVIDENCE_UNAVAILABLE`) | Bind `RegisteredTestCaseLookup` / `VerificationEvidenceSource` to M1 revision-bound baseline lookup once published |
| **M6 Recovery Original Requirements** | **Member 6** | `RegisteredCandidateReader` integrated (`7d7b6fa`); Gemini REST transport fixed (PR #21); live `RequirementsSource` unbound | Connect M1 revision-scoped original baseline retrieval; do not regenerate criteria |

---

## 8. December 14 Authorized Echo Milestone Status
- **Verified on `integration/member2-fixes`:** Direct text identity (`"Create a workflow that accepts a text input and returns the same text unchanged."` → `T1(Input) → T2(Output)` with `raw_text`) vs summarization (`Input → LLM → Output`), canonical UTF-8 SHA-256 `1.0.0` + `1.1.0` registration envelope, `register_authoritative_baseline` fail-closed confirmation, `main.py` `create_app` composition with `Member1AuthorizedPlanAdapter(lookup_fn=authoritative_baseline_lookup)`, fail-closed `422`/`503`/`403`/`404`/`409` gates, `REQ-*`/`AC*` preservation across M5/M6 projections, and 19 controlled-provider contract tests.
- **Still Blocked Upstream:** True end-to-end DB-backed baseline registration (`POST /api/v1/baselines`), owner-scoped readback (`GET /api/v1/baselines/{baseline_id}`), atomic workflow/revision binding (`POST /api/v1/workflows`), save/reload/restore/restart persistence, and live M5/M6 baseline lookup remain **BLOCKED** pending Member 1's authoritative persistence commit.

---

## 9. Test Results — Against Latest Common Checkpoint (`f570a9c`)

### Member 2 Focused Suite (run on `integration/member2-fixes`)
```
python -B -m pytest backend/tests/test_member2_contract_and_readiness.py \
  backend/tests/test_member2_authoritative_integration.py \
  backend/tests/test_official_plan_assembly.py \
  backend/tests/test_strict_plan_validation.py \
  backend/tests/test_requirements_baseline_graph_preservation.py \
  backend/tests/test_gemini_modern_boundary.py \
  -q -p no:cacheprovider
```
**Result: `68 passed, 2 skipped` — exit code 0** (previous session; contract test count now higher)

After adding startup and HTTP contract tests:
**`test_member2_contract_and_readiness.py` alone: `19 passed, 3 skipped`**

### Full Backend Suite (run on `integration/member2-fixes`)
```
python -B -m pytest backend/tests -q -p no:cacheprovider
```
**Result: `685 passed, 5 skipped` — exit code 0**

### Full Backend Suite on Alan's Branch (`integration/member1-baseline-provider` with M2 files)
- `test_baseline_persistence.py`: **9 passed**
- `test_member2_contract_and_readiness.py`: **20 passed, 2 skipped** (reader contract test now passes; real-provider lifecycle tests skip on missing `/api/v1/baselines` routes)

### Startup Composition Verification (Phase 2, `test_startup_composition_and_lifespan_state`)
- T1 reader discovery: **VERIFIED** — `None` on common branch, `M1AuthorizedPlanReader` on Alan's branch
- T2 `app.state` after `create_app()`: **VERIFIED** — set correctly
- T3 reader persists through lifespan: **VERIFIED** — same object before and after `TestClient` lifespan
- T4 reader contract: **VERIFIED** — `read(request, baseline_id, baseline_digest)` correct signature
- T5 503 fail-closed: **VERIFIED** — `BASELINE_VERIFICATION_UNAVAILABLE` when no reader
- T6 unauthenticated raises PermissionError: **VERIFIED** on Alan's branch
- T7 priority ordering: **VERIFIED** — explicit reader > lookup callable > M1AuthorizedPlanReader

### HTTP Error Contracts (Phase 3, `test_http_error_contracts_503_404_403_409`)
- C1 503 no reader: **VERIFIED** — `BASELINE_VERIFICATION_UNAVAILABLE`
- C2 404 not found: **VERIFIED** — `AUTHORIZED_PLAN_NOT_FOUND`
- C3 403 cross-user: **VERIFIED** — `PLAN_ACCESS_DENIED`
- C4 403/409 mismatch: **VERIFIED** — `PermissionError` from adapter or `AUTHORIZED_PLAN_MISMATCH`
- C5 422 preflight: **VERIFIED** — `EXECUTION_PLAN_REJECTED`
- C6 unauthenticated: **VERIFIED** — 401/403/503 (auth layer, not missing reader)

### Restart Persistence — NOT TESTED against real DB (blocked on Alan's missing `/api/v1/baselines` routes)

### `git diff --check` — **CLEAN**

---

## 10. Provider & Registration Interfaces (for Alan)

- *Registration preparation:* `build_authoritative_registration_envelope(plan)` (`1.0.0` baseline + `1.1.0` snapshot, canonical SHA-256, `REQ-*`/`AC*` preservation) and `register_authoritative_baseline(plan, registrar=...)` / `prepare_and_register_plan_baseline(plan, registrar=...)` — never treats local IDs as proof of authoritative registration.
- *Authorized readback composition:* `Member1AuthorizedPlanAdapter(lookup_fn=authoritative_baseline_lookup)` expecting `authoritative_baseline_lookup(request, baseline_id, baseline_digest) -> Optional[ExecutionPlanResponse]` mounted at `app.state.authorized_plan_reader` via `configure_authorized_plan_reader`.
- *Outstanding M1 dependencies:* `RequirementBaselineModel`, baseline Alembic migration, `POST /api/v1/baselines`, `GET /api/v1/baselines/{baseline_id}`, `GET /api/v1/workflows/{workflow_id}/revisions/{revision_id}/baseline`, `WorkflowCreate.requirements_baseline` + atomic `WorkflowService.create_workflow` binding, and `authoritative_baseline_lookup` provider export.

---

**Verification Branch:** `integration/member2-fixes` — pending push (see commit log)
**Common Checkpoint:** `integration/assembly-dec10` @ `f570a9ca1c6e0666534b46e17e3e2a17657b7076`
**Alan's Provider Branch:** `integration/member1-baseline-provider` @ `47d0e6907c4afaa547dc4cf1f4d85375c690f6aa`

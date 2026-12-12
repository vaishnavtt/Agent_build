# Member 2 Final Integration & Authoritative Baseline Handoff

- **Member 2 Role:** AI Requirement Analysis & Agent Architect
- **Working Integration Branch:** `integration/member2-fixes`
- **Common Integration Base:** `integration/assembly-dec10` (team-leader-approved PR #19 `6eba6a4f7c96d35145200923efe6490b003b9f83`, with `cfeff41` and `41aa62b` in ancestry; merge commit `afcf62c`)
- **Original Member 2 Published Branch:** `member-2` (`1ad5aeee4a27d296610ea95ffc4bcfe18244d5e7` / `4d98a026a8ee930768a5a636dab510a5e75904fc`)
- **Milestone Targets:** December 14, 2026 (Authorized Echo Milestone) / December 18, 2026 (Final Release)

### Latest Verified Remote Branch SHAs (`git fetch --all --prune`)
| Branch | Verified Remote SHA | Summary |
|---|---|---|
| `origin/integration/member1-fixes` | `47cee16e361f9baf1568f4de36aecd5d2b728cce` | Adds `008_recovery_verification_bindings.py` + `recovery_persistence.py`; still **lacks** baseline store, `/api/v1/baselines`, `WorkflowCreate.requirements_baseline`, and `authoritative_baseline_lookup` |
| `origin/integration/member2-fixes` | `44cbb1f600409992041b03dd4ae31d749db62959` -> `afcf62c` (merge `6eba6a4`) | Authoritative baseline registration prep, strict gating, `main.py` composition boundary, M5/M6 immutable projections, 19 contract tests & 2 M1 readiness integration tests |
| `origin/integration/member3-fixes` | `43611e16d36d756b7fd4b9aeeff1d0290f2e2c63` | M3 official generation & canonical baseline carrier |
| `origin/integration/member4-fixes` | `7c15772bfd7e651ffeda0098f934702ad6f69320` | Canonical digest, trust gate, candidate execution bindings (PRs #14–#18 merged on `assembly-dec10`) |
| `origin/integration/member5-fixes` | `3394dabbfd0279807d7db5f26f62ef73a4acd204` | Authorized reliability routes (`503 RELIABILITY_EVIDENCE_UNAVAILABLE`) and `RegisteredTestCaseLookup` |
| `origin/integration/member6-fixes` | `1dabb19d5dc375de7e1f319782f11d2b7dde7cd5` | Candidate repair verification and `RegisteredCandidateReader` |
| `origin/integration/assembly-dec10` | `6eba6a4f7c96d35145200923efe6490b003b9f83` | Common integration target (`cfeff41` in ancestry; PR #19 merged `41aa62b` direct text identity planner fix by Vaishnav T) |

---

## 1. What Was Already Integrated vs. What Was Completed on `integration/member2-fixes`

### Already Present on `integration/assembly-dec10` (`6eba6a4`, including PR #8–#19)
- `backend/app/schemas/requirement_analysis.py` (`ExecutionPlanResponse` `1.1.0`, `OriginalRequirementsBaselinePayload` `1.0.0`, `BaselineReference`)
- `backend/app/services/requirement_analysis_service.py` (7-node LangGraph planner, offline deterministic mode, strict validation, contradiction blocking, `41aa62b` direct text identity detection)
- `backend/app/core/gemini_client.py` (modern `google-genai` SDK boundary + redaction + safe fallback)
- `backend/app/services/tool_catalog.py` (registered tools & protected external capabilities)
- `backend/app/services/baseline_payload.py` (pure UTF-8 canonical JSON, `compute_sha256`, `compute_baseline_digests`, `build_original_requirements_baseline_payload`, `Member1AuthorizedPlanAdapter`)
- `backend/app/api/v1/endpoints/official_generation.py` & `backend/app/services/official_plan_assembly.py` (`POST /api/v1/workflows/generate` with JWT principal check and `verify_authorized_plan_readback`)
- `backend/app/models/workflow.py` (`WorkflowRevisionModel.requirements_baseline` column from `007`) & `backend/app/schemas/workflow.py` (`WorkflowRevisionRead.requirements_baseline`)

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

## 2. Fail-Closed Guarantees Preserved
- Contradictory plans (`Echo user text without LLM and also use LLM to summarize it.`) and underspecified clarification requests return `status="needs_clarification"`, empty `tasks=[]`, `connections=[]`, raise `BaselineReferenceError` on registration envelope construction, and return **HTTP `422`** from `POST /api/v1/workflows/generate`.
- Valid `ready` plans return **HTTP `503 BASELINE_VERIFICATION_UNAVAILABLE`** when `app.state.authorized_plan_reader` is unconfigured (`create_app()` with no published Member 1 lookup provider), and `prepare_and_register_plan_baseline(..., registrar=None)` raises `BaselineRegistrationError` without treating local IDs as registered.
- Database outages during registration or lookup propagate cleanly and are never converted into success or masked as `PermissionError`.
- No competing baseline SQLite tables or second Alembic chain were introduced on `integration/member2-fixes`.

---

## 3. Cross-Member Interface Verification & Remaining Blockers

| Dependency | Responsible Owner | Current Status on `integration/assembly-dec10` (`6eba6a4`) | Interface & Required Action |
|---|---|---|---|
| **M1 Authoritative Baseline Persistence, Registration & Readback** | **Member 1** | **Blocked on `origin/integration/member1-fixes` (`47cee16`) & `integration/assembly-dec10` (`6eba6a4`)** (`47cee16` adds `008_recovery_verification_bindings.py` + `recovery_persistence.py`, while `6eba6a4` has `WorkflowRevisionModel.requirements_baseline`, **both still lack** `RequirementBaselineModel`, `WorkflowBaselineBindingModel`, baseline migration, `/api/v1/baselines` routes, `WorkflowCreate.requirements_baseline` + `WorkflowService.create_workflow` atomic binding, and `authoritative_baseline_lookup`) | Implement & push onto `integration/member1-fixes`: (1) `RequirementBaselineModel` & `WorkflowBaselineBindingModel` in `backend/app/models/workflow.py`, (2) Alembic baseline migration after `007`/`008`, (3) `POST /api/v1/baselines`, `GET /api/v1/baselines/{baseline_id}`, `GET /api/v1/workflows/{workflow_id}/revisions/{revision_id}/baseline`, (4) `requirements_baseline` in `schemas/workflow.py` (`WorkflowBase`/`Create`/`Update`/`Read`) & `WorkflowService` (`create_workflow`, `update_workflow`, `promote_revision`, `restore_revision`), and (5) export `authoritative_baseline_lookup(request, baseline_id, baseline_digest)` for `main.py` (`Member1AuthorizedPlanAdapter`). |
| **M3 Official Generation, Save & Frontend** | **Member 3** | **Official generation route merged (`3b65fd2`); save/reload blocked at M1 persistence** (`POST /api/v1/workflows/generate` returns `503` without `app.state.authorized_plan_reader`) | Keep `official_generation.py` aligned with `AuthorizedPlanSource.read(request, baseline_id, baseline_digest)` and test `POST /api/v1/workflows/generate` → `POST /api/v1/workflows` → reload → revision updates once Member 1 adds `requirements_baseline` persistence. |
| **M4 Durable Scoped Execution & Receipts** | **Member 4** | **Integrated on `assembly-dec10` (`6eba6a4` via PRs #14, #16, #18)**; candidate verification bindings published on `47cee16` (`integration/member1-fixes`) | Wire durable M4 candidate receipts + M1 baseline bindings together end-to-end once Member 1 publishes authoritative baseline storage. |
| **M5 Criteria Consumer & Assertions** | **Member 5** | **Schema-verified via `to_member5_structured_requirements_input`; reliability routes fail closed (`503 RELIABILITY_EVIDENCE_UNAVAILABLE`) on `6eba6a4`** (`d85e5d4`) | Bind `RegisteredTestCaseLookup` / `VerificationEvidenceSource` to Member 1 revision-bound baseline lookup once published. |
| **M6 Recovery Original Requirements** | **Member 6** | **Integrated `RegisteredCandidateReader` (`7d7b6fa`); live `RequirementsSource` unbound** | Connect Member 1 revision-scoped original baseline retrieval without regenerating criteria. |

---

## 4. December 14 Authorized Echo Milestone Status
- **Verified on `integration/member2-fixes`:** Direct text identity (`"Create a workflow that accepts a text input and returns the same text unchanged."` -> `T1(Input) -> T2(Output)` with `raw_text`, via synced `41aa62b`/`6eba6a4`) vs summarization (`Input -> LLM -> Output`), canonical UTF-8 SHA-256 `1.0.0` + `1.1.0` registration envelope, `register_authoritative_baseline` fail-closed confirmation, `main.py` `create_app` composition with `Member1AuthorizedPlanAdapter(lookup_fn=authoritative_baseline_lookup)`, fail-closed `422`/`503`/`403`/`404`/`409` gates, `REQ-*`/`AC*` preservation across M5/M6 projections, and 19 controlled-provider contract tests.
- **Still Blocked Upstream:** True end-to-end DB-backed baseline registration (`POST /api/v1/baselines`), owner-scoped readback (`GET /api/v1/baselines/{baseline_id}`), atomic workflow/revision binding (`POST /api/v1/workflows`), save/reload/restore/restart persistence, and live M5/M6 baseline lookup remain **BLOCKED** pending Member 1's authoritative persistence commit.

---

### Final Verification Results

- **Member 2 Checkpoint Files Added/Updated (on top of sync merge `afcf62c` with `6eba6a4`):**
  - `backend/app/services/baseline_payload.py` — `AuthoritativeBaselineRegistrar`, `BaselineRegistrationError`, `register_authoritative_baseline`, `_assert_ready_plan_fields`, `_extract_req_ids`, `_extract_ac_ids`, `verify_revision_baseline_binding`, and hardened immutable M5/M6 projections + digest checks.
  - `backend/app/services/official_plan_assembly.py` — `prepare_and_register_plan_baseline` and `generate_registered_plan` connecting ready plans to fail-closed registration, readback verification, and graph generation (`Input -> Output` for identity vs `Input -> LLM -> Output` for summarization).
  - `backend/app/main.py` — `resolve_authoritative_baseline_lookup`, `configure_authorized_plan_reader`, and `create_app(..., authorized_plan_reader=..., authoritative_baseline_lookup=...)` mounting `Member1AuthorizedPlanAdapter(lookup_fn=authoritative_baseline_lookup)` onto `app.state.authorized_plan_reader` when Alan's provider is published, and leaving `app.state.authorized_plan_reader = None` (HTTP `503`) otherwise.
  - `backend/tests/test_member2_contract_and_readiness.py` — 19 controlled-provider contract tests + `create_app` composition test + 2 DB-backed real-provider integration tests prepared for Member 1 activation.
  - `docs/MEMBER_2_INTEGRATION_HANDOFF.md` — integration status, provider contracts, and test evidence.
- **Provider & Registration Interfaces:**
  - *Registration preparation:* `build_authoritative_registration_envelope(plan)` (`1.0.0` baseline + `1.1.0` snapshot, canonical SHA-256, `REQ-*`/`AC*` preservation) and `register_authoritative_baseline(plan, registrar=...)` / `prepare_and_register_plan_baseline(plan, registrar=...)` (never treats local IDs as proof of authoritative registration).
  - *Authorized readback composition:* `Member1AuthorizedPlanAdapter(lookup_fn=authoritative_baseline_lookup)` expecting `authoritative_baseline_lookup(request, baseline_id, baseline_digest)` mounted at `app.state.authorized_plan_reader`.
  - *Outstanding Member 1 dependencies (Alan @ `47cee16` / `assembly-dec10` @ `6eba6a4`):* `RequirementBaselineModel`, `WorkflowBaselineBindingModel`, baseline Alembic migration, `POST /api/v1/baselines`, `GET /api/v1/baselines/{baseline_id}`, `GET /api/v1/workflows/{workflow_id}/revisions/{revision_id}/baseline`, `WorkflowCreate.requirements_baseline` + atomic `WorkflowService.create_workflow` binding, and `authoritative_baseline_lookup` provider export.
- **Focused Suite (`test_member2_contract_and_readiness.py` + existing M2 suites):**
  `python -B -m pytest backend/tests/test_member2_contract_and_readiness.py backend/tests/test_member2_authoritative_integration.py backend/tests/test_official_plan_assembly.py backend/tests/test_strict_plan_validation.py backend/tests/test_requirements_baseline_graph_preservation.py backend/tests/test_gemini_modern_boundary.py -q -p no:cacheprovider` → **`68 passed, 2 skipped in 5.21s`** (`exit code 0`)
- **Full Backend Suite:**
  `python -B -m pytest backend/tests -q -p no:cacheprovider` → **`683 passed, 4 skipped in 54.38s`** (`exit code 0`)
- **Diff & Hygiene Check:** `git diff --check` passed (`exit code 0`)
- **Verification Layer Separation:**
  - *Controlled-provider contract tests (`test_member2_contract_and_readiness.py` Section A `test_01`–`test_19`, `test_main_composition_helper_is_testable_and_never_mounts_fake`, and `test_member2_authoritative_integration.py` `test_1`–`test_7`, `test_9`):* Verify fail-closed HTTP `503`/`422`/`404`/`403`/`409`, DB outage propagation, strict ID/digest format, revision-baseline binding checks, `REQ-*`/`AC*` preservation, M5/M6 immutable projections, `create_app` composition, and identity (`Input -> Output`) vs summarization (`Input -> LLM -> Output`).
  - *Real-provider integration tests still blocked (`2 skipped` in M2 + `2 skipped` upstream M6):* `test_m1_real_provider_full_baseline_workflow_revision_and_restart_lifecycle` and `test_m1_real_provider_promotion_restoration_and_digest_rejection` in `backend/tests/test_member2_contract_and_readiness.py` skip cleanly (`BLOCKED: waiting for Member 1 (Alan)...`) until `/api/v1/baselines`, `WorkflowCreate.requirements_baseline`, and `authoritative_baseline_lookup` are published; real common-app persistence check `test_8` confirms `/api/v1/baselines/{id}` returns `404` and unconfigured `/api/v1/workflows/generate` returns `503`.
- **Verification Branch:** `integration/member2-fixes` (synchronized via `afcf62c` with `origin/integration/assembly-dec10` @ `6eba6a4`; ready checkpoint committed cleanly on top).

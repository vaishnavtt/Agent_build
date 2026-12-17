# Member 2 Final Integration & Authoritative Baseline Handoff

- **Member 2 Role:** AI Requirement Analysis & Agent Architect
- **Working Integration Branch:** `integration/member2-fixes`
- **NEW Approved Common Checkpoint:** `integration/assembly-dec10` @ `1ab15c3074597f29f2347ce2b57e31e565a7cd48` (PR #30 merged; Sona's React Flow baseline guard + tree `e671ad055aed96706317b0d8055daad6013c5e12`)
- **Previous Common Checkpoint:** `f570a9ca1c6e0666534b46e17e3e2a17657b7076` (PR #27 tip)
- **Original Member 2 Published Branch:** `member-2` (`1ad5aeee4a27d296610ea95ffc4bcfe18244d5e7`)
- **Milestone Targets:** December 14, 2026 (Authorized Echo) / December 18, 2026 (Final Release)

---

## Checkpoint Reconciliation — December 18, 2026

**New approved common:** `integration/assembly-dec10` @ `1ab15c3074597f29f2347ce2b57e31e565a7cd48`
**Alan's updated provider:** `integration/member1-baseline-provider` @ `62ad6349f3c7eab67296a5fd4eb1c50399e94dc4`
**Member 2 branch after reconciliation:** `5edca0d` (see push confirmation)

### What Changed in Common Since Last Session

PR #30 (Sona's React Flow baseline reference fix) merged into common:
- `backend/app/services/workflow/generator.py` — added `from_react_flow` guard: raises `ValueError` when `metadata.requirements_baseline` exists; uses `WorkflowBaselineCarrier.model_validate(payload)` for structured extraction.
- `backend/tests/test_requirements_baseline_graph_preservation.py` — added 10 tests: `test_react_flow_import_rejects_noncanonical_baseline_placement` (3 parametrized) and `test_component_registry_ports_survive_react_flow_export` (7 parametrized).

Alan's provider updated from `47d0e69` → `62ad634`:
- Migration 008/009 safety hardening.
- Baseline binding integrity and ownership/digest checks.
- Workflow recovery rollback.
- New test file `test_pr26_corrections.py` (4 tests).
- Interface to `M1AuthorizedPlanReader` unchanged.

### M2 Reconciliation Actions

**`backend/app/services/workflow/generator.py`** (commit `5edca0d`):
- Incorporated Sona's PR #30 guard: `metadata.requirements_baseline` in `from_react_flow` now raises `ValueError`; `WorkflowBaselineCarrier.model_validate(payload)` used for extraction.
- This was absent from the M2 branch (M2 branch predated PR #30).

**`backend/tests/test_requirements_baseline_graph_preservation.py`** (commit `5edca0d`):
- Restored 10 tests added by Sona's PR #30 that were absent from the M2 branch.

No other files needed updating — all M2-owned additions remain intact.

---

## M1 Provider Integration — December 16–17, 2026

**Alan's branch:** `integration/member1-baseline-provider` @ `62ad6349f3c7eab67296a5fd4eb1c50399e94dc4`
**Common branch:** `integration/assembly-dec10` @ `1ab15c3074597f29f2347ce2b57e31e565a7cd48`
**Member 2 branch after this session:** `5edca0d` (see push confirmation)

### Alan's Provider Status

Alan published `integration/member1-baseline-provider` (`47d0e69`) containing:

| Component | File | Status |
|---|---|---|
| `RequirementBaselineModel`, `WorkflowBaselineBindingModel` | `app/models/requirement_baseline.py` | **PRESENT** |
| Migration 009 (additive, revises 008) | `alembic/versions/009_baseline_authoritative_binding.py` | **PRESENT** |
| `RequirementBaselineService` | `app/services/requirement_baseline_service.py` | **PRESENT** |
| `M1AuthorizedPlanReader(session_factory=None, *, principal_resolver=None)` | `app/services/authorized_plan_reader.py` | **PRESENT** |
| `WorkflowCreate.requirements_baseline` | `app/schemas/workflow.py` | **PRESENT** |
| Atomic workflow/revision binding in `WorkflowService` | `app/services/workflow_service.py` | **PRESENT** |
| `POST /api/v1/baselines`, `GET /api/v1/baselines/{id}`, revision-baseline endpoint | — | **MISSING** |
| `WorkflowRead.requirements_baseline` | `app/schemas/workflow.py` | **MISSING** (required for frontend) |
| Module-level `authoritative_baseline_lookup` | — | **MISSING** (instance method only) |

**Alan's tests:** `test_baseline_persistence.py` — 9 tests passing.

### Integration Gap Resolved

Member 2's original `resolve_authoritative_baseline_lookup()` expected a module-level callable. Alan provides `M1AuthorizedPlanReader` as an `AuthorizedPlanSource` class instead.

**Fix in `backend/app/main.py`** (`2cf4d60`):
- Added `_resolve_m1_authorized_plan_reader()` — imports `app.services.authorized_plan_reader.M1AuthorizedPlanReader` when published, instantiates with `reader_cls()` (uses `SessionLocal` default), returns `None` cleanly when unpublished
- Extended `configure_authorized_plan_reader()` priority: (1) explicit reader → (2) lookup callable wrapped in `Member1AuthorizedPlanAdapter` → (3) `M1AuthorizedPlanReader` fallback

**New tests in `backend/tests/test_member2_contract_and_readiness.py`** (commits `23d9239`, `0c0f988`):
- `test_startup_composition_and_lifespan_state` — 7 startup composition claims
- `test_http_error_contracts_503_404_403_409` — 6 HTTP contract scenarios
- `test_m1_authorized_plan_reader_contract_when_available` — passes on Alan's branch, skips on common
- `test_generate_to_save_baseline_preservation_controlled_provider` — end-to-end generate→save→reload, skips on common branch (Issue 1), passes on Alan's branch

**Alan's Tests on his branch + M2 files applied:** 29 passed, 2 skipped.

### Three Save-DTO Blockers — Root Cause Analysis (December 17, 2026)

All three issues are owned by Alan:

**Issue 1 — `app.schemas.workflow.WorkflowCreate` missing `requirements_baseline`**
- Official generation returns `canonical_workflow.WorkflowCreate` (has `requirements_baseline`).
- Save endpoint accepts `schemas.workflow.WorkflowCreate` (missing on common branch).
- Saves succeed but `requirements_baseline` is stripped → absent from `WorkflowRead`.
- Fix: Alan's PR #26 adds the field. Remaining: Alan must also add it to `WorkflowRead`.
- Verification: `test_generate_to_save_baseline_preservation_controlled_provider` skips on common branch, passes on Alan's.

**Issue 2 — `canonical_graph_digest` with raw Pydantic objects**
- Handles `model_dump(mode="json")` correctly. Fails only on raw Pydantic objects.
- Never reached through the production endpoint path. Not a save-DTO regression.

**Issue 3 — Missing `requirement_baselines` / `workflow_baseline_bindings` tables**
- Alan's migration 009 adds these tables; not on common branch.
- Common branch `workflow_service.py` does not reference them → save works without them.
- Alan's branch requires these tables for atomic baseline binding.
- The HTTP 500 `no such table: workflows` in standalone test scripts was a SQLite in-memory multi-connection isolation artifact — not a production defect.

**Sona's PR #30**: Rejects misplaced React Flow baseline references. Complementary — M2 tests unaffected.

---

### Latest Verified Remote Branch SHAs (`git fetch origin --prune`, December 18 2026)

| Branch | SHA | Summary |
|---|---|---|
| `origin/integration/assembly-dec10` | `1ab15c3074597f29f2347ce2b57e31e565a7cd48` | NEW approved common checkpoint (PR #30 merged — Sona's React Flow baseline guard) |
| `origin/integration/member2-fixes` | `5edca0d` (see push confirmation) | Synced with 1ab15c3; all M2 additions intact; PR #30 baseline guard incorporated |
| `origin/integration/member1-baseline-provider` | `62ad6349f3c7eab67296a5fd4eb1c50399e94dc4` | Alan's corrected provider (migration safety, binding integrity, recovery rollback) |
| `origin/integration/member3-fixes` | `43611e16d36d756b7fd4b9aeeff1d0290f2e2c63` | M3 official generation & canonical baseline carrier |
| `origin/integration/member4-fixes` | `7c15772bfd7e651ffeda0098f934702ad6f69320` | Canonical digest, trust gate, candidate execution |
| `origin/integration/member5-fixes` | `3394dabbfd0279807d7db5f26f62ef73a4acd204` | Authorized reliability routes and RegisteredTestCaseLookup |
| `origin/integration/member6-fixes` | `1dabb19d5dc375de7e1f319782f11d2b7dde7cd5` | Candidate repair verification and RegisteredCandidateReader |

---

## 1. What Was Already Integrated on `integration/assembly-dec10`

- `ExecutionPlanResponse` 1.1.0, `OriginalRequirementsBaselinePayload` 1.0.0, `BaselineReference`
- 7-node LangGraph planner, offline deterministic mode, direct text identity detection
- `gemini_client.py` modern `google-genai` SDK boundary
- `baseline_payload.py`: canonical UTF-8 JSON, `compute_sha256`, `compute_baseline_digests`, `Member1AuthorizedPlanAdapter`
- `official_generation.py`: `POST /api/v1/workflows/generate` with JWT + `verify_authorized_plan_readback`
- `WorkflowRevisionModel.requirements_baseline` column (migration 007) and `WorkflowRevisionRead.requirements_baseline`

## 2. Completed on `integration/member2-fixes`

1. `resolve_authoritative_baseline_lookup()` — module-level lookup callable detection
2. `_resolve_m1_authorized_plan_reader()` — `M1AuthorizedPlanReader` auto-discovery
3. `configure_authorized_plan_reader(app, ...)` with priority chain
4. `create_app(..., authorized_plan_reader=..., authoritative_baseline_lookup=...)` injection hooks
5. `AuthoritativeBaselineRegistrar`, `BaselineRegistrationError`, `register_authoritative_baseline`
6. `prepare_and_register_plan_baseline`, `generate_registered_plan` in `official_plan_assembly.py`
7. `verify_revision_baseline_binding`, M5/M6 projections, hardened adapter
8. 23 contract tests (19 controlled-provider + 2 reader contract + 2 composition) + 2 real-provider readiness tests
9. `test_generate_to_save_baseline_preservation_controlled_provider` end-to-end test

## 3. Fail-Closed Guarantees Preserved

- Contradictory/non-ready plans → `422 EXECUTION_PLAN_REJECTED`
- No configured reader → `503 BASELINE_VERIFICATION_UNAVAILABLE`
- Missing baseline record → `404 AUTHORIZED_PLAN_NOT_FOUND`
- Cross-user access → `403 PLAN_ACCESS_DENIED`
- Digest mismatch → `409 AUTHORIZED_PLAN_MISMATCH`
- DB outages propagate without masking
- No competing baseline tables or second Alembic chain

## 4. Cross-Member Blockers

| Dependency | Owner | Current State | Required Action |
|---|---|---|---|
| `POST/GET /api/v1/baselines`, revision-baseline endpoint | **Alan (M1)** | **MISSING** | Mount routes to unblock real-provider lifecycle tests |
| `WorkflowRead.requirements_baseline` | **Alan (M1)** | **MISSING** | Add `requirements_baseline: Optional[Dict[str, Any]] = None` to `WorkflowRead` for frontend display |
| `WorkflowCreate.requirements_baseline` persistence | **Alan (M1)** | In PR #26 | Merge PR #26 |
| M5 live baseline consumption binding | **Member 5** | Schema-verified | Unblocks after Alan's routes merged |
| M6 live revision-scoped retrieval | **Member 6** | Adapter integrated | Unblocks after Alan's routes merged |

## 9. Test Results

### Member 2 Focused Suite (`integration/member2-fixes` @ `5edca0d`)
```
python -B -m pytest backend/tests/test_member2_contract_and_readiness.py \
  backend/tests/test_member2_authoritative_integration.py \
  backend/tests/test_official_plan_assembly.py \
  backend/tests/test_strict_plan_validation.py \
  backend/tests/test_requirements_baseline_graph_preservation.py \
  -q -p no:cacheprovider
```
**Result: `68 passed, 4 skipped` — exit code 0**

(4 skipped: `test_m1_authorized_plan_reader_contract_when_available`, `test_generate_to_save_baseline_preservation_controlled_provider`, `test_m1_real_provider_full_baseline_workflow_revision_and_restart_lifecycle`, `test_m1_real_provider_promotion_restoration_and_digest_rejection`)

### Full Backend Suite
```
python -B -m pytest backend/tests -q -p no:cacheprovider
```
**Result: `695 passed, 6 skipped` — exit code 0**

(10 more passing than previous session — Sona's PR #30 tests now included)

### Common Branch (`1ab15c3`) Full Suite
```
python -B -m pytest backend/tests -q -p no:cacheprovider
```
**Result: `6 failed, 775 passed, 2 skipped` — exit code 1**

(6 failures: pre-existing `test_gemini_compatibility_probes` — M6-owned, absent from M2 branch)

### M2 Tests on Alan's Updated Provider (`62ad634` with M2 files applied)
- `test_baseline_persistence.py`: **9 passed**
- `test_pr26_corrections.py`: **4 passed**
- `test_member2_contract_and_readiness.py`: **21 passed, 2 skipped**

### Startup Composition (Phase 2 — VERIFIED)
All 7 claims: discovery, instantiation, `app.state` mounting, lifespan persistence, no fake, 503 fail-closed, priority ordering.

### HTTP Error Contracts (Phase 3 — VERIFIED)
All 6 scenarios: 503, 404, 403, 403/409, 422, unauthenticated.

### Save-DTO Investigation — 3 issues, all owned by Alan (PR #26)

### Restart Persistence — **NOT TESTED** (blocked on `/api/v1/baselines` routes)

### `git diff --check` — **CLEAN**

## 10. Provider & Registration Interfaces (for Alan)

- `build_authoritative_registration_envelope(plan)` — `1.0.0` baseline + `1.1.0` snapshot, canonical SHA-256
- `register_authoritative_baseline(plan, registrar=...)` — never treats local IDs as proof of registration
- `Member1AuthorizedPlanAdapter(lookup_fn=...)` and `M1AuthorizedPlanReader()` both implement `AuthorizedPlanSource`
- `configure_authorized_plan_reader(app, ...)` auto-discovers `M1AuthorizedPlanReader` at startup

Outstanding M1 items: `POST /api/v1/baselines`, `GET /api/v1/baselines/{id}`, `GET /api/v1/workflows/{id}/revisions/{id}/baseline`, `WorkflowRead.requirements_baseline`.

---

**Verification Branch:** `integration/member2-fixes` @ `5edca0d` (see push confirmation)
**New Approved Common Checkpoint:** `integration/assembly-dec10` @ `1ab15c3074597f29f2347ce2b57e31e565a7cd48`
**Alan's Updated Provider Branch:** `integration/member1-baseline-provider` @ `62ad6349f3c7eab67296a5fd4eb1c50399e94dc4`

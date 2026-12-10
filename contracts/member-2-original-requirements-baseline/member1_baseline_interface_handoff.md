# Member 1 Baseline Storage & Authority Interface Handoff (`Member 2` → `Member 1`)

- **Target Owner:** Member 1 (`origin/feat/m2-backend-workflow-crud`, verified SHA `6165c83ab765adb70c867e75657fb1a15226243e`)
- **Status:** `PENDING MEMBER 1 IMPLEMENTATION / BLOCKED FOR AUTHORITATIVE PERSISTENCE`

---

## 1. What Was Verified Directly on Member 1 (`6165c83`)

Member 1 currently implements:
- `backend/app/core/security.py`: `HostPrincipal`, `get_current_principal` (`X-Principal-ID`, `X-User-ID`, `Authorization: Bearer ...`, `X-API-Key`), `authorize_workflow_owner`.
- `backend/app/models/workflow.py`: `WorkflowModel`, `WorkflowRevisionModel`, `WorkflowExecutionModel`, `WorkflowRecoveryModel`.
- `backend/app/api/v1/endpoints/workflows.py` & `backend/app/services/workflow_service.py`: CRUD, revisions (`get_revision`, `diff_revisions`, `promote_revision`, `restore_revision`), executions, and recoveries.

**Exact Missing Baseline Functionality on Member 1 (`6165c83`):**
1. No immutable requirements baseline table/model (`RequirementBaselineModel` / `WorkflowBaselineBindingModel` absent).
2. No `requirements_baseline` column or metadata binding on `WorkflowModel` / `WorkflowRevisionModel` (including revision creation, update, promote, and restore).
3. No baseline registration endpoint (e.g. `POST /api/v1/baselines`).
4. No owner-scoped baseline retrieval/verification endpoint (e.g. `GET /api/v1/baselines/{baseline_id}` or `GET /api/v1/workflows/{workflow_id}/revisions/{revision_id}/baseline`).
5. No server-side canonical SHA-256 digest computation / mismatch (`HTTP 409`) enforcement.

---

## 2. Exact Member 1-Owned Files Requiring Changes (Do Not Edit by Member 2)

1. `backend/app/models/workflow.py` (add/link immutable baseline table & `(workflow_id, revision_id) -> baseline` binding or revision column + Alembic migration `backend/alembic/versions/`)
2. `backend/app/schemas/workflow.py` (carry `requirements_baseline: {"baseline_id": "bl-<16hex>", "baseline_digest": "<64hex>"}` on `WorkflowCreate`, `WorkflowRead`, `WorkflowRevisionRead`)
3. `backend/app/services/workflow_service.py` (immutable create/bind/verify/readback helpers + `authorize_workflow_owner` enforcement + `HTTP 409` on digest mismatch/mutation)
4. `backend/app/api/v1/endpoints/workflows.py` and/or `backend/app/api/v1/router.py` (expose authoritative register & retrieval routes)

---

## 3. Proposed Authoritative Endpoints & Request/Response Format

1. **Register Immutable Baseline (`POST /api/v1/baselines`):**
   - **Auth:** `Depends(get_current_principal)` (binds `owner_id = principal.principal_id`).
   - **Request Body:** Conforms to `OriginalRequirementsBaselinePayload` (`original_requirements_baseline.schema.json` — sample in `baseline_registration_request.json`).
   - **Server Action:** Canonicalize payload per `baseline_canonicalization_and_digest.md`, compute `baseline_digest = sha256(canonical_json)` and `baseline_id = f"bl-{baseline_digest[:16]}"`, verify any client-supplied compatibility digest matches (`HTTP 409` if mismatched), store append-only row (`HTTP 201 Created` or idempotent `200 OK` if identical).
   - **Response (`201`):** `{ "baseline_id": "bl-<16hex>", "baseline_digest": "<64hex>", "source_text_digest": "<64hex>", "baseline_schema_version": "1.0.0", "baseline_authority": "member1_authoritative", "owner_id": "<principal_id>", "created_at": "..." }`.

2. **Bind & Preserve on Workflow Save / Revision (`POST /api/v1/workflows`, `PUT /api/v1/workflows/{id}`, `POST .../revisions/.../restore`):**
   - Accept optional `requirements_baseline: {"baseline_id", "baseline_digest"}`, verify against Member 1 baseline table & owner (`404`/`403`/`409`), bind immutably to `(workflow_id, revision_id)`, and include `requirements_baseline` on `WorkflowRead` and `WorkflowRevisionRead`.

3. **Authorized Scoped Retrieval (`GET /api/v1/baselines/by-revision/{workflow_id}/{revision_id}` & `GET /api/v1/baselines/{baseline_id}`):**
   - **Auth:** `authorize_workflow_owner(workflow, principal)` (`HTTP 403` cross-owner, `HTTP 404` missing, `HTTP 409` if `expected_digest` mismatches).
   - **Response:** Returns immutable `original_text`, `project_objective`, `structured_requirements` (`REQ-*`), typed `acceptance_criteria` (`AC*`), `edge_cases`, `test_scenarios`, `baseline_id`, `baseline_digest`, `baseline_authority: "member1_authoritative"`.

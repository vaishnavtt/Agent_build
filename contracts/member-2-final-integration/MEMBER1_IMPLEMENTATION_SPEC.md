# Member 1 Authoritative Baseline Implementation Specification

- **Target Owner:** Member 1
- **Inspected Member 1 Branch & SHA:** `origin/feat/m2-backend-workflow-crud` @ `6165c83ab765adb70c867e75657fb1a15226243e` (status: handoff specification requiring Member 1 implementation & verification)
- **Producer Branch:** `member-2`
- **Producer Baseline Contract Reference:** `contracts/member-2-original-requirements-baseline/original_requirements_baseline.schema.json` (Baseline Schema `1.0.0`, Execution Plan Compatibility `1.1.0`)
- **Host Assembly Reference:** `origin/integration/assembly-dec10` @ `0aa3749` (`backend/app/api/v1/endpoints/official_generation.py` defines `AuthorizedPlanReader.read(request, baseline_id, baseline_digest) -> ExecutionPlanResponse | None`)

---

## 1. Existing Implementation Verified vs. Missing vs. Required (`6165c83`)

Inspected directly in `origin/feat/m2-backend-workflow-crud` (`6165c83`):
- **Verified Existing Implementation:**
  - `backend/app/api/v1/router.py`: Mounts `health.router`, `workflows.router` (`/workflows`), and `executions.router` (`/executions`).
  - `backend/app/core/security.py`: `HostPrincipal`, `get_current_principal` (`X-Principal-ID`, `X-User-ID`, `Authorization: Bearer ...`, `X-API-Key`), and `authorize_workflow_owner`.
  - `backend/app/models/workflow.py`: `WorkflowModel`, `WorkflowRevisionModel`, `WorkflowExecutionModel`, `WorkflowRecoveryModel`, `WorkflowModel.to_canonical_dict()`.
  - `backend/app/schemas/workflow.py`: `WorkflowBase`, `WorkflowCreate` (with `parse_canonical_format`), `WorkflowUpdate`, `WorkflowRead` (with `sync_workflow_json`), `WorkflowRevisionRead`.
  - `backend/app/services/workflow_service.py`: `WorkflowService` (`create_workflow`, `update_workflow`, `get_workflow`, `list_workflows`, `get_revision`, `promote_revision`, `diff_revisions`, `restore_revision`) & `RevisionLifecycle` (`create_initial_revision`, `create_next_revision`).
  - `backend/alembic/versions/002_revisions_recovery_and_telemetry.py`: Adds `owner_id`, `active_revision_id`, `current_revision_number`, `workflow_revisions`, `workflow_recoveries`.
- **Verified Missing Implementation (Observed Gaps / Root Causes):**
  1. No `baselines` router or endpoints in `router.py`.
  2. No immutable `requirement_baselines` or `workflow_baseline_bindings` database tables in `models/workflow.py` or Alembic `002`.
  3. No canonical UTF-8 / SHA-256 baseline digest verification or ID enforcement on Member 1.
  4. `WorkflowBase` / `WorkflowCreate` / `WorkflowUpdate` / `WorkflowRead` omit `requirements_baseline` (`extra="ignore"` drops top-level `requirements_baseline`; `WorkflowRead.sync_workflow_json` omits it from `metadata`).
  5. `WorkflowService.create_workflow` hardcodes `workflow_json=None` and synthesizes `WorkflowModel.to_canonical_dict()` without `requirements_baseline`.
  6. `RevisionLifecycle.create_initial_revision` / `create_next_revision`, `promote_revision`, and `restore_revision` snapshot/copy `nodes`, `edges`, `configuration` and rebuild `workflow_json` without preserving or inheriting `requirements_baseline`.
  7. No `AuthorizedPlanReader` implementation wired to `app.state.authorized_plan_reader` for `origin/integration/assembly-dec10` (`official_generation.py` fails closed with `HTTP 503 BASELINE_VERIFICATION_UNAVAILABLE`).

---

## 2. Required Implementation Across All 12 Member 1 Baseline Requirements

### Requirement 1 – Authoritative Baseline Storage (`backend/app/models/workflow.py` + Alembic `003`)
Create Alembic migration `003_immutable_requirements_baseline.py` (`down_revision = '002_revisions_recovery_and_telemetry'`):
- Add **`requirement_baselines`** (`RequirementBaselineModel`):
  - `baseline_id: String(64)` PK (`^bl-[0-9a-f]{16}$`), indexed
  - `baseline_digest: String(64)` NOT NULL UNIQUE (`^[0-9a-f]{64}$`), indexed
  - `source_text_digest: String(64)` NOT NULL, indexed
  - `clarification_fingerprint: String(64)` NOT NULL
  - `baseline_schema_version: String(20)` NOT NULL default `"1.0.0"`
  - `owner_id: String(100)` NOT NULL, indexed
  - `parent_baseline_id: String(64)` nullable, indexed
  - `original_text: Text` NOT NULL
  - `project_objective: Text` NOT NULL
  - `clarification_answers: JSON` NOT NULL
  - `requirements_json: JSON` NOT NULL
  - `acceptance_criteria_json: JSON` NOT NULL
  - `edge_cases_json: JSON` NOT NULL default list
  - `test_scenarios_json: JSON` NOT NULL default list
  - `plan_snapshot_json: JSON` nullable (for `AuthorizedPlanReader` readback of immutable `ExecutionPlanResponse` `1.1.0`)
  - `created_at: DateTime(timezone=True)` NOT NULL
- Enforce append-only immutability (reject `UPDATE`/`DELETE` mutations on stored baseline records; altered criteria must create a new baseline record with `parent_baseline_id`).

### Requirement 2 – Baseline Registration (`POST /api/v1/baselines`)
Create `backend/app/api/v1/endpoints/baselines.py` and mount at `/baselines` in `backend/app/api/v1/router.py`:
- Authenticate via `principal: HostPrincipal = Depends(get_current_principal)`.
- Accept `OriginalRequirementsBaselinePayload` (`baseline_schema_version: "1.0.0"`, `original_requirements`, `structured_requirements` with `REQ-*`, `acceptance_criteria` with `AC*`, `edge_cases`, `test_scenarios`, and optional compatibility `baseline_id` / `baseline_digest`).
- Recompute authoritative `baseline_digest` and `baseline_id` server-side; return **HTTP `409 Conflict`** if caller-supplied `baseline_digest` or `baseline_id` mismatches server computation.
- Return **HTTP `201 Created`** on new registration (or **HTTP `200 OK`** idempotently if identical `(baseline_id, baseline_digest)` already exists for the authorized owner) with `"baseline_authority": "member1_authoritative"`, `owner_id`, `baseline_id`, `baseline_digest`, `source_text_digest`, `baseline_schema_version`.

### Requirement 3 – Authorized Baseline Retrieval
- **`GET /api/v1/baselines/{baseline_id}`:** Requires `Depends(get_current_principal)`; optional `expected_digest: Optional[str]`. Returns **HTTP `404`** if missing, **HTTP `403`** if unauthorized cross-owner access, **HTTP `409`** if `expected_digest` mismatches, or **HTTP `200`** with full stored `original_requirements`, `structured_requirements`, `acceptance_criteria`, `edge_cases`, `test_scenarios`, and `"baseline_authority": "member1_authoritative"`.
- **`GET /api/v1/workflows/{workflow_id}/revisions/{revision_id}/baseline`:** Enforces workflow lookup (`404`) + `authorize_workflow_owner(workflow, principal)` (`403`) + bound `(workflow_id, revision_id)` lookup (`404` if unbound) + `expected_digest` check (`409` on mismatch), enabling Member 3, Member 5, Member 6, and `AuthorizedPlanReader`.

### Requirement 4 – Canonical UTF-8 Serialization
Use identical canonical rules to Member 2 (`backend/app/services/baseline_service.py`) and Member 5 (`definition_digest.py`):
- Encoding: UTF-8 (`ensure_ascii=False`)
- Key ordering: recursive `sort_keys=True` on string-keyed dicts
- Separators: compact `separators=(",", ":")`
- Finite numbers only: `allow_nan=False` (reject `NaN`, `Infinity`, non-string dict keys with `HTTP 422`).

### Requirement 5 – SHA-256 Digest Verification
- Canonical projection: `{"original_text": " ".join(original_text.strip().split()), "clarification_answers": trimmed_answers, "requirements": ..., "acceptance_criteria": ..., "edge_cases": ..., "test_scenarios": ...}` (excludes `baseline_id`, `owner_id`, `created_at`).
- Compute `baseline_digest = hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()` and verify on registration, lookup (`expected_digest`), workflow bind, save, reload, and `AuthorizedPlanReader.read`. Mismatches MUST fail closed with **HTTP `409 Conflict`**.

### Requirement 6 – Baseline ID & Digest Validation
- Enforce Pydantic patterns matching Member 2 & Member 3 (`RequirementsBaselineReference`):
  - `baseline_id`: `^bl-[0-9a-f]{16}$` (`f"bl-{baseline_digest[:16]}"`)
  - `baseline_digest`: `^[0-9a-f]{64}$`
- Reject blank strings, partial references (ID without digest or vice versa), or extra properties (`ConfigDict(extra="forbid", frozen=True)`).

### Requirement 7 – Owner / Principal Authorization
- Use `get_current_principal` and `authorize_workflow_owner` (`backend/app/core/security.py`).
- Enforce principal ownership on both standalone baselines (`record.owner_id == principal.principal_id` unless `principal.is_admin`) and workflow-bound baselines; unscoped/cross-owner queries must return `403` / `404` and never leak baseline content or `AuthorizedPlanReader` plans.

### Requirement 8 – Durable Workflow-to-Baseline Binding
- Add **`workflow_baseline_bindings`** (`id`, `workflow_id` FK `workflows.id`, `revision_id` FK `workflow_revisions.id`, `baseline_id` FK `requirement_baselines.baseline_id`, `baseline_digest`, `bound_at`, unique index `(workflow_id, revision_id)`).
- Bind `(workflow_id, revision_id)` atomically during `WorkflowService.create_workflow`, `update_workflow`, `promote_revision`, and `restore_revision` whenever a workflow carries `requirements_baseline`.

### Requirement 9 – Preservation in `WorkflowCreate` and `WorkflowRead` (`backend/app/schemas/workflow.py`)
- Add `RequirementsBaselineReference` (`baseline_id`, `baseline_digest`, `extra="forbid"`, `frozen=True`) as `requirements_baseline: Optional[RequirementsBaselineReference] = None` on `WorkflowBase`, `WorkflowCreate`, `WorkflowRead`, and `WorkflowRevisionRead`.
- In `WorkflowCreate.parse_canonical_format`, read `meta.get("requirements_baseline")` and reject (`ValueError` -> `HTTP 422`) if conflicting root vs. `metadata.requirements_baseline` values are supplied.
- In `WorkflowRead.sync_workflow_json`, retain `requirements_baseline` inside `workflow_json["metadata"]` alongside flat `WorkflowRead.requirements_baseline`.

### Requirement 10 – Preservation in `WorkflowModel` and Workflow JSON (`backend/app/models/workflow.py`, `workflow_service.py`)
- Add `requirements_baseline = Column(JSON, nullable=True)` on `WorkflowModel` and `WorkflowRevisionModel`.
- Fix `WorkflowService.create_workflow`: stop discarding `workflow_in.workflow_json` / `requirements_baseline`; set `db_obj.requirements_baseline` from `workflow_in.requirements_baseline`, populate `db_obj.workflow_json = db_obj.to_canonical_dict()`, and ensure `WorkflowModel.to_canonical_dict()` includes `"requirements_baseline"` inside `payload["metadata"]` when set.

### Requirement 11 – Revision Snapshot Preservation
- Ensure `RevisionLifecycle.create_initial_revision` (`rev1`) and `RevisionLifecycle.create_next_revision` (`revN`) persist `revision.requirements_baseline = workflow.requirements_baseline` and snapshot `to_canonical_dict()` containing `snapshot["metadata"]["requirements_baseline"]`.

### Requirement 12 – Baseline Inheritance Across Workflow Updates, Promotions & Restorations
- In `WorkflowService.update_workflow`: preserve existing `db_obj.requirements_baseline` when omitted from `WorkflowUpdate`, copy it into every new `WorkflowRevisionModel` and `workflow_baseline_bindings` row, and reject (`HTTP 409`) any attempt to strip, overwrite, or supply a mismatched `requirements_baseline`.
- In `WorkflowService.promote_revision` and `WorkflowService.restore_revision`: preserve `workflow.requirements_baseline` cleanly across active promotion and restored forward revisions without recomputing `baseline_id` or `baseline_digest`.

---

## 3. Acceptance Tests Member 1 Must Pass Before Sign-Off

1. **Registration & Digest Parity:** Registering Member 2's `baseline_registration_request.json` via `POST /api/v1/baselines` returns `201 Created` with exact `bl-cfcce7d439f725a5` and `cfcce7d439f725a5a315a03369d4c3814c0ba5f8892450b7f4fa3f1afebf9959`.
2. **Tamper / Digest Mismatch Rejection:** Registering or looking up with an altered `baseline_digest` / `expected_digest` returns `HTTP 409 Conflict`.
3. **Access Control:** Requests from a different `X-Principal-ID` receive `HTTP 403 Forbidden` on baseline retrieval and bound workflow creation/lookup.
4. **Immutability:** Repeated registration with modified criteria against an existing `baseline_id` returns `409 Conflict` (never overwrites).
5. **Create, Reload & Binding Persistence:** `POST /api/v1/workflows` accepting Member 3's flat DTO or canonical document retains identical `requirements_baseline` across `GET /api/v1/workflows/{id}`, `WorkflowRead`, `workflow_revisions` (`rev1`), and `workflow_baseline_bindings` (verified after fresh DB session reload).
6. **Revision Inheritance & Restore:** `PUT /api/v1/workflows/{id}` (`rev2`), `promote_revision`, and `restore_revision` inherit the identical `(baseline_id, baseline_digest)` in snapshots and bindings while rejecting removal or substitution with `HTTP 409`.
7. **Assembly Integration (`AuthorizedPlanReader`):** `POST /api/v1/workflows/generate` in `origin/integration/assembly-dec10` (`official_generation.py`) resolves the bound plan through Member 1's reader, returning `201 Created` with preserved `requirements_baseline` for authorized callers and `403`/`404`/`409` on denial/missing/mismatch.

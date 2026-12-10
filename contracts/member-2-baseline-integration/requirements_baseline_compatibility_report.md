# Proposed `requirements_baseline` Field Placement Compatibility Report

Verified by direct inspection across:
- **Member 2 (`member-2`):** `backend/app/schemas/requirement_analysis.py`, `backend/app/services/baseline_service.py`
- **Member 3 (`origin/feat/member-3-workflow-generation` @ `4995afc`):** `backend/app/schemas/workflow.py`, `backend/app/services/workflow/generator.py`, `modifier.py`, `versioning.py`
- **Member 1 (`origin/feat/m2-backend-workflow-crud` @ `6165c83`):** `backend/app/schemas/workflow.py`, `backend/app/models/workflow.py`, `backend/app/services/workflow_service.py`
- **Member 6 (`origin/feature/member6-self-repair` @ `52b0e5d`):** `backend/app/services/repair/consumer_adapter.py`
- **Shared & Frontend:** `shared/workflow.schema.json`, `shared/types.ts`, `frontend/src/types/index.ts`

---

## 1. Compatibility Matrix by Placement & Consumer

| Placement / Surface | Actual Code Behavior Inspected | Decision Label | Notes |
|---|---|---|---|
| **A. Flat Workflow DTO (`requirements_baseline` on `WorkflowCreate` / `WorkflowBase` / `WorkflowRead`)** | Member 3 `4995afc`: `WorkflowBase` inherits `WorkflowBaselineCarrier` (`baseline_id`: `^bl-[0-9a-f]{16}$`, `baseline_digest`: `^[0-9a-f]{64}$`, `frozen=True`, `extra="forbid"`) — accepts & preserves exact pair.<br>Member 1 `6165c83`: `WorkflowCreate` & `WorkflowRead` omit `requirements_baseline`; Pydantic `extra="ignore"` **silently drops** top-level `requirements_baseline`, and `WorkflowRead.sync_workflow_json` omits it from synthesized `metadata`. | **`COMPATIBLE`** (Member 3 `4995afc`)<br>**`INCOMPATIBLE` / `REQUIRES_MEMBER_1_CONFIRMATION`** (Member 1 `6165c83`) | Member 1 must add `requirements_baseline` to `WorkflowBase`/`WorkflowCreate`/`WorkflowRead` + DB persistence + revision inheritance. |
| **B. React Flow Payload (`requirements_baseline` at payload root)** | Member 3 `4995afc`: `WorkflowGenerator.to_react_flow` emits top-level `requirements_baseline` and `from_react_flow` restores it cleanly without recomputing digests. | **`COMPATIBLE`** (Member 3 backend `4995afc`) | Preserved identically across layout/position edits on M3 backend. |
| **B2. Frontend TypeScript Interfaces (`shared/types.ts`, `frontend/src/types/index.ts`)** | `WorkflowMetadata` / `WorkflowDefinition` in `shared/types.ts` and `ExecutionPlanResponse` in `frontend/src/types/index.ts`: `shared/types.ts` lacks `requirements_baseline` on `WorkflowMetadata`; TS interfaces do not model `requirements_baseline` carrier on saved workflow objects yet. | **`REQUIRES_MEMBER_3_CHANGE`** (shared/frontend types) | Strict TS object literals for `WorkflowMetadata` omit `requirements_baseline` until added cleanly to shared types. |
| **C. Canonical Graph (`metadata.requirements_baseline`)** | Member 3 `4995afc`: `to_workflow_definition` writes `metadata["requirements_baseline"]`; `from_workflow_definition` and Member 6 `_baseline(graph)` both enforce `metadata.requirements_baseline` **only** (forbidding root `"requirements_baseline"`). `shared/workflow.schema.json` allows `additionalProperties` on `metadata`, though `requirements_baseline` is not yet explicitly documented under `metadata.properties`. | **`COMPATIBLE`** (Member 3 `4995afc` & Member 6 `52b0e5d`)<br>**`REQUIRES_MEMBER_1_CONFIRMATION`** (for DB `workflow_json` retention & revision copy) | Single baseline identity & digest preserved end-to-end when stored in `metadata.requirements_baseline`. |
| **D. Persistence & Revision Inheritance (`Member 1`)** | Member 1 `WorkflowService.create_workflow` / `update_workflow` / `RevisionLifecycle`: no `requirements_baseline` validation, no `workflow_baseline_bindings` table, and `WorkflowRead.sync_workflow_json` does not propagate `requirements_baseline`. | **`INCOMPATIBLE` / `REQUIRES_MEMBER_1_CONFIRMATION`** | Member 1 changes needed to persist & inherit `(baseline_id, baseline_digest)` across save/reload/revision/restore. |

---

## 2. Invariant Preserved Across Transformations

All three placements represent the exact same immutable identity (`baseline_id`, `baseline_digest`):
`flat DTO (requirements_baseline) -> React Flow payload (requirements_baseline) -> canonical graph (metadata.requirements_baseline) -> persisted/reloaded graph`
Never recomputed and never split into three independent baseline references.

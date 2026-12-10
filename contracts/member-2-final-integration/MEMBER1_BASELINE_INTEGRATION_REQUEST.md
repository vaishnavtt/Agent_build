# Member 1 Baseline Integration Request (`BLOCKED` Findings)

- **Owner:** Member 1 (`origin/feat/m2-backend-workflow-crud` @ `6165c83ab765adb70c867e75657fb1a15226243e`)
- **Producer:** Member 2 (`member-2`)

## Empirical Findings Observed in M1 Source (`6165c83`)

1. No baseline database model or registration/lookup API route exists in `backend/app/models/workflow.py`, `backend/alembic/versions/002_revisions_recovery_and_telemetry.py`, or `backend/app/api/v1/router.py`.
2. Isolated SQLite execution of Member 1 `WorkflowCreate`, `WorkflowService.create_workflow`, `get_workflow`, `update_workflow`, and `WorkflowRead` against Member 3's (`4995afc`) flat DTO and canonical graph proved:
   - `WorkflowCreate.model_validate(flat_payload)` drops top-level `requirements_baseline`.
   - `WorkflowCreate.model_validate(canonical_doc)` + `WorkflowService.create_workflow(...)` strips `metadata.requirements_baseline` from `reloaded.workflow_json.metadata`, `rev1.snapshot.metadata`, `rev2.snapshot.metadata`, and `WorkflowRead`.

## Required Next Actions for Member 1

1. Add immutable original requirements baseline storage and canonical SHA-256 verification (`^bl-[0-9a-f]{16}$`, `^[0-9a-f]{64}$`, `HTTP 409` on digest mismatch).
2. Add `HostPrincipal` / `authorize_workflow_owner` scoped baseline registration (`POST /api/v1/baselines`) and retrieval (`GET /api/v1/baselines/{baseline_id}` & revision lookup).
3. Support `requirements_baseline` in `WorkflowCreate` / `WorkflowUpdate` / `WorkflowRead` and preserve `metadata.requirements_baseline` in `WorkflowModel`, `WorkflowRevisionModel` (`rev1`, `rev2`), promote, and restore.

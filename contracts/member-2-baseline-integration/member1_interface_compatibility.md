# Member 1 Baseline Interface Compatibility Report

- **Inspected Member 1 Branch:** `origin/feat/m2-backend-workflow-crud`
- **Inspected Member 1 Commit SHA:** `6165c83ab765adb70c867e75657fb1a15226243e`
- **Inspected Files:**
  - `backend/app/models/workflow.py` (`WorkflowModel`, `WorkflowRevisionModel`, `WorkflowExecutionModel`, `WorkflowRecoveryModel`)
  - `backend/app/schemas/workflow.py` (`WorkflowBase`, `WorkflowCreate`, `WorkflowUpdate`, `WorkflowRead`, `WorkflowRevisionRead`)
  - `backend/app/core/security.py` (`HostPrincipal`, `get_current_principal`, `authorize_workflow_owner`)
  - `backend/app/api/v1/router.py` and `backend/app/api/v1/endpoints/workflows.py`
  - `backend/app/services/workflow_service.py`
  - `backend/alembic/versions/002_revisions_recovery_and_telemetry.py`

---

## Compatibility Table

| Interface | Actual Implementation on Member 1 (`6165c83`) | Member 2 Compatibility |
|---|---|---|
| **Baseline ID** | Not implemented on `origin/feat/m2-backend-workflow-crud`. Local compatibility IDs on `member-2` use `bl-<16 lowercase hex>` (`^bl-[0-9a-f]{16}$`). | **BLOCKED** |
| **Baseline digest** | Not implemented on `origin/feat/m2-backend-workflow-crud`. Local compatibility digests on `member-2` use canonical UTF-8 SHA-256 hex (`^[0-9a-f]{64}$`). | **BLOCKED** |
| **Authorized lookup** | Only workflow/revision CRUD exists (`GET /api/v1/workflows/{workflow_id}`, `GET .../revisions/...` scoped via `get_current_principal` + `authorize_workflow_owner`). No baseline lookup route or service method exists on M1. | **BLOCKED** |
| **Durable binding** | Not implemented (`WorkflowModel` and `WorkflowRevisionModel` do not carry `requirements_baseline` columns, and `workflow_baseline_bindings` table is absent from M1 migration `002`). | **BLOCKED** |
| **Revision inheritance** | `RevisionLifecycle` in `backend/app/services/workflow_service.py` clones `WorkflowModel.to_canonical_dict()` into `WorkflowRevisionModel.snapshot`, while `WorkflowRead.sync_workflow_json` rebuilds `metadata` without `requirements_baseline`. No automatic baseline inheritance exists. | **BLOCKED** |
| **Immutable storage** | Revisions (`WorkflowRevisionModel`) are append-only snapshots with `is_active`/`is_verified` and stale-revision `base_revision_number` checks, but no immutable requirements-baseline table or digest enforcement (`HTTP 409`) exists on M1. | **BLOCKED** |

---

## Summary of Findings

- **Member 1 Authentication Exists (`HostPrincipal`):** `get_current_principal` resolves caller identity from `X-Principal-ID`, `X-User-ID`, `Authorization: Bearer ...`, or `X-API-Key`, and `authorize_workflow_owner` enforces ownership.
- **No Authoritative Baseline Backend Yet:** Member 1's branch has zero baseline schemas, models, routes, or canonical digest checks. Member 2 must not fabricate M1 persistence or claim Member 1 approval.

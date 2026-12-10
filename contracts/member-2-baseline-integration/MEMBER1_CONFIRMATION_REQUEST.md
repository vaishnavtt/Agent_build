# Direct Confirmation Request to Member 1 — Baseline Reference Integration

- **To:** Member 1 Owner (`origin/feat/m2-backend-workflow-crud` @ `6165c83ab765adb70c867e75657fb1a15226243e`)
- **From:** Member 2 — AI Requirement Analysis & Agent Architect (`member-2`)
- **Status:** `AWAITING MEMBER 1 OWNER CONFIRMATION` (Direct chat/notification to Member 1 unavailable in this environment; no approval assumed.)

---

## Background Verified in Code

Inspection of `origin/feat/m2-backend-workflow-crud` (`6165c83`) confirmed:
- `WorkflowCreate`, `WorkflowUpdate`, and `WorkflowRead` in `backend/app/schemas/workflow.py` do **not** declare `requirements_baseline` (Pydantic drops extra fields on `WorkflowCreate`, and `WorkflowRead.sync_workflow_json` rebuilds `metadata` without `requirements_baseline`).
- `WorkflowModel` and `WorkflowRevisionModel` in `backend/app/models/workflow.py` have no baseline identity/digest columns or immutable baseline table/binding.
- `backend/app/api/v1/endpoints/workflows.py` and `router.py` expose no baseline registration or owner-scoped baseline lookup endpoints.

At the same time, Member 3 (`origin/feat/member-3-workflow-generation` @ `4995afc`) and Member 6 (`origin/feature/member6-self-repair` @ `52b0e5d`) carry `requirements_baseline` (`{"baseline_id": "bl-<16hex>", "baseline_digest": "<64hex>"}`), and Member 3's public `POST /api/v1/workflows/generate` fails closed with `HTTP 503 BASELINE_VERIFICATION_UNAVAILABLE` until Member 1 provides authoritative verification.

---

## Items Requiring Explicit Confirmation from Member 1

1. **Wrapper Field Approval:** Confirm whether `"requirements_baseline": {"baseline_id": "...", "baseline_digest": "..."}` is the accepted reference wrapper across flat workflow DTOs (`WorkflowCreate`, `WorkflowRead`), React Flow payloads, and canonical `metadata.requirements_baseline`.
2. **Authoritative Placement:** Confirm whether authoritative persistence reads from the flat `WorkflowCreate.requirements_baseline`, `workflow_json.metadata.requirements_baseline`, or accepts/enforces equality when both are supplied.
3. **Authorized Lookup Interface:** Confirm exact endpoint path, HTTP method, response schema, and `HostPrincipal` / `authorize_workflow_owner` checks for scoped baseline lookup (proposed: `GET /api/v1/baselines/{baseline_id}` and `GET /api/v1/baselines/by-revision/{workflow_id}/{revision_id}`).
4. **Durable Binding & Revision Inheritance:** Confirm how saving a workflow (`POST /api/v1/workflows`) binds `(workflow_id, revision_id) -> (baseline_id, baseline_digest)` cleanly and how `PUT /api/v1/workflows/{id}`, `promote_revision`, and `restore_revision` inherit or retain the baseline reference without recomputation.
5. **Digest Verification & Format Confirmation:** Confirm whether Member 1 adopts Member 2's published formats (`^bl-[0-9a-f]{16}$` ID and canonical UTF-8 SHA-256 `^[0-9a-f]{64}$` digest) and returns `HTTP 409 Conflict` when a supplied digest fails lookup or graph-save verification.

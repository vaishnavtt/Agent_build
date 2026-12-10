# Member 3 Graph Preservation Handoff

- **Owner:** Member 3 (`origin/feat/member-3-workflow-generation` @ `4995afc97d15ab56a0dbc06e7f3da68554238f4d`)
- **Producer:** Member 2 (`member-2`)

## Verified Status

- **In-Process Transformations (`PASS`):** `prepare_official_plan`, `WorkflowGenerator.generate`, `to_react_flow`, `from_react_flow`, `to_workflow_definition`, `from_workflow_definition`, and `WorkflowModifier` preserve exact `requirements_baseline` (`bl-cfcce7d439f725a5`) and `conn_T1_T2`, while forbidding root `requirements_baseline` on canonical graphs.
- **Public Endpoint (`BLOCKED` / Fail-Closed):** `POST /api/v1/workflows/generate` fails closed with `HTTP 503 BASELINE_VERIFICATION_UNAVAILABLE` on Echo (awaiting Member 1 verification) and `HTTP 422 EXECUTION_PLAN_NOT_READY` on Contradictory.

## Required Next Actions for Member 3

1. Bind `_require_authoritative_baseline_verification()` in `backend/app/api/v1/endpoints/workflows.py` to Member 1's authoritative baseline lookup once published.
2. Ensure Member 3 save calls forward `requirements_baseline` to Member 1's updated workflow persistence route so saved workflows and revisions retain the baseline reference.
3. Coordinate with frontend/shared owners to include `requirements_baseline?: { baseline_id: string; baseline_digest: string }` in `shared/types.ts` (`WorkflowMetadata`) and `shared/workflow.schema.json`.

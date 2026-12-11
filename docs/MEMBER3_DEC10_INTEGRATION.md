# Member 3 December 10 integration handoff

Assembly base: `d1a998a7fc31299859811c1c2432099f918830b6`. Original Member 3 backend: `4995afc97d15ab56a0dbc06e7f3da68554238f4d`. The original local frontend blobs remain in the original checkout.

| Protected source | Original Git blob |
|---|---|
| `frontend/src/context/WorkflowContext.tsx` | `b9de8ed8ed107e3feecc15c55f0b3dbb94908fa6` |
| `frontend/src/utils/workflowGeneration.ts` | `25ee7bbf35f68c331c24a4fbe89c6b5e4700ee35` |
| `frontend/tests/workflowGeneration.test.mjs` | `cd69e8e8c1b90d6a91da160a2f80bc54112e3c4e` |

The assembly already contains strict plan preflight, explicit graph generation, the canonical requirements carrier, and the B1C/B1D graph services. The frontend submits the full official Member 2 JSON object to the existing `POST /api/v1/workflows/generate` route. The assembly has no mounted prompt planner, so the existing prompt action reports that dependency. A successful response must have the submitted baseline pair and valid graph structure before replacing the canvas. Graph history, local save, and runtime serialization carry the canonical fields. A successful replacement crosses the existing workflow-view fence. Failed and stale generation responses leave execution selection and workflow history alone.

## Acceptance boundaries

- Member 1 must supply verified principal and owner scope, atomic workflow/revision plus baseline binding, and owner-scoped persistent readback.
- The host must configure `AuthorizedPlanReader.read(request, baseline_id, baseline_digest) -> ExecutionPlanResponse | None` in `backend/app/api/v1/endpoints/official_generation.py`. The reader must return the exact immutable plan only for the authorized principal. Member 2 `1ad5aeee4a27d296610ea95ffc4bcfe18244d5e7` supports stored identity/digest checks but its baseline service alone does not implement this host contract.
- Member 4 must dispatch the authorized persisted revision with a server-issued durable receipt. Member 5 must persist exact assertions for that revision, run and digest. The assembly does not mount the execution history endpoint used by the frontend. Production recovery remains disabled.
- Browser verification used actual local assembly endpoints and offline planner outputs. Clarification returned HTTP 422 and the ready Input-to-Output echo returned HTTP 503. Success, save/reload, second-subject denial and persisted assertions remain blocked at the real authority boundary. UI success coverage uses fixture responses only.

## Verification

Node 24 clean lockfile installation, 47 frontend tests, TypeScript and the production build passed. The provider tests include prior workflow-view, execution and repair regressions. The backend requires a disposable file-backed SQLite database for its threaded HTTP tests.

The final file-backed SQLite backend run passed 415 tests with the actual pinned Member 4 and Member 5 source archives. A separate detached probe used the assembly planner and graph generator, Member 4 runtime at `ef11b5cf04ee29edf4b1e5c55f1367513f031989`, and Member 5 evaluator at `a114aee5c0e09ee0ca1f89d36e9758d4ad16d283`. It verified Input.output to Output.input, the exact baseline pair, two real node logs, exact echo output, wrong-value rejection, and missing-evidence rejection. No persisted workflow, revision, run, or assertion was claimed.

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


## Post-merge Results and provider coordination

Common checkpoint: `0aa374951a8c3cba7ad4fd86575d3bf925fe89eb` (PR #2 merged). The editor Results tab had a hardcoded candidate score, profile, skills and email-delivery claim. It now shows unavailable pending an exact verified receipt. The existing Tests tab is explicitly labeled as demonstration data. Shared execution and reliability implementation remain with Members 4 and 5.

| Owner | Source and required interface | Acceptance evidence |
| --- | --- | --- |
| Member 1 | At `6165c83`, `backend/app/core/security.py:get_current_principal` accepts caller-derived identity, and `workflow_service.py:get_revision` is revision lookup. Supply a verified principal and action-scoped owner check. Save must atomically create the immutable canonical revision and bind the full baseline pair. Reload must return the exact authorized revision with its graph and baseline. | Authorized save and restart-safe readback preserve IDs, handles, conditions and configuration. Unknown owner or digest and failed binding yield no partial writes. |
| Member 2 | At `4d98a02`, `backend/app/services/baseline_service.py:assert_immutable_identity` checks stored ID and digest without subject scope. `lookup_bound_baseline` reads requirements and criteria for an existing binding and accepts an optional digest. With Member 1, supply `AuthorizedPlanReader.read(request, baseline_id, baseline_digest) -> ExecutionPlanResponse \| None` for the exact authorized immutable plan before generation. The assembly route has no reader configured. | Official ready echo returns 201 for a verified owner and yields the exact plan and pair. Unrelated owner, altered plan, or digest mismatch stop before graph generation; clarification remains 422. |
| Member 4 | `ebf6bd4` publishes `backend/app/services/member4_execution_adapter.py:Member4AuthorizedExecutionAdapter.execute/get_receipt`, depending on a host `AuthorizedRevisionReader`, `ExecutionReceiptStore`, and runner. The common assembly does not yet contain this adapter or its host bindings. | Execute the exact saved revision and preserve the server-generated run ID, terminal output, logs and metrics after restart. Deny unrelated subjects and prevent stale receipts from selecting a different graph or failed run. Test named ports and both conditional branches. Pinned engine evidence shows approval can execute both labeled paths and rejection terminates without traversing the rejected path. |
| Member 5 | At `a114aee`, `backend/app/services/reliability/assertion_evaluator.py:AssertionEvaluator.evaluate(assertion, execution_result)` evaluates evidence but does not itself provide the assembly with owner-scoped persisted Results. Provide revision/run/digest-scoped persisted assertion readback. | Exact echo passes, wrong output and missing evidence do not pass, and assertions reload only for the authorized revision and run. |

## Verified generation route at the approved foundation

The synchronized base is `45ff1b66ba8ee52e57f7386af83b05cb216ecb15`. When a host reader is configured, `official_generation.generate_workflow` requires the accepted JWT verifier and workflow-write permission before reader invocation. The reader must use `request.state.verified_principal` for owner-scoped lookup. Member 2's existing `verify_authorized_plan_readback` verifies the full digest and exact submitted plan before the existing graph pipeline. Invalid or non-ready plans still return 422, and an unconfigured reader returns 503.

- Member 1: wire the verified subject to an owner-scoped immutable baseline lookup and an atomic canonical workflow/revision plus baseline write. Existing `workflows.create_workflow` and `get_workflow_revision` expose protected graph persistence and revision readback, but `schemas.workflow.WorkflowCreate` does not accept the baseline pair. Prove both revision and binding roll back on failure and survive restart on success.
- Member 2: compose `baseline_payload.Member1AuthorizedPlanAdapter(lookup_fn=...)` with that actual lookup. Its input is the verified request, baseline ID, and full digest. Return the exact stored plan or deny; verify unknown ID, wrong digest, wrong principal and exact-plan tampering stop before generation.
- Member 4: mount dispatch with the existing authorized revision reader and receipt store against the exact bound revision. Verify server-issued identity, named ports, output, and receipt readback by the owner after restart.
- Member 5: consume the exact persisted revision, run and digest from that receipt, persist assertion outcomes, and expose owner-scoped readback.
- Frontend: the existing API uses a Bearer token. The common UI currently surfaces authentication availability and has no approved session token provider. Local editor persistence remains local. Wire the approved session once available and run real browser echo save/reload and second-user denial.

Generation is still non-persisting. No authority reader, atomic baseline binding, credentials, or production recovery configuration was supplied by this change.

# Member 4 Authorized Execution Integration — Blocker Record

**Date:** 2026-12-10
**Branch:** `integration/member4-fixes`
**Common baseline:** `d1a998a7fc31299859811c1c2432099f918830b6`
**Status:** M4 orchestration adapter implemented and fixture-tested. Service
bindings, execution API wiring, and end-to-end authorization remain unbound.
This publication contains no claim of actual authorized execution.

## Repository and branch verification

- The expected checkpoint exists and is an ancestor of
  `origin/integration/assembly-dec10`.
- The fetched common branch SHA is exactly
  `d1a998a7fc31299859811c1c2432099f918830b6`.
- This isolated branch/worktree was created directly from that common branch at
  `C:\Users\USER\OneDrive\Desktop\Agent_build-member4-fixes`.
- The original `member-4` checkout, including its unpublished changes, was not
  changed.

## Baseline implementation findings

### M1 — Host identity, revision and persistence bindings (unbound)

At the common baseline:

- `backend/app/core/security.py` and a `HostPrincipal` /
  `get_current_principal` implementation are absent.
- `WorkflowModel` in `backend/app/models/workflow.py` has no owner field or
  revision relationship. Its `nodes`, `edges`, and `configuration` are mutable
  columns.
- `WorkflowService.get_workflow(workflow_id)` in
  `backend/app/services/workflow_service.py` returns the mutable active row;
  it does not authorize an owner or retrieve an immutable revision.
- The workflow endpoints in `backend/app/api/v1/endpoints/workflows.py` expose
  create, read, update, delete, and execution-recording routes without an
  authenticated principal dependency.
- No revision model or immutable revision lookup/persistence implementation is
  present in `backend/app`.

The M4 adapter depends on these M1-owned host interfaces. The protocol
definitions in `member4_execution_adapter.py` describe a boundary only; they
are not implementations of M1 authentication, authorization, revision storage,
or persistence.

#### Verified principal and ownership authorization

- **Owner:** Member 1.
- **Unbound host entry point:** `get_current_principal(request: Request) ->
  HostPrincipal`, where `HostPrincipal` provides `principal_id: str` and
  `is_authenticated: bool`. The returned principal must be derived from a
  validated host-issued credential; request-supplied identity headers are not
  authoritative.
- **Unbound owner lookup:** `get_authorized_revision(principal:
  HostPrincipal, workflow_id: str, revision_id: str) ->
  ImmutableWorkflowRevision | None`. The M4 protocol signature exists, but
  no M1 implementation is wired. It must establish ownership before returning
  the exact revision.
- **Required errors:** invalid credentials and unrelated ownership raise a
  host authorization error (for example `PermissionError`/HTTP 401 or 403);
  missing or inaccessible revisions return `None` or a non-enumerating
  not-found response. No mutable-workflow fallback.
- **Guarantees:** stable authenticated subject identity, owner isolation, and
  exact workflow/revision match on every call.
- **State:** protocol-shaped; fixture-tested only; host binding unbound.
- **Acceptance:** API tests prove anonymous/invalid principal denial, owner
  success, cross-user denial for execution and receipt reads, and no runner
  dispatch on denied lookup.

#### Immutable revision storage and lookup

- **Owner:** Member 1, consuming Member 3's canonical graph contract.
- **Exact M4 adapter signature:**
  `AuthorizedRevisionReader.get_authorized_revision(principal:
  HostPrincipal, workflow_id: str, revision_id: str) ->
  ImmutableWorkflowRevision | None`.
- **Required return fields:** `ImmutableWorkflowRevision.id: str`,
  `workflow_id: str`, and `snapshot: Mapping[str, Any]`. The ID and workflow
  ID must equal the requested identifiers; snapshot must be the persisted
  immutable canonical graph and must not be reconstructed from current mutable
  workflow fields.
- **Guarantees:** revision persistence immutable after creation; authorized
  lookup; durable readback after restart; malformed/cross-workflow snapshot
  fails closed.
- **State:** protocol implemented in M4; behavior fixture-tested; M1 binding
  unbound.
- **Acceptance:** create revision A, update active workflow to B, execute A
  and prove runner/receipt use A; unknown, inaccessible, malformed or
  cross-workflow revision fails before claim and dispatch; repeat after
  process restart.

#### Durable receipt storage and atomic idempotency

- **Owner:** Member 1 owns shared persistence/transaction guarantees; Member
  4 owns its adapter consumption.
- **Exact claim signature:**
  `ExecutionReceiptStore.claim(*, owner_id: str, workflow_id: str,
  workflow_revision_id: str, idempotency_key: str, input_digest: str) ->
  ExecutionClaim`.
- **Required `ExecutionClaim` fields:** `state: ClaimState`,
  `execution_id: str`, `owner_id: str`, `workflow_id: str`,
  `workflow_revision_id: str`, `idempotency_key: str`, `input_digest: str`.
  `ClaimState` must distinguish `CLAIMED`, `IN_PROGRESS`, `COMPLETED`, and
  `CONFLICT`.
- **Required write signature:**
  `persist_terminal(claim: ExecutionClaim, report: RunnerReport) -> None`.
- **Required authorized read signature:**
  `get_authorized_receipt(principal: HostPrincipal, execution_id: str) ->
  PersistedExecutionReceipt | None`.
- **Required receipt fields:** `execution_id`, `owner_id`, `workflow_id`,
  `workflow_revision_id`, `idempotency_key`, `input_digest`, terminal
  `status`, `output_result`, `error_message`, `error_code`, `failed_node_id`,
  `node_logs`, and `metrics`. IDs/text are `str` (nullable only where the
  protocol says optional); evidence is typed JSON/model data, logs are a
  sequence of objects, and metrics are an object.
- **Guarantees:** one cross-worker atomic unique claim bound to authenticated
  owner + workflow + immutable revision + canonical SHA-256 input digest;
  transactionally persist claim and terminal evidence in the shared durable
  store; identical retries return same execution ID and cannot redispatch;
  any changed binding conflicts; receipt reads authorize owner; writes and
  reads survive process restart.
- **Errors:** claim infrastructure failure propagates and never dispatches;
  conflict raises `IdempotencyConflict`; malformed claims/receipts raise
  `ReceiptIntegrityError`; missing authorized receipt raises
  `ReceiptUnavailable`; persistence/readback errors never produce success.
- **State:** M4 protocols and control flow implemented; atomic behavior tested
  only with an in-process fixture lock; real database/transaction contract
  unbound.
- **Acceptance:** two workers concurrently submit the same request and prove
  one runner dispatch; test conflicts for owner/revision/digest; restart the
  application and replay to the same receipt without dispatch; prove foreign
  principal cannot read it.

### M4 — Adapter implemented; runner and durable execution service are not integrated here

The common baseline contains no `backend/app/engine/runner.py`,
`backend/app/services/execution_service.py`, execution API, or execution
receipt model. The current mutable workflow CRUD service only records a
generic execution payload and is not an immutable-revision-bound execution
service.

The separate, dirty `member-4` checkout contains an execution engine and
`Member4WorkflowExecutor`, but it is not part of this common baseline and has
not been copied or merged into the isolated branch. Its current adapter loads
the mutable workflow row, has a `workflow_override` testing path, and does
not bind owner + immutable revision + input digest to a durable idempotency
claim. Its per-run start claim does not implement that key binding. It cannot
serve as proof of this requested authorized integration.

An M4-owned orchestration boundary now exists in
`backend/app/services/member4_execution_adapter.py`. It validates the host
principal contract, delegates owner authorization and exact immutable revision
lookup, validates/canonicalizes inputs, binds the request to owner + workflow +
revision + input digest through an atomic-claim interface, dispatches the
runner only after those checks, validates terminal run identity/evidence, and
requires authorized receipt readback to preserve output, logs, metrics, and
failure fields. It validates stored node/edge objects against the existing
canonical M3 node/edge schemas and checks unique node/edge identities and edge
endpoints. Its 35 tests use fixture implementations of every host interface.
They verify adapter behavior only; they do not prove host auth, database
atomicity, process-restart durability, or a real runner.

The adapter is not registered in `backend/app/api/v1/router.py`, which has no
execution route. The frontend's existing live path still submits a mutable
graph to `/api/v1/executions/run` without a revision-bound host contract; do
not treat that path or its mocked tests as authorized execution evidence. Do
not wire or enable it until M1 provides the verified principal, authorized
revision lookup, and durable persistence interfaces and M4 registers the
adapter behind them.

#### Runner boundary

- **Owner:** Member 4.
- **Exact signature:** `ExecutionRunner.execute(workflow: dict[str, Any],
  inputs: dict[str, Any], execution_id: str, workflow_revision_id: str) ->
  RunnerReport` (async).
- **Required `RunnerReport` fields:** `execution_id: str`, `workflow_id: str`,
  `workflow_revision_id: str | None`, terminal `status`, `result: Any`,
  `error_message: str | None`, `error_code: str | None`,
  `failed_node_id: str | None`, `node_logs`, `metrics`.
- **Guarantees:** receive a deep-copied authorized stored snapshot, validated
  input object, and server-issued execution/revision IDs; return matching
  workflow/revision/run identity, terminal status, list-shaped node-log
  evidence, and mapping-shaped metrics. Runner errors, mismatches,
  non-terminal results, or malformed evidence are not persisted or reported as
  success.
- **State:** protocol implemented and fake runner tested; no production M4
  runner is wired in this integration worktree.
- **Acceptance:** run a stored immutable revision through the actual existing
  runner; assert identity, output, failure fields, logs and measured metrics
  match the persisted authorized receipt.

**Required before dispatch:** integrate the existing M4 runner/service into
this branch only after the M1 interfaces above are available. The dispatched
graph must be the exact authorized revision snapshot. Persist the server-issued
terminal run ID, actual output, node logs, metrics, workflow ID, and revision
ID in the existing agreed execution store; read it back through an authorized
service after restart. No second receipt database or mutable-graph fallback is
acceptable.

### M2 — Authoritative baseline association/readback (unbound)

`backend/app/services/baseline_payload.py` builds and hashes an original
requirements baseline. `backend/app/schemas/requirement_analysis.py` defines
baseline binding and lookup response schemas. The common baseline has no
authorized baseline storage/readback route or repository implementation.
These schemas and locally constructed payloads do not establish that the exact
original baseline is persisted and authorized for a workflow revision.

The M4 execution claim and receipt currently store workflow and revision IDs,
but do **not** store or validate the requirements-baseline ID/digest. Dispatch
must not be represented as satisfying the full requirements-to-baseline
milestone until M2 and M1 bind the authoritative baseline to the same
immutable revision.

- **Owner:** Member 2 owns authoritative baseline material; Member 1 owns
  principal/owner authorization for its lookup. No coordination confirmation
  is recorded in this worktree.
- **Proposed, unbound contract (name for review, not an accepted M2 API):**
  `get_authorized_baseline(principal: HostPrincipal, workflow_id: str,
  workflow_revision_id: str) -> AuthorizedRequirementsBaseline | None`.
- **Required return fields:** `baseline_id: str`, `baseline_digest: str`,
  `workflow_id: str`, `workflow_revision_id: str`, `criteria:
  tuple[RequirementCriterion, ...]`, and `assertions:
  tuple[RequirementAssertion, ...]`. The criterion/assertion type names are
  contract placeholders to be mapped to Member 2's actual immutable schema,
  not new M2 models. Baseline ID/digest must match the reference persisted in
  that exact workflow revision.
- **Guarantees:** owner-authorized immutable readback; digest revalidation;
  no client-authored or newly synthesized baseline; shared durable storage and
  restart readback.
- **Errors:** deny unauthorized access; missing, mismatched, malformed, or
  digest-invalid baseline blocks the complete milestone and any baseline-based
  reliability assertion. No mock/fixture fallback.
- **State:** unbound and not used by the M4 adapter; no execution/baseline
  association integration test is claimed.
- **Acceptance:** owner/cross-user tests, exact revision/baseline reference and
  digest verification, restart readback, and an integration test proving the
  execution receipt and M5 evaluation reference that same baseline.

### M5 — Actual execution evidence and reliability persistence (unbound)

The common baseline defines M6 verification contracts and a
`WorkflowVerifier` protocol, but no concrete M5 reliability evaluator,
execution adapter, or persisted assertion-receipt store is present. Therefore,
no actual persisted M4 receipt has been evaluated by M5 on this branch.

- **Owner:** Member 5 owns evaluation and assertion-evidence persistence;
  Member 4 supplies the real terminal receipt. No coordination confirmation
  is recorded in this worktree.
- **Proposed, unbound evaluator contract (name for review, not an accepted M5
  API):** `evaluate_execution(principal: HostPrincipal, receipt:
  PersistedExecutionReceipt, baseline: AuthorizedRequirementsBaseline) ->
  ReliabilityEvaluation`. The result contract must expose
  `workflow_id: str`, `workflow_revision_id: str`, `execution_id: str`,
  `baseline_id: str`, `baseline_digest: str`,
  `status: Literal["PASSED", "FAILED", "NOT_RUN"]`,
  `assertion_results: Mapping[str, bool]`, and persisted evidence tied to
  each assertion. `ReliabilityEvaluation` is a proposed shape, not an M5
  schema; Member 5 must map it to the actual typed models.
- **Unbound persistence/readback contract:** `persist_assertion_evidence(
  principal: HostPrincipal, evaluation: ReliabilityEvaluation) -> None` and
  `get_authorized_assertion_evidence(principal: HostPrincipal,
  execution_id: str) -> ReliabilityEvaluation | None`. The host must authorize
  the owner and preserve evidence durably across restart.
- **Guarantees:** evaluate the persisted actual output, not fixture output;
  require exact workflow/revision/run/baseline association; persisted
  assertion definitions come from the authoritative baseline; no fabricated
  scores/results.
- **Errors:** missing output, baseline, assertion, evaluator, or persistence
  yields an explicit unavailable/NOT_RUN result and cannot pass. M5 must not
  fall back to simulated/fixture receipts.
- **State:** no M5 evaluator/store binding in this branch; fully unbound.
- **Acceptance after M1/M2 integration:**
  - reject any workflow, revision, or run ID mismatch;
  - evaluate the actual persisted output against the stored assertion;
  - demonstrate both positive and negative assertions;
  - missing execution or assertion evidence must remain NOT_RUN/blocked, never
    pass;
  - persist assertion evidence and read it back after restart with
    authorization.

No fixtures or fabricated execution receipts count as integrated evidence.

### M6 — Strict consumer exists, but no registered M4 receipt source is wired

Compared the M4 receipt fields with the M6 contract at
`819a144d9992a9858323c0fa0c95a24f1b1c431f`. The adapter carries workflow,
revision, execution, failed-node, and error-code fields, but it does not yet
create an M6 `FailureInformation`/`DiagnosisContext` projection or register a
trusted `RegisteredFailure`. The M6 parser's strict shape is therefore not
proof that an adapter-produced receipt can enter the trusted consumer path.

`backend/app/services/repair/consumer_adapter.py` contains
`parse_member4_failure`, which validates the strict M6 field shape, checks
scope, discards untrusted diagnostic claims, and substitutes a fixed sanitized
summary. It strips configuration/evidence claims from diagnostic context;
unknown error codes are normalized, and the trusted receipt comparison remains
separate. Its context check requires the failed-node ID to identify exactly one
diagnostic node, but the M4 adapter does not yet build that node projection
from an authorized snapshot. `check_registered_failure` requires an externally
supplied registered receipt whose subject, exact scope, status, failed-node ID,
and error code match. `check_registered_verification` likewise requires
registered candidate/assertion receipts.

No authorized M4 execution registry or M5 assertion-receipt reader is wired to
those checks in this baseline. Thus parser shape compatibility is code-level
only; there is no actual receipt proving exact workflow/revision/run/failed-node
identity or trusted provenance. Candidate verification also requires
`side_effect_safe is True`; no tested side-effect-safety capability is
integrated. Candidate execution and production recovery must remain disabled.

## Authoritative execution-ledger follow-up

The latest fetched `origin/integration/assembly-dec10` is
`0aa374951a8c3cba7ad4fd86575d3bf925fe89eb`. It contains the M3 frontend
integration after the approved checkpoint, but no shared M1 execution service,
verified principal provider, revision model, or execution-ledger claim
interface. The M4 adapter branch remains at `ebf6bd491caef92a13574e740dc324894ad0fa47`;
the original dirty `member-4` checkout was not modified.

The separate `origin/feat/m2-backend-workflow-crud` branch was inspected as a
candidate upstream implementation. It is not merged into the common branch and
does not provide an acceptable execution ledger:

- `app.core.security.get_current_principal(...) -> HostPrincipal` accepts
  `X-Principal-ID`/`X-User-ID`, maps arbitrary non-empty bearer tokens to
  principal IDs, and falls back to `default-owner`. It sets
  `is_authenticated=True` without verifying a host-issued identity. This is
  implemented in that feature branch but is not a verified authentication
  binding and must not be used by the M4 adapter.
- `authorize_workflow_owner(workflow, principal) -> None` is present, but it
  trusts that principal and allows workflows with `owner_id == "default-owner"`
  through. It does not repair the missing verified-principal guarantee.
- `WorkflowService.get_revision(workflow_id: str, revision_id: str) ->
  Optional[WorkflowRevisionModel]` returns a revision model with a stored
  `snapshot`, but takes no principal and performs no authorization. Numeric
  strings match either the revision ID or revision number. It is not an
  authorized exact-revision reader.
- The candidate `WorkflowExecutionModel` has a server row ID, workflow and
  optional revision IDs, status, input/output/error data, duration, node logs,
  and provider/token telemetry. It has no authenticated owner binding,
  idempotency key, canonical input digest, or execution-start reservation.
  `WorkflowService.get_execution` and `update_execution` are not transactional
  request-level idempotency operations. The execution GET endpoint checks
  workflow ownership only after lookup; the list endpoint does not pass an
  owner filter.
- `WorkflowRecoveryModel.idempotency_key` is unique and
  `WorkflowService.reserve_recovery(workflow_id, reserve_in)` checks that
  recovery table. This is recovery-attempt idempotency, not execution
  idempotency bound to owner + workflow + immutable revision + input digest.
  It cannot reserve an execution or authorize an execution receipt.

The existing M4 `ExecutionService.claim_execution_start(execution_id:
str, idempotency_key: Optional[str] = None) -> bool` in the preserved
`member-4` checkout only updates that row from `PENDING` to `RUNNING` and
commits. The `idempotency_key` argument is not read or persisted; the
`WorkflowExecutionModel` there has no idempotency-key or input-digest column.
It prevents two claims for one pre-created execution ID, but it does not
deduplicate separate requests that create different execution IDs. This
M4-owned service is also absent from the latest common branch, so it cannot be
bound here without importing a second persistence path.

### Required shared interface and coordination status

No Member 1 acceptance or agreement is recorded in repository evidence.
Accordingly, the M4 protocol below remains a proposed integration contract,
not an accepted M1 API:

```python
def claim(
    *,
    owner_id: str,
    workflow_id: str,
    workflow_revision_id: str,
    idempotency_key: str,
    input_digest: str,
) -> ExecutionClaim: ...

def persist_terminal(
    claim: ExecutionClaim,
    report: RunnerReport,
) -> PersistedExecutionReceipt: ...

def get_authorized_receipt(
    principal: HostPrincipal,
    execution_id: str,
) -> PersistedExecutionReceipt | None: ...
```

`ExecutionClaim` must return a server-issued execution ID and the exact owner,
workflow, revision, key, and digest binding, plus a state that distinguishes
new claim, in-progress duplicate, completed duplicate, and conflicting
reuse. A database uniqueness constraint and transaction must atomically
reserve the full identity across workers. An identical retry must return the
same execution ID without another runner dispatch; any changed owner, workflow,
revision, or digest for the same key must conflict. Terminal persistence must
atomically store terminal status, actual output, node logs, and metrics against
that claim. Authorized readback must enforce owner authorization and survive
process restart. Reservation, write, and read failures must propagate and
never produce success.

The M1-owned verified-principal provider and authorized immutable-revision
reader are also still required before `claim` can be called. M4 has not wired
the feature-branch implementations because their current security and
authorization behavior does not satisfy those guarantees. Member 1
coordination/contract confirmation remains pending; no agreement is inferred
from branch contents. M4 execution must remain fail-closed, and M5 is not a
prerequisite to creating an M4 terminal receipt.

**Required acceptance integration test:** against the accepted shared
authentication, revision, and database services, submit the same authorized
owner/workflow/revision/key/digest concurrently from independent sessions and
prove exactly one runner dispatch and one stable execution ID; prove a changed
digest conflicts without dispatch; persist actual output/logs/metrics; restart
the application and read the same receipt as its owner; prove an unrelated
authenticated user is denied. Repeat execution without registering or
configuring any M5 evaluator to prove M4 receipt creation is independent.

### Follow-up verification

- M4 adapter tests in this worktree:
  `python -m pytest -q tests/test_member4_authorized_execution_adapter.py`:
  **exit 0, 35 passed**. These remain fixture-based.
- Existing M4 engine/lifecycle tests in the preserved `member-4` checkout:
  `python -m pytest -q tests/test_execution_engine.py
  tests/test_execution_engine_advanced.py tests/test_lifecycle_restart_m4.py`:
  **exit 0, 59 passed, 1 Starlette deprecation warning**, using a disposable
  SQLite database outside the checkout. This verifies existing M4 behavior,
  not binding to the common-branch services.
- A disposable-SQLite service repro created two distinct pending execution
  IDs and called `claim_execution_start(..., idempotency_key="same-key")` for
  each. Both returned `True`. This confirms that the current per-execution
  status compare-and-set does not enforce request-key idempotency; it does not
  establish shared-ledger atomicity.
- Focused frontend execution tests:
  `node --test tests/executionHistoryIsolation.test.mjs
  tests/executionMonitorTruthfulness.test.mjs`: **exit 0, 23 passed**. The test
  process logged that WebSocket port 24678 was already in use; no test failed.
- No shared-service integration, cross-user denial, request-level concurrent
  idempotency, accepted M1 contract, or end-to-end execution test was possible:
  the required backend services are not on the common branch. No M5 evaluator
  was used or required by these M4 checks.

## Verification evidence and publication scope

- Repository/checkpoint/worktree checks: passed; branch starts at the exact
  common baseline SHA above.
- Python environment: the configured project venv at
  `C:\Users\USER\OneDrive\Desktop\Agent_build\backend\.venv\Scripts\python.exe`,
  Python 3.10.0, pytest 8.4.2. `langgraph` is not installed; no dependencies
  were changed.
- Focused adapter test:
  `C:\Users\USER\OneDrive\Desktop\Agent_build\backend\.venv\Scripts\python.exe
  -m pytest -q tests/test_member4_authorized_execution_adapter.py` from the
  isolated backend: **exit 0, 35 passed**. Fixture-only orchestration evidence.
- Existing original-checkout M4 execution regressions:
  `C:\Users\USER\OneDrive\Desktop\Agent_build\backend\.venv\Scripts\python.exe
  -m pytest -q tests/test_execution_engine.py
  tests/test_execution_engine_advanced.py`: **exit 0, 47 passed, 1 warning**.
  This tests the preserved `member-4` checkout, not a real integration binding.
- Frontend M4 execution regressions:
  `node --test tests/executionHistoryIsolation.test.mjs
  tests/executionMonitorTruthfulness.test.mjs`: **exit 0, 23 passed**. Mocked
  UI/service behavior, not authorized backend integration.
- Full isolated backend `python -m pytest -q`: **exit 2**, **12 collection
  errors**, **1 skipped**; blocked by missing `langgraph` and Python 3.10's
  missing `enum.StrEnum`. The focused adapter suite passes independently.
- Frontend full regression command `node --test tests/*.test.mjs`: **exit 1,
  23 passed, 2 failed**. `repairApi.test.mjs` and `repairHistory.test.mjs`
  directly import `.ts` files, which Node 22.14 reports as
  `ERR_UNKNOWN_FILE_EXTENSION`.
- Frontend `npm run build`: **exit 0**. Existing warnings report a bundle over
  500 kB and a module-level directive in a dependency.
- `git diff --check`: passed before staging. Fixture coverage includes missing
  host bindings/principal, authorization denial, missing/malformed revision,
  invalid input, claim failure/conflict, duplicate/concurrent calls, runner
  identity/non-terminal/malformed-evidence rejection, persistence/readback
  failure, and cross-user receipt denial.
- **Passed:** focused adapter 35/35; original-checkout M4 engine 47/47; frontend
  M4 monitor/history 23/23; frontend production build.
- **Failed:** full frontend suite 23 passed / 2 failed due to direct `.ts`
  imports under Node 22.14; those tests were not deleted or weakened.
- **Blocked:** complete isolated backend suite due to missing `langgraph` and
  Python 3.10 `enum.StrEnum`; these are existing environment/repository
  compatibility issues, not adapter test failures.
- **Not verified / not applicable to this protocol-only batch:** actual host
  authentication, owner isolation, database atomicity, restart durability,
  actual runner output, M2 baseline association, M5 evaluation, and end-to-end
  M6 registered provenance. Fixture test success is not evidence for those
  claims. No production execution was dispatched.
- M1/M2/M5 contracts above remain pending implementation and member
  confirmation. A publication of this isolated batch does not unblock those
  integration gates.

## Ownership and next acceptance gates

| Gate | Responsible owner | Required evidence |
|---|---|---|
| Verified principal and workflow-owner authorization | M1 | Host auth dependency and cross-user API tests |
| Immutable revision snapshot lookup/persistence | M1 | Exact revision readback, mismatch denial, restart test |
| Durable idempotency claim | M1 persistence + M4 execution integration | Owner/revision/digest binding, concurrency and restart tests |
| Runner and terminal receipt integration | M4, using agreed M1 interfaces | Actual output/logs/metrics receipt and authorized restart readback |
| Authorized original baseline readback | M2 + M1 | Exact revision-bound baseline and digest tests |
| Reliability assertions and persisted evidence | M5 | Positive, negative, missing-evidence, and receipt readback tests |
| Strict failure provenance and safe candidate policy | M4 + M6 | Registered receipt parser tests and tested side-effect safety |

The December 14 milestone cannot be marked complete from this baseline. Its
acceptance criteria remain blocked pending the dependencies and evidence above.

## Addendum 2026-12-12 — M1 compatibility commit and M4 binding (uncommitted)

Member 1 published `3c035d8` ("Complete Member 1 execution integration
compatibility") on `integration/member1-fixes`. Verified M1 interfaces now
include: `VerifiedPrincipal`/`HostPrincipal` + `get_current_principal`
(JWKS-verified, headers ignored); `WorkflowService.get_authorized_revision(
workflow_id, revision_id, principal)`; `WorkflowService.claim_execution(
workflow_id, ExecutionClaimRequest) -> ExecutionClaimResponse` with
outcomes `NEWLY_CLAIMED / IN_PROGRESS / COMPLETED / CONFLICT` (atomic on
the `(workflow_id, idempotency_key)` unique constraint, digest + revision
conflict detection, migration `005` adding `input_digest`, `metrics`,
`error_code`, `failed_node_id`); `get_authorized_execution_receipt(
execution_id, principal)`; snapshot normalization to top-level `id`/`name`;
and `POST /workflows/{id}/executions/claim` (201/200/409).

M4 binding implemented in the isolated worktree (uncommitted, pending
review): `backend/app/services/member4_execution_bindings.py`
(`M1AuthorizedRevisionReader`, `M1ExecutionReceiptStore`, `M4EngineRunner`),
`backend/app/api/v1/endpoints/member4_authorized_execution.py`, the ported
M4 engine (`backend/app/engine/**`, `backend/app/schemas/execution.py` from
committed `member-4` HEAD `ef11b5c`; `engine/adapters.py` excluded — it
depends on the old M4 `ExecutionService`), and
`backend/tests/test_member4_m1_integration.py`. No second ledger: claim,
revision, receipt, and auth remain M1-owned.

Acceptance results (file-backed SQLite, real engine, CPython 3.12.16, no
compatibility shims): 9 passed, 1 xfailed (strict, see blocker 1).
Authorized Input→Output execution, exact-revision dispatch (rev1 after rev2
update), concurrent duplicate = one dispatch, completed retry replay,
input/revision digest conflicts, failure evidence (`INPUT_VALIDATION_ERROR`
on missing required input), restart readback, cross-user denial, and
M5-independence (`reliability_report` stays null) all pass. M4 adapter
fixture suite: 35 passed. M1 suites on 3.12: executions/revisions/security/
database/health 51 passed and migrations 12 passed (the
`resolve_database_url` %3A failure seen under a Python 3.10 harness does
not reproduce on 3.12 and is not an M1 defect). The M4 engine also needs
`pypdf` (document reader), declared in `backend/requirements.txt` by the
wiring commit.

**Open M1-owned blockers for Alan (not changed by M4):**

1. **Terminal-evidence tampering (security).** `PATCH
   /api/v1/executions/{id}` → `WorkflowService.update_execution` lets any
   ordinary owner (all hold `PERM_EXECUTION_WRITE`) rewrite output/metrics/
   status of terminal receipts; proven by the strict-xfail test (PATCH
   returns 200 and persists forged output). No fix has been applied to
   M1-owned files pending coordination. Proposed fix: thread the principal
   into `update_execution`/endpoint; reject evidence-field and
   terminal-state writes unless the caller is a server-side service
   principal (`create_service_principal`, in-process only — the M4 binding
   is that trusted writer and needs no HTTP route); add a terminal-state
   immutability guard in the service.
2. **Snapshot name leak.** `get_authorized_revision` normalizes with the
   *current* workflow name, so rev1 readback after a rename reports the
   rev2 name. The M4 binding normalizes from the stored snapshot instead;
   Alan should prefer stored `metadata.name`.
3. **Digest canonicalization differs** for non-ASCII inputs (M1
   `ensure_ascii=True` + `default=str` vs adapter `ensure_ascii=False`,
   strict JSON). The binding maps between them; aligning M1's
   `compute_input_digest` would remove the mapping.
4. `execution_duration` unit is undocumented in M1; the binding stores
   measured seconds (`total_duration_ms / 1000`). Alan to confirm.

The M4-owned batch (binding, endpoint, engine port, tests) is published on
`integration/member4-fixes` on top of a merge of M1 `3c035d8`; blocker 1
remains open for Alan and criterion 6 is **not** claimed complete. No part
of this batch is merged into `integration/assembly-dec10`.

### Corrections addendum 2026-12-12 (focused batches, CPython 3.12.16)

- **Input digest (PASS):** one canonical algorithm (adapter converged to
  M1/M6 style: sorted keys, compact separators, `ensure_ascii` default,
  `allow_nan=False`). The binding verifies the *stored* claim digest
  against the canonical digest of the actual inputs before dispatch and
  on receipt readback; tampered stored digest/payload fails closed.
  Non-ASCII + nested inputs covered.
- **Graph digest (PARTIAL/BLOCKED):** reader verifies the stored snapshot
  against an independently registered digest when present (future M1
  `graph_digest` column or registration metadata), rejecting
  malformed/mismatched evidence pre-dispatch; strict mode rejects missing
  evidence. M1 exposes no registry column yet — production enforcement is
  blocked on Alan, with the exact interface in the PR report.
- **Terminal-evidence guard (BLOCKED):** Alan's fix has not landed
  (`3c035d8` still tip). Strict-xfail PATCH test retained and verified
  genuinely failing under `--runxfail` (owner PATCH → 200, forged output
  persisted).
- **Adapter preservation (PASS):** assembly adapter adopted verbatim
  (M6 `AuthorizedReceiptReader`/`read_terminal_receipt` read-only entry
  point) plus the digest convergence; committed `engine/adapters.py`
  restored verbatim (unwired legacy adapter, not imported by the app).
- **Candidate execution (PARTIAL):** isolated candidate execution with
  registered-subject, graph-digest, and side-effect node-policy gates
  (Input/Output/Condition only), distinct run identity, in-process
  idempotency. Durable candidate persistence is blocked on M1 candidate
  revision registration (execution `revision_id` FK + claim validation).
- **Verification:** full backend suite on the assembly-merged tree:
  539 passed, 2 skipped, 1 xfailed (the strict-xfail blocker above).

### Checkpoint addendum 2026-12-12 (approved common `576f320` based)

Work was rebuilt on approved common `576f320` in an isolated worktree
(`m4-checkpoint-576f320`: engine port `75419f6`, trust/candidate/digest
`b715f47`), verified there (507 passed, 2 skipped — the two skips are
`test_member6_evidence_preparation.py:49,75`, requiring external pinned
M4/M5 source archives via env vars; environment limitation, not missing
in-tree coverage), then merged into `integration/member4-fixes` (merge
`4560aa2`, no conflicts beyond adapter auto-merge). Held M1 `9c8a44b` was
**not** introduced. Resolution outcomes:

- `_input_digest` now uses `ensure_ascii=False` (Phase 3, Alan `9c8a44b`
  authoritative). This branch still carries pre-`9c8a44b` M1, so the
  binding verifies stored digests against this branch's M1 canonical and
  surfaces adapter-canonical digests on receipts (transitional, collapses
  to one algorithm at foundation sync). Golden vectors in
  `tests/test_member4_checkpoint.py`.
- Untrusted receipts: explicit `is_trusted=False`/invalid metadata are
  rejected fail-closed in both `read_terminal_receipt` and the binding
  store; missing metadata remains legacy-accepted until migration 006 is
  accepted (documented tests).
- Candidate execution now lives in
  `app/services/member4_candidate_execution.py` (no M1 imports; bindings
  re-export it) and interoperates with M6 `IsolatedCandidateConsumer`.
  Durable candidate persistence remains blocked on M1 registration.
- Terminal PATCH strict-xfail retained: `9c8a44b` guard is not in this
  base.

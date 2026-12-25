# Member 4 Registered-Case Binding Contract

**Status:** Member 4 boundary implemented. Production registered-case dispatch stays
**fail-closed** until Member 1 lands the authoritative persistence extension and it passes
acceptance. Nothing here replaces or duplicates the Member 1 execution ledger.

**Base:** approved common `332e9c50b59cc2e3216377ff0268f174e50a3423` (tree
`cf8730c5c651034b96a582200508b28debcd4379`), the merged PR #34 tip of
`integration/assembly-dec10`. The accepted PR #29 integration merge
`e6efcbf2998b71eb4491bfccfc311b20017b1355` is an ancestor. This extension is additive and
keeps the accepted PR #29 contribution independently reviewable.

---

## 1. Identity model

A registered-case execution is bound to exactly:

| Field | Owner | Rule |
|---|---|---|
| `execution_id` | M1 | Server-issued run ID; one row in `workflow_executions`. |
| `owner_id` | M1 | Must equal the authenticated principal and the workflow owner. |
| `workflow_id` | M1 | Exact workflow; must match the M5 registry context and the revision. |
| `workflow_revision_id` | M1 | Immutable revision fetched through the authorized reader only. |
| `idempotency_key` | M4 derives | `m4case:` + SHA-256 of `workflow_id`, `revision_id`, `execution_run_id`, `case_id`. |
| `input_digest` | M4 recomputes | Canonical digest of the registry-supplied `input_payload`. |
| `case_id` | M5 registry context | Immutable test-case identity. |
| `definition_revision_id` | M5 registry context | Authoritative immutable definition revision identity. Distinct from the digest. |
| `definition_digest` | M5 registry context | Digest of the immutable test definition. |

`definition_revision_id` and `definition_digest` are separate identities: neither may
substitute for the other. M4 forwards the exact `definition_revision_id` supplied by the
authoritative M5 context (`RegisteredTestCaseContext.definition_revision_id`, published on
`origin/integration/member5-definition-revision` @ `63c9cda`) and never synthesizes,
normalizes or derives it from the case ID or digest.

An ordinary execution has `case_id = definition_revision_id = definition_digest = NULL`.
A registered-case execution has all three set. **All-or-neither is enforced at claim,
receipt and readback.**

The idempotency key deliberately excludes `definition_revision_id`, `definition_digest` and
`input_digest`, so a changed definition revision, digest or input under the same case/run
surfaces as a durable claim conflict instead of silently creating a second execution.

## 2. Provider boundary (Member 1 implementation required)

M4 defines the interface (`app.services.member4_execution_adapter.RegisteredCaseClaimProvider`).
M1 must implement it **on the existing execution receipt store** — the same ledger, not a
second store:

```python
def claim_registered_case(
    self,
    *,
    owner_id: str,
    workflow_id: str,
    workflow_revision_id: str,
    idempotency_key: str,
    input_digest: str,
    case_id: str,
    definition_revision_id: str,
    definition_digest: str,
) -> ExecutionClaim: ...
```

Required transaction semantics:

1. Single atomic insert of the execution row with all three binding columns set.
2. Uniqueness stays `(workflow_id, idempotency_key)`; the binding is written once and never
   updated afterwards (the terminal `update_execution` write must not touch it).
3. Existing key → compare `owner_id`, `workflow_id`, `workflow_revision_id`, `input_digest`,
   `case_id`, `definition_revision_id`, `definition_digest`:
   - all equal and row terminal → `COMPLETED`
   - all equal and row in progress → `IN_PROGRESS`
   - any difference (including a different definition revision) → `CONFLICT`
     (never overwrite, never redispatch)
4. Binding columns are nullable and all-or-neither: no partial `case_id`,
   `definition_revision_id`, `definition_digest` binding is valid.
5. No historical NULL backfill for existing rows.

M4 never writes the binding and never simulates atomicity in application code. If the store
does not expose `claim_registered_case`, the boundary refuses to claim or dispatch.

### 2.1 Protected claim provenance (registered receipts only)

A trusted ordinary receipt with injected `case_id`/`definition_digest` fields is not proof of
a protected registered-case claim. The same authoritative store must also expose:

```python
def get_registered_case_provenance(
    self, principal: HostPrincipal, execution_id: str
) -> RegisteredClaimProvenance | None: ...
```

M1's concrete `WorkflowService` exposes provenance as
`get_registered_case_provenance(execution_id, principal)` (M1 argument order).
`M1ExecutionReceiptStore` presents the M4-facing order
`get_registered_case_provenance(principal, execution_id)` and translates
explicitly to the M1 positional order. M1's authorized receipt call is
`get_authorized_execution_receipt(execution_id, principal)`; the store presents
`get_authorized_receipt(principal, execution_id)` and calls M1 positionally.

`RegisteredClaimProvenance` carries immutable claim data: `claim_id`, `execution_id`,
`owner_id`, `workflow_id`, `workflow_revision_id`, `baseline_id`, `baseline_digest`,
`case_id`, `definition_revision_id`, `definition_digest`, `input_digest` and
`idempotency_key`. The provider must return it only for the exact protected claim that
produced the execution row. M4 never fabricates provenance from receipt fields or from an
idempotency-key prefix. If the reader cannot supply provenance, registered receipt readback
and assertion evaluation refuse the receipt. The same capability is required before a
registered claim or dispatch: a store that implements `claim_registered_case` but not
`get_registered_case_provenance` fails closed with no claim, no dispatch and no terminal
persistence. Successful registered execution readback also requires matching protected
provenance. Ordinary receipt reading is unchanged.

## 3. Member 4 validation sequence

`execute_registered_case` (in `member4_execution_bindings.py`):

1. Validate every caller digest strictly before any lookup or claim: exactly 64 lowercase
   hexadecimal characters, no trimming and no normalization. Matching malformed caller and
   provider values are still rejected. This covers baseline, definition and input digests.
2. Resolve the case through the M5 `RegisteredTestCaseLookup` and validate scope, baseline,
   case, definition revision and definition digest identity
   (`resolve_registered_case_for_execution`). The M5 context must contain a valid
   authoritative `definition_revision_id`; missing, empty or malformed values fail closed
   before any claim or dispatch.
3. Require a store implementing `claim_registered_case` and an authorized immutable
   revision reader, else raise `ReceiptIntegrityError` (durable binding unavailable).
4. Authorize and pin the exact original immutable revision: require an independently
   registered M1 `graph_digest` (never a digest derived from the snapshot or its metadata),
   recompute the canonical graph digest and require equality, and require the stored baseline
   column to match the snapshot baseline metadata. A candidate revision is rejected here.
5. Build `RegisteredCaseBinding(case_id, definition_revision_id, definition_digest)` with
   the exact context revision ID; all fields required and valid. Missing/partial/invalid
   → `CaseBindingError`.
6. Recompute `_input_digest(input_payload)` independently and compare with the registry
   digest before any claim.
7. Claim through the provider with the derived idempotency key. The adapter is pinned to the
   exact validated revision, so it cannot dispatch a re-read row.
8. Validate the returned claim: exact identity + exact binding; an ordinary claim carrying
   binding fields is rejected; `CONFLICT` → `IdempotencyConflict`; `COMPLETED` → readback
   only (no redispatch); `IN_PROGRESS` → `RUNNING`, no dispatch.
9. Dispatch the M4 engine, validate the report identity, persist terminal evidence through
   the existing trusted writer.
10. Read back the authorized receipt, require the exact binding and protected claim
    provenance, and require the exact runner evidence.

Durable candidate execution (`execute_registered_candidate_durable`) applies the same
independent graph-digest check to the candidate and its source revision. Before any claim or
dispatch it requires: authorized owner, exact candidate revision, candidate eligibility
(not active/verified), exact non-candidate source revision in the same workflow, equal
canonical baseline reference, and expected `graph_digest` matching the recomputed snapshot
digest for both revisions. If exact candidate-to-source association cannot be established,
dispatch is refused.

## 4. Receipt validation and readback

`read_terminal_receipt` (used by M5 assertion evaluation and M6 evidence preparation) now
enforces that a case binding is complete and well-formed. A receipt must carry all three of
`case_id`, `definition_revision_id` and `definition_digest` or none of them; a partial or
malformed binding is never terminal evidence. An ordinary execution receipt that carries any
binding field is rejected by the M4 adapter.

During assertion evaluation the binding policy is explicit:

- Ordinary `evaluate(...)` ignores case binding for backward compatibility with ordinary
  execution receipts.
- Registered evaluation (`evaluate_registered(...)`) requires the exact binding and reads
  through `read_registered_case_receipt(...)`, so a general authorized reader alone cannot
  satisfy the path.
- Registered recovery in M6 uses `match_if_present`: a historical unbound receipt is still
  accepted, but a receipt bound to another case or definition is rejected.

`read_registered_case_receipt(...)` requires the exact receipt binding (including
`definition_revision_id`), protected claim provenance from the authoritative store, and a
matching requested revision. A trusted flag, matching `case_id`/digest fields, or an
idempotency-key prefix are not proof. A store that cannot return provenance fails closed.
`VerifiedReceiptEvidence` exposes the verified `definition_revision_id` through a read-only
property and checks the protected provenance against the receipt binding. The durable receipt
and provenance are re-read after restart, so a restart cannot lose or change the binding.

### 4.1 Original-context preflight and downstream evidence mutation

Registered evaluation requires the complete original authorized execution context: principal,
owner, workflow, immutable revision, execution ID, case, definition revision, definition
digest and input digest. Receipt workflow/revision must match the requested scope, and
readback requires the exact execution ID. Any mismatch is rejected before assertion
evaluation or persistence.

M4 returns an isolated deep snapshot from authorized receipt readback. During assertion
evaluation the execution evidence is built from copied receipt data, inputs are snapshotted
before evaluation, and the result is rejected if the receipt, definition, scope or execution
evidence changes while assertions run. Returned evidence holds isolated scope and test
reference copies. Downstream consumers therefore cannot mutate authoritative receipt evidence
through M4 readback or assertion evidence, and mutation is rejected before persistence.

### 4.2 PR #28 coordination status (Amekh)

The reported PR #28 checkpoint was `b4e541dd47f8d69fe94f00b76ce6ff6a144da7b1`; the actual
PR #28 head inspected for isolated compatibility is `28b8b82bad7b1fce65de44729e81caa484214dbd`
(`fd3c0e0`, `28b8b82`, draft, not merged into PR #29). M4's isolated compatibility run at
that head passed all 363 selected M5/M6/M4 tests (20 targeted complete-original-context
preflight and downstream evidence mutation cases passed independently). The exact boundary fields and the
provider's obligation to return fresh authorized snapshots remain to be confirmed with
Amekh; until then M4 retains fail-closed isolation and does not import or incorporate PR #28
changes.

## 5. Member 5 / Member 6 consumption

- **M5 assertions:** the actual entry point is
  `TerminalReceiptAssertions.evaluate_registered(...)`, called by
  `ReliabilityOrchestrator.evaluate_case(...)`. It now reads through
  `Member4AuthorizedExecutionAdapter.read_registered_case_receipt(...)`, so the exact
  binding is enforced by Member 4 regardless of which authorized reader the host passed.
  `RegisteredCaseReceiptReader(store, case_id=..., definition_revision_id=...,
  definition_digest=...)` remains available as an explicit per-case reader for hosts that
  prefer to pre-bind the reader; it is no longer the only way to enforce the binding. An
  ordinary/unbound, partial or differently bound receipt yields no evidence. M5 evaluation
  compares the definition revision identity as well as the case and digest.
- **M6:** every M6 path reads through `read_terminal_receipt`, so partial case receipts
  cannot become M6 evidence; registered recovery additionally rejects a present-but-mismatched
  binding while keeping historical unbound receipts compatible. M6's own candidate/case-run
  cross-checks are unchanged and must not be weakened.
- No production `VerificationEvidenceSource` yet: the host-side baseline source is still
  Amekh's dependency. Fixture providers are contract doubles, not evidence.

### 5.1 Independently reported bypass — reproduction and status

The reported defect (ordinary trusted receipt, another case's receipt, and another definition's
receipt all accepted at the registered-case assertion entry point) **reproduces on
`origin/integration/member5-fixes` @ `1d336be`** ("feat(member5): add provider-backed reliability
orchestration"). There, `ReliabilityOrchestrator.evaluate_case` calls the *ordinary*
`TerminalReceiptAssertions.evaluate(...)`, that branch has no `evaluate_registered`, and its
`read_terminal_receipt` has no case-binding gate. Measured at that commit's real entry point:

| Receipt | Accepted | Evaluations | Persistence calls |
|---|---|---|---|
| exact bound | yes | 1 | 1 |
| ordinary trusted (unbound) | **yes** | 1 | 1 |
| wrong `case_id` | **yes** | 1 | 1 |
| wrong `definition_digest` | **yes** | 1 | 1 |

It does **not** reproduce on this branch at `23368f5`/`23368f5+` (nor on base `f570a9c`): the
entry point reads through `read_registered_case_receipt`, and every invalid receipt is refused
with zero evaluations and zero persistence attempts. `member5-fixes` is not an ancestor of the
target, so that composition must be corrected on M5's side; this branch must not be reverted to
the ordinary `evaluate` call.

## 6. Ordinary execution compatibility

`Member4AuthorizedExecutionAdapter.execute(..., registered_case=None)` is unchanged:
same claim, same trusted terminal writer, same authorized readback, same receipt fields.
The only additions are optional binding parameters and stricter rejection of binding fields
that should not be present.

## 7. Explicit non-goals

- No Member 1 migration, model, or transaction code in this change.
- No second ledger, receipt store, or `case_id` side-table.
- No HTTP route; no promote/restore/rollback wiring.
- No claim of production acceptance from fixture-based tests.

## 8. Dependencies

| Owner | Item |
|---|---|
| Alan (M1) | Published branch `origin/feat/member1-registered-case-persistence-010` @ `35b7a1f` (based on `6d2ae1d`, not the approved common `332e9c5`) adds migration `010_registered_case_persistence` with nullable `case_id`, `definition_digest`, `claim_id`, `baseline_id`, `baseline_digest`, `definition_revision_id` and the both-or-neither check. Its actual callable is `WorkflowService.claim_execution(workflow_id, claim_in, *, case_id=..., definition_digest=..., claim_id=..., baseline_id=..., baseline_digest=..., definition_revision_id=...)`, not `claim_registered_case`; provenance is `WorkflowService.get_registered_case_provenance(execution_id, principal)`, not the M4 `RegisteredCaseProvenanceReader` shape. `M1ExecutionReceiptStore` reads `definition_revision_id` only when the row carries it and never fabricates it; it does not implement the M4 registered provider surface, so production registered dispatch stays fail-closed until a thin adapter is agreed. |
| Amekh (M5/M6) | Base common `332e9c5` `RegisteredTestCaseContext` lacks `definition_revision_id`; published branch `origin/integration/member5-definition-revision` @ `63c9cda` adds the exact `definition_revision_id` context field from the authoritative `BaselineTest` reference and fails closed on missing/malformed/ambiguous case references. M4 consumes that field and rejects the base context until it carries the authoritative revision. Compatibility target for M6 remains PR #28 head `28b8b82bad7b1fce65de44729e81caa484214dbd`; M4 routes the registered entry point through `read_registered_case_receipt` and preserves M6's isolated durable multi-input verification. |

## 9. Test evidence

`backend/tests/test_member4_registered_case_execution.py` — contract tests covering valid
claim, exact definition revision propagation from context to binding, claim, receipt,
provenance and verified evidence, missing/malformed revision rejection before dispatch,
conflicting revision replay rejection, exact same-revision replay, strict canonical digest rejection (uppercase, wrong length, whitespace, non-hex and
matching malformed caller/provider values) with zero claims, zero dispatches and zero
terminal persistence, missing/partial binding, ordinary-with-binding rejection (claim and
receipt), exact replay without redispatch, conflicting case/definition/input/workflow/revision,
independent digest mismatch, authoritative graph-digest and baseline association checks
(stale digest, content-derived digest, substituted graph, missing/inconsistent baseline,
candidate revision), untrusted/wrong/missing receipt, protected claim provenance
(trusted ordinary key with injected case fields rejected with zero evaluations and zero
persistence, general reader without provenance fails closed, provenance field mismatches
rejected), valid protected provenance readback and acknowledgment, restart readback,
cross-user and wrong-scope denial, M5 receipt-bound assertion, the actual M5 registered entry
point (`TerminalReceiptAssertions.evaluate_registered` and
`ReliabilityOrchestrator.evaluate_case`) against all **14 invalid receipt probes**, rejection
of the general-reader bypass, **zero assertion evaluations and zero persistence attempts for
each of the 14 invalid receipt shapes** (instrumented counters, not just `None`), exact single
evaluation and exact persistence acknowledgment for a valid receipt, a structural pin that
`evaluate_case` calls `evaluate_registered` and never ordinary `evaluate`, baseline-association
and execution-scope refusal with zero side effects, complete original-context mismatch
refusal with zero evaluations/persistence, isolated receipt readback, downstream receipt,
evidence and scope mutation rejection before persistence, ordinary evaluation compatibility,
real M5 registry alignment (registry real, evidence source double, with a revision-aware
context wrapper mirroring the published M5 branch and a test that the base context without
the field fails closed), and ordinary execution without registered-case identity. Durable candidate tests
reject stale graph digest, wrong/missing/candidate source revision, baseline mismatch,
verified candidate, tampered snapshot and workflow mismatch before claim/dispatch/persistence.
All provider doubles are fixtures; they do **not** constitute production acceptance.

## 10. M1/M4 signature coordination status (Dec 24, 2026)

Base reviewed: M4 checkpoint `37c5b5c63b66fe2ed6bf60ce63428c57bfca2bd1` over M1
PR #36 head `35b7a1fa4c9585dc4b9aa65ebbf90ef467d57c52`. No newer M1 commit exists
and Alan has not yet replied to the M1 correction or structural evidence
requests. The exact interface confirmation request was posted on PR #36
(`https://github.com/vaishnavtt/Agent_build/pull/36#issuecomment-8021945640`).

Exact signatures verified in current M1 source and exercised by the M4 binding
tests:

| Operation | M1 public signature (verified) | M4 adapter surface |
|---|---|---|
| Registered/ordinary claim | `WorkflowService.claim_execution(workflow_id, claim_in, *, case_id=None, definition_digest=None, claim_id=None, baseline_id=None, baseline_digest=None, definition_revision_id=None) -> ExecutionClaimResponse` | `M1ExecutionReceiptStore.claim_registered_case(*, owner_id, workflow_id, workflow_revision_id, idempotency_key, input_digest, case_id, definition_revision_id, definition_digest) -> ExecutionClaim` |
| Provenance | `WorkflowService.get_registered_case_provenance(execution_id, principal)` | `get_registered_case_provenance(principal, execution_id)` |
| Authorized receipt | `WorkflowService.get_authorized_execution_receipt(execution_id, principal)` | `get_authorized_receipt(principal, execution_id)` |
| Trusted terminal write | `WorkflowService.update_execution(execution_id, execution_in, *, principal=None, trusted_runner=None)` | `persist_terminal(claim, report) -> None` (calls M1 with `trusted_runner=True`) |
| Revision read | `WorkflowService.get_revision(workflow_id, revision_id)` | `M1AuthorizedRevisionReader`/claim store call positionally |

Required registered-case parameters: `owner_id`, `workflow_id`,
`workflow_revision_id`, `idempotency_key`, `input_digest`, `case_id`,
`definition_revision_id`, `definition_digest`. M1 requires `case_id`,
`definition_digest` and `definition_revision_id` when a registered case is
claimed; `claim_id`, `baseline_id` and `baseline_digest` are optional in M1, but
M4 always supplies them derived only from the authorized immutable revision.
The binding calls `claim_execution` with the first two parameters positional
and the keyword-only parameters in the declared order, calls provenance and
receipt retrieval with M1 positional order `(execution_id, principal)`, and
calls `update_execution` with `(execution_id, execution_in)` positional and
`trusted_runner=True`.

Status: **pending explicit confirmation from Alan**. The tests exercise the
signatures present in the verified M1 source. If Alan confirms a different
signature or order, update the binding, tests and this document together
before claiming compatibility.

## 11. Structural failure evidence contract status (provisional persistence)

M4 emits canonical shared declarations from `backend/app/schemas/structural_failure.py`
against authoritative engine validator throw sites. The exact proposed
M1/M4/M6 declarations and signatures were posted to Alan on PR #36 comment
`8022414707` (`https://github.com/vaishnavtt/Agent_build/pull/36#issuecomment-8022414707`):

- Canonical enum `StructuralClassification`: `INVALID_SOURCE_HANDLE`,
  `INVALID_TARGET_HANDLE`, `MISSING_REQUIRED_CONNECTION`.
- Versioned evidence `member4.structural_failure.v3` (`schema` key) with
  classification-specific findings: `InvalidSourceHandleFinding`,
  `InvalidTargetHandleFinding`, `MissingRequiredConnectionFinding`
  (`connection_direction` + single authoritative `required_port`).
- `failed_graph_fingerprint` binds evidence to the exact immutable executed
  snapshot and is checked against the revision snapshot during readback.

The v3 declaration reconciles the supplied M6 handoff (branch
`codex/member6-structural-evidence`, commit `527ab506...`; the commit was not
accessible from this environment, so the handoff text is the requirements
reference and the M4 details below are source-verified):

- Stable original execution error code `original_error_code: "CONFIG_ERROR"`
  and `severity: "error"`; generic `CONFIG_ERROR` never implies structural
  classification.
- Validator/runner provenance: `provenance.validator =
  "app.engine.graph.WorkflowGraph._validate_structure"` and
  `provenance.runner = "app.engine.runner.WorkflowExecutionEngine"`.
- `findings` is a non-empty list. Handle findings keep both endpoint IDs
  (`source_node_id`, `target_node_id`), the exact `edge_id`, `handle_side`
  (`source`/`target`) and `observed_handle` (the observed public handle).
  Missing-connection findings carry `failed_node_id`, `connection_direction`,
  optional `required_port` and explicit `null` for `edge_id`, `source_node_id`,
  `target_node_id`, `handle_side` and `observed_handle`; no edge or handle is
  fabricated.
- `ambiguity` is `none`, `multiple_findings` or `contradictory_findings` and
  must match the findings list. Targeted correction (edge id or
  classification) is withheld whenever `ambiguity != none`; the diagnostic
  evidence is still kept. This is an evidence property only and never
  authorizes repair.
- The M4 evidence builder validates every finding against the exact executed
  graph before emitting evidence; any mismatch fails closed (no evidence).
  `MISSING_REQUIRED_CONNECTION` is never eligible for automatic repair;
  `INVALID_SOURCE_HANDLE`/`INVALID_TARGET_HANDLE` map to M6 repair only with a
  unique approved public handle, a verified working revision and a separate
  `GraphPermit`. `INPUT_VALIDATION_ERROR` and `NO_PATH_TO_OUTPUT` keep their
  existing policies.
- Proposed M1 single-ledger extension: `WorkflowExecutionUpdate.structural_failure`,
  existing `update_execution(execution_id, execution_in, *, principal=None,
  trusted_runner=None)` trusted-only write, existing
  `get_authorized_execution_receipt(execution_id, principal)` protected readback,
  and sanitized `WorkflowExecutionRead.structural_failure` diagnostic fields.
- Missing-connection evidence is emitted only when the validator can establish
  one authoritative required public port for the direction; ambiguous required
  ports keep the existing `CONFIG_ERROR` failure with no invented evidence.
  `INPUT_VALIDATION_ERROR` and other ordinary failures remain distinct and carry
  no structural evidence.

The current checkpoint still carries evidence in generic execution `metrics`
JSON because M1 has not yet confirmed/implemented the dedicated typed field.
That is **provisional persistence**: generic `metrics` has no typed trusted-only
write, no immutable terminal binding/readback, and trusted writes can overwrite
or clear the record. The checked-in markers make the restriction explicit:
`STRUCTURAL_EVIDENCE_PERSISTENCE = "provisional"` and
`STRUCTURAL_EVIDENCE_ALLOWS_AUTOMATIC_REPAIR = False`. Automatic repair remains
unavailable until Alan confirms the exact signatures and M1 implements the
dedicated atomic terminal write, immutable evidence, authorized typed readback,
restart durability, persisted integrity binding and historical compatibility.

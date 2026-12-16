# Member 4 Registered-Case Binding Contract

**Status:** Member 4 boundary implemented. Production registered-case dispatch stays
**fail-closed** until Member 1 lands the authoritative persistence extension and it passes
acceptance. Nothing here replaces or duplicates the Member 1 execution ledger.

**Base:** `integration/assembly-dec10` @ `f570a9c` (merged; supersedes the original
`6d2ae1d` base, which PR #27 advanced with the M5 `evaluate_registered` entry point).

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
| `case_id` | M5 registry | Immutable test-case identity. |
| `definition_digest` | M5 registry | Digest of the immutable test definition. |

An ordinary execution has `case_id = definition_digest = NULL`. A registered-case
execution has both set. **Both-or-neither is enforced at claim, receipt and readback.**

The idempotency key deliberately excludes `definition_digest` and `input_digest`, so a
changed definition or input under the same case/run surfaces as a durable claim conflict
instead of silently creating a second execution.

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
    definition_digest: str,
) -> ExecutionClaim: ...
```

Required transaction semantics:

1. Single atomic insert of the execution row with both binding columns set.
2. Uniqueness stays `(workflow_id, idempotency_key)`; the binding is written once and never
   updated afterwards (the terminal `update_execution` write must not touch it).
3. Existing key → compare `owner_id`, `workflow_id`, `workflow_revision_id`, `input_digest`,
   `case_id`, `definition_digest`:
   - all equal and row terminal → `COMPLETED`
   - all equal and row in progress → `IN_PROGRESS`
   - any difference → `CONFLICT` (never overwrite, never redispatch)
4. Binding columns are nullable, `(case_id IS NULL) = (definition_digest IS NULL)`.
5. No historical NULL backfill for existing rows.

M4 never writes the binding and never simulates atomicity in application code. If the store
does not expose `claim_registered_case`, the boundary refuses to claim or dispatch.

## 3. Member 4 validation sequence

`execute_registered_case` (in `member4_execution_bindings.py`):

1. Resolve the case through the M5 `RegisteredTestCaseLookup` and validate scope, baseline,
   case and definition identity (`resolve_registered_case_for_execution`).
2. Require a store implementing `claim_registered_case` and an authorized immutable
   revision reader, else raise `ReceiptIntegrityError` (durable binding unavailable).
3. Build `RegisteredCaseBinding(case_id, definition_digest)`; both fields required and
   well-formed. Missing/partial/invalid → `CaseBindingError`.
4. Recompute `_input_digest(input_payload)` independently and compare with the registry
   digest before any claim.
5. Claim through the provider with the derived idempotency key.
6. Validate the returned claim: exact identity + exact binding; an ordinary claim carrying
   binding fields is rejected; `CONFLICT` → `IdempotencyConflict`; `COMPLETED` → readback
   only (no redispatch); `IN_PROGRESS` → `RUNNING`, no dispatch.
7. Dispatch the M4 engine, validate the report identity, persist terminal evidence through
   the existing trusted writer.
8. Read back the authorized receipt and require the exact binding plus the exact runner
   evidence.

## 4. Receipt validation and readback

`read_terminal_receipt` (used by M5 assertion evaluation and M6 evidence preparation) now
enforces that a case binding is complete and well-formed. A receipt with only `case_id` or
only `definition_digest`, or with malformed values, is never terminal evidence. An ordinary
execution receipt that carries either binding field is rejected by the M4 adapter.

During assertion evaluation the binding policy is explicit:

- Ordinary `evaluate(...)` ignores case binding for backward compatibility with ordinary
  execution receipts.
- Registered evaluation (`evaluate_registered(...)`) requires the exact binding and reads
  through `read_registered_case_receipt(...)`, so a general authorized reader alone cannot
  satisfy the path.
- Registered recovery in M6 uses `match_if_present`: a historical unbound receipt is still
  accepted, but a receipt bound to another case or definition is rejected.

`read_registered_case_receipt(...)` adds the exact-binding requirement for restart readback:
the durable receipt must still carry the same `case_id`/`definition_digest`, so a restart
cannot lose or change the binding.

## 5. Member 5 / Member 6 consumption

- **M5 assertions:** the actual entry point is
  `TerminalReceiptAssertions.evaluate_registered(...)`, called by
  `ReliabilityOrchestrator.evaluate_case(...)`. It now reads through
  `Member4AuthorizedExecutionAdapter.read_registered_case_receipt(...)`, so the exact
  binding is enforced by Member 4 regardless of which authorized reader the host passed.
  `RegisteredCaseReceiptReader(store, case_id=..., definition_digest=...)` remains available
  as an explicit per-case reader for hosts that prefer to pre-bind the reader; it is no
  longer the only way to enforce the binding. An ordinary/unbound, partial or differently
  bound receipt yields no evidence.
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
| Alan (M1) | Migration 010: nullable `case_id`/`definition_digest` + both-or-neither constraint; `claim_registered_case` with the semantics above; binding shipped in authorized receipt reads. Not yet present on any remote ref (highest migration is 009), so production dispatch stays fail-closed. |
| Amekh (M5/M6) | PR #24 (open) and merged PR #27 provide `evaluate_registered`; this change routes that entry point through `read_registered_case_receipt`. Confirm the composition is the accepted consumption point and whether `RegisteredCaseReceiptReader` should remain the explicit wrapper. |

## 9. Test evidence

`backend/tests/test_member4_registered_case_execution.py` — 78 contract tests covering valid
claim, missing/partial binding, ordinary-with-binding rejection (claim and receipt),
exact replay without redispatch, conflicting case/definition/input/workflow/revision,
independent digest mismatch, untrusted/wrong/missing receipt, restart readback, cross-user
and wrong-scope denial, M5 receipt-bound assertion, the actual M5 registered entry point
(`TerminalReceiptAssertions.evaluate_registered` and `ReliabilityOrchestrator.evaluate_case`)
against ordinary/unbound, historical, partial, mismatched, wrong-input, wrong-scope,
untrusted and nonterminal receipts, rejection of the general-reader bypass, **zero assertion
evaluations and zero persistence attempts for each of the ten invalid receipt shapes**
(instrumented counters, not just `None`), exact single evaluation and exact persistence
acknowledgment for a valid receipt, a structural pin that `evaluate_case` calls
`evaluate_registered` and never ordinary `evaluate`, baseline-association and execution-scope
refusal with zero side effects, ordinary evaluation compatibility, and real M5 registry
alignment (registry real, evidence source double). All provider doubles are fixtures; they do
**not** constitute production acceptance.

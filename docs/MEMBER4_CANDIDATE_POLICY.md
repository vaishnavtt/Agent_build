# Member 4 Candidate Execution Policy

Scope: isolated candidate execution for Member 6 recovery verification.
Production recovery, promotion, and rollback are **not** enabled by this
policy or by any code path it governs.

## Authority model

- Candidate registration, graph-digest persistence, execution claims, and
  receipt persistence are Member 1 services (accepted common foundation).
  Member 4 reuses them; it introduces no duplicate registry or ledger.
- A candidate may be executed only when a durable registration exists:
  `WorkflowService.register_candidate_revision` persists the candidate
  revision with its independently computed `graph_digest`, source revision
  link, and requirements baseline. Registration never changes the active
  production revision and never promotes the candidate.
- Before any claim or dispatch, Member 4 verifies the stored snapshot
  against the persisted registered digest (fail-closed on missing,
  malformed, or mismatched evidence) and verifies `is_candidate` identity
  and owner authorization.

## Allowed and rejected node types

Allowed (`CANDIDATE_SAFE_NODE_TYPES`, `member4_candidate_execution.py`):
`Input`, `Output`, `Condition` — handlers performing only local,
side-effect-free computation.

Rejected before dispatch (policy gate in `enforce_candidate_graph_policy`,
also re-checked in the runner wrapper): `LLM`, `Tool`, `Document Reader`,
`Human Approval`, and any unknown/missing node type. Rejection is a
`PermissionError` raised before execution claim creation in the durable
path, so no partial execution record is created for unsafe graphs.

## Bounded controls (`CandidateExecutionPolicy` defaults)

- `max_generation_attempts = 3`, `max_execution_attempts = 3`
  (`CandidateAttemptBudget`, thread-safe counters; exhaustion raises
  `PermissionError`).
- `timeout_seconds = 30.0` per execution (expiry persists a FAILED receipt
  with `error_code=EXECUTION_TIMEOUT`).
- `max_input_bytes = 65536`, `max_output_bytes = 65536` (oversized output
  persists FAILED `OUTPUT_LIMIT_EXCEEDED`; oversized input is rejected
  pre-claim), `max_graph_bytes = 262144`, `max_nodes = 50`.
- Sizes are UTF-8 lengths of canonical JSON (`ensure_ascii=False`,
  `allow_nan=False`); non-finite numbers are rejected everywhere.

## Proposal validation (LLM boundary)

`validate_candidate_proposal` is deterministic Member 4 code, independent
of any proposer:

- requires a non-empty explanation (≤ 2000 chars);
- graph top-level keys limited to
  `{id, name, schemaVersion, metadata, configuration, nodes, edges, requirements_baseline}`
  — directive keys such as `promote` are rejected;
- full graph policy above (safe nodes, counts, sizes).

A proposer (LLM or otherwise) may analyze failure evidence and return a
structured `CandidateProposal {graph, explanation, proposer_id}`. It has
no authority to execute, register, promote, or write receipts: registration
is performed by the authorized owner through Member 1, and execution only
through the gated Member 4 path. **No live LLM calls occur in the current
candidate execution path**; automated tests use a clearly labeled stub
proposer. In particular, a candidate containing an `LLM` node (e.g. a
missing-prompt repair) is rejected by the allowlist and cannot execute
under this policy — deterministic Input/Condition/Output candidates are
the only executable form today.

## Trusted receipt requirements

- Terminal evidence is persisted only through Member 1's protected
  execution service by the in-process Member 4 binding (`is_trusted` set
  on trusted update); ordinary owners cannot write trusted evidence.
- Retrieval requires owner authorization and `is_trusted is True`;
  explicit False, null, missing, or invalid trust metadata fails closed
  in both the binding store and the adapter reader.
- Durable candidate receipts use the normal M1 execution ledger with
  `revision_id = candidate_revision_id`, distinct `execution_id` per
  claim, and per-input idempotency (same key+input replays, changed
  input/revision conflicts). Restart readback is via the authorized
  receipt reader against the same database.

## Explicit non-goals

No production promotion, rollback, or recovery activation; no automatic
candidate publication; no external tool/shell/code execution from
proposals; no secrets access; no requirements-baseline mutation. Graph
snapshots are immutable after registration, and every execution is bound
to the registered graph digest.

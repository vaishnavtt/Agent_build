# Member 6 production binding handoff

The candidate consumer and per-case verification reader are unmounted. The default repair router still fails closed. Controlled registrations demonstrate compatibility with the published M4 runner. The runner's in-process candidate registry cannot supply durable authorization or receipt provenance.

| Binding | Consumer seam | Provider required before activation |
| --- | --- | --- |
| Authorization | RepairAccess | M1 verified principal and workflow/revision/run authorization |
| Failure evidence | FailureSource and strict M4 evidence parser | M4 authorized terminal failure read tied to M1 protected receipts, including node and stable error code |
| Snapshot preservation | SnapshotSource.save_snapshot | M1 exact immutable revision read/preservation and digest |
| Graph schema policy | GraphAuthority and existing scalar field policies | M3 authoritative supported ports, nodes and fields for the exact registered graph |
| Trusted replacement | ReplacementProvider | Approved field-specific values with provenance from an authorized owner/service |
| Original requirements | RequirementsSource | M2/M1 immutable baseline read, including original acceptance criteria and digest |
| Attempt reservation | DurableAttempts.begin, reserve, finish | M1 atomic durable claim and attempt counter per authorized recovery scope, including idempotent replay and a hard two-attempt cap across restarts |
| Candidate execution | IsolatedCandidateConsumer | M1 authorized candidate registration and immutable digest, M4 scoped dispatch and protected durable terminal receipt |
| Structural validation | Member5StructuralValidation | Existing M5 validator plus M1 authoritative candidate registration and matching digest |
| Regression verification | ReceiptBackedRecoveryVerification | M5 immutable definitions and full baseline coverage, authorized case associations, and M4/M1 durable receipts for each original and candidate input |
| Revision lifecycle | RevisionLifecycle | M1 exact candidate promotion and last-known-working restore with atomic expected-active-revision checks and trusted verification |
| Repair recording | RecoveryRecorder | M1 durable, authorized, evidence-backed attempt and outcome persistence |

The separate history reader needs scoped access to persisted, evidence-backed history. Recovery runtime composition must remain unavailable until the required providers pass integration checks.

Case associations are keyed by immutable test reference and checked against the recovery scope, definition digest, requirements reference and graph identities. Exact input digests are checked again when reading terminal receipts. Grouping cases with identical inputs is supported. The consumer does not schedule missing case executions. Incomplete evidence cannot satisfy verification.

Next acceptance step is an isolated integration of protected M1 storage and M4 execution, proving candidate registration and readback after restart before wiring the runtime. Use an M5 immutable failed-plus-regression plan with two distinct inputs and verify that an incorrect or missing receipt prevents promotion. Verify authorization, concurrent attempt limits and stale-revision rejection against actual storage before enabling recovery.

## Digest compatibility

The common shared execution adapter's input digest uses SHA-256 of sorted, compact UTF-8 JSON with literal Unicode and non-finite numbers rejected. The M6 consumer reuses that helper and compares the result to persisted receipt evidence. Published M1 uses the same serialization for valid JSON objects. At M4 70c4e27, the published _input_digest omits ensure_ascii=False, so Malayalam and emoji inputs disagree with M1 and common M6. Keep the common shared helper when reconciling M4. Do not add a fallback for unknown digest provenance.

Graph digests are a separate provider contract. M1 compute_graph_digest hashes only nodes, edges and configuration using literal Unicode. M4 canonical_graph_digest and M6 fingerprint hash the complete supplied graph and escape non-ASCII characters. A full candidate graph must be registered independently under one agreed graph contract, including the original requirements reference. A projected digest must not be substituted for full candidate identity.

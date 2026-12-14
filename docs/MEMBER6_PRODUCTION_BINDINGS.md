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

## Local provider integration candidates

The M1 graph-registration slice persists full-graph digests for new revisions and registers internal candidate revisions against a verified source and an independently provided expected digest. Historical revisions without a registered digest are left unchanged. Candidate registration preserves the existing baseline reference, but baseline ownership, immutable definition storage, and revision binding still require an authoritative provider.

The M4 ordinary-execution slice requires a registered graph digest at HTTP execution ingress and denies candidate revisions through that route. Its receipt store admits only rows whose trust flag is exactly true and verifies the input digest against stored inputs using the common Unicode-compatible helper. M4 stores execution_duration in seconds and preserves metrics.total_duration_ms for M5 and M6, without changing historical values.

The receipt-to-assertion integration test uses Member4's authorized receipt store and TerminalReceiptAssertions directly. It verifies English and Malayalam/emoji outputs from real runner executions, readback after SQLite restart, missing and wrong-revision evidence rejection, failed assertions, cross-user denial, and untrusted evidence withholding. JWT verification uses a local test issuer.

| Binding | Current provider preparation |
| --- | --- |
| Authorization | Verified principal and ordinary workflow/revision/run authorization exercised. Recovery-specific composition remains unmounted. |
| Failure evidence | Strict ordinary terminal receipt read is available in the local slice. A scoped repair failure source remains unbound. |
| Snapshot preservation | New exact revision read and independent stored digest exercised. Historical unknown provenance remains unavailable to strict execution. |
| Graph schema policy | Existing M3 graph and M6 graph-policy contracts. Per-incident repair policy authority remains unbound. |
| Trusted replacement | No authoritative approved value provider. |
| Original requirements | M2 adapter exists. Verified-owner persistent baseline provider and atomic revision binding are missing. |
| Attempt reservation | Ordinary execution claims are durable. Recovery-specific attempt reservation remains unavailable. |
| Candidate execution | Internal durable revision registration exercised. Protected durable candidate execution receipts are still missing. |
| Structural validation | Existing M5 validator remains available. Live authorized recovery composition remains unmounted. |
| Regression verification | Actual ordinary receipts reach the existing assertion evaluator. Durable baseline and complete candidate receipt coverage remain missing. |
| Revision lifecycle | Promotion and restore remain unmounted. Complete authoritative verification-backed transition is missing. |
| Repair recording | Durable authorized repair attempt, result and rollback records remain unavailable. |

Authorized repair history remains unmounted. No production recovery providers were activated.

## Authoritative recovery verification handoff

RegisteredCandidateReader can use the accepted WorkflowService authorized immutable-revision lookup and the protected M4 terminal receipt reader. It requires a trusted failed run, exact original/candidate relationship, independently stored graph digests and a matching authoritative baseline reference. It remains unbound while the baseline provider and durable protected candidate receipts are unavailable.

M1 and M5 need a scoped append/read provider for verification evidence. Its immutable record key must include the verified subject, workflow ID, original revision and run ID, attempt identity, and candidate revision ID. Each record must carry the original baseline ID and digest, complete immutable required test references and definition digests, independently stored candidate graph digest, structural validation evidence, and authorized trusted candidate receipt associations for each canonical input digest. Include evaluated failed-test and regression outcomes and exact coverage. A missing or mismatched association must withhold verification.

Consumers should reuse VerificationBaseline, CandidateEvidence, RegisteredCaseExecution and VerificationResult. Promotion must resolve that evidence through an authorized read and atomically compare the expected active revision. A single passing execution or a caller-supplied success flag cannot authorize promotion. No production promotion, rollback or recovery binding is enabled.

The editor's saved-workflow path uses same-origin protected requests and the existing bearer verifier. Live deployment still needs an authorized sign-in/session owner, issuer and JWKS URL (or SUPABASE_URL), audience and algorithm configuration, and a same-origin session transport to the existing bearer dependency. No test credential is stored in the frontend.

## Gemini advisory transport

Member 6 uses the Gemini Developer API over HTTPS with `GEMINI_DIAGNOSIS_MODEL` and the existing environment-managed API key. The REST request uses only one structured-output envelope, `generationConfig.responseFormat.text`. The key is sent in the authentication header; the request contains only cleared diagnostic enums and, where independently allowed, a configuration field name. Automatic retries, redirects, tools, and function execution are disabled. The response is bounded and checked for a complete terminal candidate before strict Pydantic and router policy validation.

On December 14, 2026, `gemini-3.5-flash-lite` returned a strictly validated synthetic assertion-mismatch advisory through the existing diagnosis router. The advisory recommended reviewing the original assertion, required human review, and did not grant repair authority. This verifies diagnosis with synthetic evidence. Production recovery, promotion, restore, and rollback remain unavailable until the bindings above are accepted.

The legacy `AUTO_REPAIR_MAX_ATTEMPTS` setting does not control the recovery engine. The repair contract enforces a maximum of two automatic attempts, and cross-request enforcement still requires the durable attempt provider. Other members' `GEMINI_DEFAULT_MODEL` behavior is unchanged.

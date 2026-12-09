# Member 3 implementation tracker

Review target: 18 December 2026. Author verification is recorded below. Independent reviewer acceptance is pending for every row. The assigned branch and its GitHub remote matched at `128dfe7a91d84cf732bb6bb47ac40e13d9430107` on 9 December 2026.

The extracted official handoff was inspected. Team-leader architectural approval covers strict IC-05 readiness and preservation of explicit IC-06/07 connection identities, named handles and conditions. Final owner sign-off remains pending (SHARED_CONTRACT_DECISION_REGISTER.md, lines 3 and 9–12).

| Requirement | Implementation and publication | Author test and result | Remaining acceptance and owner |
|---|---|---|---|
| BRIEF-3-01 — Generate an executable graph from a structured plan | Published `b4377321644c12e27b78bb36b6fb2ab62ca80407`; `backend/app/services/workflow/generator.py`, `WorkflowGenerator.generate`, `to_workflow_definition`, `from_workflow_definition`; endpoint `generate_workflow`. | Full backend run includes `test_workflow_engine.py`. The untouched published M2 summary JSON returned 201 and an Input → LLM → Output graph in the isolated replay. | M3/M2 must bind the official producer ingress before legacy adaptation; verify the corrected actual echo response. |
| IC-05 — Reject non-ready plans before generation | Standalone preflight commit `8fda772089ebe16ecd6c5896e2591b0f7cb76335`, `backend/app/services/workflow/member2_ingress.py:validate_official_plan`. Public route remains on the published contract. | `test_member2_official_preflight.py` tests the unchanged published bodies and malformed variants; the helper accepts ready and rejects clarification. Published HTTP replay returned 201 for both. | M2/M3 confirm gate ordering, legacy migration and the exact structured 422. Replay must show ready 201, clarification 422, zero generator calls and zero rows on rejection. |
| IC-06/07 — Preserve explicit producer connections/configuration | Preflight commit `8fda772089ebe16ecd6c5896e2591b0f7cb76335`, `read_official_connections` preserves explicit ID, endpoints, named handle spelling conversion and condition at task-ID level. Published generator still uses legacy task routing. | The preflight suite verifies public examples and malformed variants. The untouched official summary and clarification bodies also passed their expected standalone checks. See the acceptance report. | M2/M3/M4 approve explicit-vs-alias precedence, task-to-node binding, metadata carrier, catalogue type compatibility, and corrected echo/contradiction captures. |
| BRIEF-3-02 — Component validation, topology and runtime compatibility | Published `e0f74b349a85a1e1d964ce9bb5a9612df3d4fe42`; `validator.py:WorkflowValidator.validate/_detect_cycles`, `generator.py:WorkflowGenerator.generate`. | Full run includes 23 hardening and 16 pinned M4 cases. M4 sequence, condition branches, joins and named mapping passed; the suite also reproduces runtime mismatches. | M3/M4 align approval, metrics, cycle, handle, edge identity, operator and tool rules; replay pinned runtime cases under agreed expectations. |
| BRIEF-3-03 — React Flow, targeted edit, comparison and rollback | Published `8b44339fc335c63683f3cd43be1e6798c4086d1a`; generator adapters, `WorkflowModifier`, `compare_workflows`, `rollback_to_version`. | Backend round trips covered all seven types and layout-only position changes. Revision tests cover edit, compare, rollback and immutability. TypeScript passed. Browser/editor acceptance remains blocked. | M1/frontend owner to wire authoritative save/reload, revision compare and restore. A browser test must prove persisted identity and retain the last valid graph after failure. |
| BRIEF-3-04 — Controlled revision-safe repair | Published `128dfe7a91d84cf732bb6bb47ac40e13d9430107`; `repair.py:apply_repair`; `/modify` remains generic. | `test_repair_policy.py` verifies explicit policy, immutable base, exact edge restoration and denied tampering. `test_member6_repair_interoperability.py` runs the published M6 bridge with M5 and checks accepted and rejected snapshots. | M1/M5/M6 approve authenticated permits, same-ID replacement, revision-scoped verification, atomic promotion and rollback. Test an entire recovery transaction with stale and invalid candidates. |

Regression commands and observed counts are in [the acceptance report](MEMBER3_INDEPENDENT_ACCEPTANCE_REPORT.md). Remaining shared decisions and owners are in [the dependency register](MEMBER3_EXTERNAL_DEPENDENCIES.md).

## Current IC-05/06/07 update

The team leader authorized implementation and publication subject to verification. The local public route now requires the official schema and raw readiness predicate. The explicit connection list is authoritative; dependencies, next steps and branch declarations must agree with it. Local standalone execution and fixture tests keep the internal legacy path. The public endpoint has no legacy bypass. The latest published branch has no binding yet.

The official ready and clarification bodies produced 201 and 422 respectively against the local endpoint. The generator ran once and zero times respectively. Each request retained the same active fixture and workflow row count (1 → 1). Public end-to-end acceptance remains open for requirements metadata, shared frontend migration, runtime and persistence integration.

## Approved baseline architecture and checkpoint decision

The team leader approved the immutable-reference architecture (Option B) in the latest authorization. The proposed carrier is `requirements_baseline` with `baseline_id` and `baseline_digest`. Field placement and the trusted revision service boundary require Member 1 and Member 2 confirmation. See the interface handoff and external dependency register.

Keep the readiness gate and explicit connection mapping local. In the latest checkpoint replay, the untouched ready plan returned HTTP 201 and the response discarded the baseline reference. A null digest and a malformed digest string also returned 201. The focused preflight and public endpoint suites passed 43 tests. That evidence establishes readiness and connection behavior and shows why the checkpoint fails the mandatory metadata condition. BRIEF-3-01 acceptance remains open.

## Implemented local baseline carrier

The local Member 3 implementation now requires a valid Member 2 baseline ID and digest before generation. It preserves the exact pair through generation and detached graph transformations. The failed checkpoint results above are historical. The corrected local behavior and test counts are in the acceptance report.

Publication and BRIEF-3-01 acceptance remain open for authoritative baseline verification, atomic revision binding and frontend fallback migration. No source or dependency changes were made to Member 1 or Member 2.

## Authoritative integration status

Independent Member 3 carrier implementation is complete. The public ready request still generates an unsaved graph after structural checks, without an authorized baseline lookup. Publication remains blocked by the missing composed authority boundary. GitHub DNS prevented live branch discovery. The cached Member 1 and Member 2 revisions and the fresh verification evidence are recorded in the acceptance report.

## Fail-closed checkpoint

The local public generation routes now stop when the authorized baseline resolver is unavailable. The official ready 201 recorded above is historical. The current ready request returns 503 before generation, and malformed or non-ready official plans keep their 422 responses. Detached graph generation and carrier transformations remain available. The isolated checkpoint passed its full suite. The complete working tree still has two older prompt integration expectations for HTTP 201 in the excluded Member 2 test file. Keep this checkpoint local pending coordination and remote access.

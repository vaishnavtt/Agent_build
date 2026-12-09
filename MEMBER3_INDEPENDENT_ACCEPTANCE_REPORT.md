# Member 3 independent implementation evidence

This report records author-run verification. Independent review, public IC-05 acceptance and composed cross-member integration are pending. No `integration/agentforge` head was returned by `git ls-remote` on 9 December 2026. A prior browser attempt timed out reaching the local Vite editor, and the composed host was unavailable for this run.

## Current results

| Check | Observed |
|---|---|
| Handoff reconciliation rerun | 20 focused preflight cases passed; both official standalone examples behaved as expected; verify_member3.py passed |
| Complete working-tree backend | 223 passed, 0 failed, 0 skipped, 4 deprecation warnings |
| Isolated published `128dfe7` plus the two local preflight code/test files | 208 passed, 0 failed, 0 skipped, 4 deprecation warnings |
| `verify_member3.py` | Passed all checks |
| Frontend `tsc --noEmit` | Passed |
| Published M2 handoff fixtures at `ed7d205c` | 5 passed, 0 failed, 0 skipped |

The M2 handoff tests ran with the existing bundled Node runtime using `node --test frontend/tests/handoff.test.mjs` against the two published test/source files extracted from the disposable Git repository. They exercise the M2 frontend DTO handoff with test responses.

From `backend`, the full command was `.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider`, followed by `.\.venv\Scripts\python.exe -B verify_member3.py`. The isolated run extracted `git archive 128dfe7 backend shared` to a temporary directory, overlaid only the two local files, and ran the same pytest command using the existing interpreter and a read-only `GIT_DIR` pointing at the repository object store. From `frontend`, the TypeScript command was `node node_modules/typescript/bin/tsc --noEmit`. Backend runs used `DATABASE_URL=sqlite:///:memory:` and an empty `GEMINI_API_KEY`. The pinned tests used `MEMBER4_PYPDF_PATH` pointing to an existing package directory and `MEMBER6_PYTHON` pointing to an existing Python 3.11+ interpreter with Pydantic v2. No live provider calls were made.

## Evidence and limits

- **BRIEF-3-01.** The public M2 summary and clarification blob bytes from `ee3038d0eec31b9d9167ff9a05dc116aa4f68f82` were posted unchanged via TestClient to the real M3 route with disposable SQLite and a wrapping generator spy. Both returned HTTP 201, both called the generator once, and each left workflow rows at 0 → 0. Those four relevant public artifact blobs (the schema, handoff and two examples) match current M2 `ed7d205c804e6d8ae0cef02599618453b27c0c3b`. The extracted official handoff is available and was inspected. Its SHARED_CONTRACT_DECISION_REGISTER.md (lines 3 and 9–12) approves the IC-05 and IC-06/07 architecture; final owner decisions are pending. The 20 new preflight cases run against the pinned public examples. They establish a standalone raw-data check, not an HTTP behavior change. The public ready example is three-node JSON summarization.
- **Official handoff replay.** The actual supplied MEMBER2_READY.json passed standalone preflight as a three-node summarization plan, preserving conn_T1_T2 (output → prompt) and conn_T2_T3 (response → input). The untouched MEMBER2_NEEDS_CLARIFICATION.json raised `ValueError: Member 2 plan is not ready under contract 1.1.0.` No public binding changed. The corrected two-node Input → Output echo and corrected contradictory-input bodies remain unavailable. The contradiction appears only as a historical defective ready/201 receipt (evidence/probe.txt, line 14; MEMBER2_MEMBER3_OFFICIAL_CONTRACT_HANDOFF.md, “Smallest required corrections,” lines 18–24).
- **BRIEF-3-02.** `test_member3_validation_hardening.py` exercises deep graphs, duplicate normalized IDs and structured invalid-input handling at published `e0f74b3`. `test_member4_runtime_compatibility.py` loads actual M4 `c46fb9e18e449ab66d5a1261ef9ffea10965bc91`: sequential, true/false, convergent join, named ports and approval pause/resume/rejection were exercised. Only Gemini HTTP was mocked. Approval can traverse both labeled edges on approval, rejection terminates, and metrics are collected for both flag values. Duplicate edge IDs, fallback handles, cycles and operator discrepancies remain contract issues.
- **BRIEF-3-03.** `test_react_flow_and_modifier_hardening.py` and `test_workflow_revision.py` verify all seven components, stable IDs, both handles, configuration including true/false `collectMetrics`, null/empty descriptions, graph differences, layout-only movement and rollback candidates at published `8b44339`. Flat graph round trips do not carry authoritative revision identity or canonical lifecycle timestamps. The existing frontend fallback may replace the prior graph after failure, and the editor's Save uses local storage.
- **BRIEF-3-04.** `test_repair_policy.py` validates controlled authorization, graph identity, named-port restoration, and immutable inputs at published `128dfe7`. `test_member6_repair_interoperability.py` executes published M6 `24c45aaa08e966d6f5b94f22200d0dcc905a4d18` and pinned M5 `bbc65b700a94a84adc251bf49f4cd108281d55cd`. A real M3 candidate passed, a detached missing-endpoint snapshot failed, and the original snapshot remained unchanged. The newer M5 head `a114aee5c0e09ee0ca1f89d36e9758d4ad16d283` was inspected for interface presence; runtime evidence is for the pinned revision. No full recovery, revision-scoped test evidence or authoritative activation was exercised.

## Public endpoint verification after implementation authorization

On the unpublished working tree, the untouched E: handoff bodies returned HTTP 201 (ready) and HTTP 422 (clarification). A wrapping spy counted one and zero generator invocations respectively. The existing SQLite workflow row, including its active flag, was identical after each request and row count stayed 1 → 1. No authoritative revision store was mounted. Ready retained conn_T1_T2 (node_T1.output → node_T2.prompt), conn_T2_T3 (node_T2.response → node_T3.input), and JSON output. The test also asserts a structural validator invocation. The conditional test is a synthetic fixture.

Clarification returned FastAPI detail with code EXECUTION_PLAN_NOT_READY, message “The Member 2 plan is not ready for generation.”, readiness_mismatch locations for status, plan_state and is_valid, clarification_count 2, validation_error_count 0. Raw diagnostic text and input values are omitted. This is the M3 local response contract and may need cross-service envelope alignment.

Fresh full working tree: 246 passed, 0 failed, 0 skipped, 2 warnings. Isolated 16ef5d0 plus the eight intended backend implementation/test files: 231 passed, 0 failed, 0 skipped, 2 warnings. verify_member3.py and TypeScript tsc --noEmit passed. The existing backend environment was used with its system Python 3.10 site directory appended for the already-available jsonschema library; no packages were installed. The runtime dependency is declared in backend/requirements.txt. Tests used isolated SQLite, the official fixture directory via MEMBER2_HANDOFF_DIR, and the existing M4/M6 compatibility environment.

The local, untracked Member 2 integration test was migrated to assert public 422 and independently retain all graph assertions on the internal generator. It was outside the isolated snapshot. Publication is on hold: the required metadata-preservation acceptance cannot pass with the current response contract.

## Controlled checkpoint replay

The following checks ran against the local endpoint with disposable SQLite and a wrapping generator spy. The first two requests used the untouched official handoff bytes. The remaining requests were synthetic mutations of the ready capture.

| Request | HTTP | Generator calls | Baseline reference in response |
|---|---:|---:|---|
| Official ready | 201 | 1 | Absent |
| Official clarification | 422 | 0 | Absent |
| Missing baseline ID key | 422 | 0 | Absent |
| Null baseline digest | 201 | 1 | Absent |
| Malformed digest string | 201 | 1 | Absent |
| Numeric baseline digest | 422 | 0 | Absent |

The seeded workflow row was identical before and after the replay, with the row count at 1. The existing preflight and public-generation tests passed 43 cases with two warnings in the combined replay process. They cover stable explicit connections and denial of direct legacy requests. The current frontend fallback in `frontend/src/context/WorkflowContext.tsx:555` still submits an unversioned stub to the public route. That caller requires migration. Live browser and authoritative baseline persistence were outside this replay. The full backend, isolated checkpoint and TypeScript checks above remain historical results. The checkpoint failed the publication condition, so the publication verification suite was not rerun.

## Baseline carrier regression results

After the correction, the untouched ready capture returned HTTP 201 with one generator invocation, the exact producer baseline pair and both explicit named connections. Untouched clarification returned 422 with zero generator invocations. Synthetic null, empty, malformed, numeric, Boolean, missing and partial references returned 422 with zero generator invocations. Each isolated replay kept the seeded workflow row identical at 1 to 1. Before this correction, ready returned 201 without the pair, and null and malformed digest strings also returned 201.

The 26 added cases in `test_member2_public_generation.py` and `test_member3_baseline_carrier.py` cover invalid input, exact producer adaptation, JSON serialization, canonical conversion, flat and canonical React Flow HTTP round trips, layout, configuration and edge edits, comparison, target rollback, protected repair candidates and historical compatibility. Tests with modified pairs are synthetic. No authoritative lookup was exercised.

Focused backend: 162 passed, 2 warnings. Full working tree: 272 passed, 2 warnings. Isolated published 16ef5d0 plus the 13 intended backend files: 257 passed, 2 warnings. No failed or skipped cases in the successful runs. The first isolated attempt hit the Windows path length limit in Git-backed fixtures; the shorter isolated path passed. `verify_member3.py`, frontend `tsc --noEmit`, and Git whitespace verification passed. The prior remote DNS failure limits live remote verification and is unrelated to implementation behavior.

## Authoritative baseline follow-up

Inspected cached Member 1 `6165c83ab765adb70c867e75657fb1a15226243e` and Member 2 `ee3038d0eec31b9d9167ff9a05dc116aa4f68f82`. Read-only remote reference inspection failed at GitHub DNS resolution. The actual archived Member 2 digest function reproduced all four identity fields in the untouched ready capture. The handoff supplied no authorized lookup or stored record receipt for that capture. Looking it up in an empty disposable SQLite store returned unknown; no official record was seeded. This does not establish absence from the producer's own store.

The actual archived Member 2 service accepted a synthetic saved pair, rejected a wrong full digest, bound the fixture revision, and returned the pair and original text in a fresh session. The testing and recovery projections returned the same digest. That run did not compose Member 1, 5 or 6 and did not test owner authorization, atomic revision save, or process restart. The archived Member 2 API test file could not collect because the existing environment lacks `langgraph`.

Fresh Member 3 public-generation replay: 36 passed, one warning. The ready capture returned 201 with the exact pair and named connections, and the clarification capture returned 422 without generator calls. Tests kept the existing SQLite workflow row unchanged. These results establish structural behavior only. No production code changed and the full suite was not rerun.

## Fail-closed verification

With the untouched official handoff bodies, ready returned HTTP 503 with `detail.code=BASELINE_VERIFICATION_UNAVAILABLE`, clarification returned HTTP 422, and both made zero generator calls. Invalid references and unversioned steps/tasks remained 422. A test-only authorization denial returned 403 with no generator call. A prompt endpoint regression verified zero architect and generator calls when the architect was present. In the isolated HTTP fixtures each request left the existing workflow row and count unchanged (1 to 1). Detached generation retained the exact baseline pair, JSON output and named connections; the conditional test retained its label. Neither test proves authoritative integration.

| Run | Passed | Failed | Skipped | Warnings |
|---|---:|---:|---:|---:|
| Focused backend | 206 | 0 | 0 | 2 |
| Complete working tree | 273 | 2 | 0 | 2 |
| Short isolated snapshot, published 16ef5d0 plus the 13 Member 3 backend files | 260 | 0 | 0 | 2 |

The two full-tree failures are `test_api_generate_from_prompt` and `test_api_generate_from_prompt_mocked_ai_provider` in the pre-existing untracked `backend/tests/test_member2_integration.py`. They expect 201 for a public prompt request with no authoritative baseline. Both observed 503. That file was preserved and excluded from the snapshot. `verify_member3.py`, frontend TypeScript and `git diff --check` passed. Live ref inspection failed at GitHub DNS resolution. No stage, commit or push was performed.

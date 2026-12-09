# Member 3 interface handoff

Published repair base: `128dfe7a91d84cf732bb6bb47ac40e13d9430107`. The standalone preflight is in `8fda772089ebe16ecd6c5896e2591b0f7cb76335`. HTTP routes below use `/api/v1/workflows` and are defined in `backend/app/api/v1/endpoints/workflows.py`.

| Route or function | Input → output | Error behavior and boundaries |
|---|---|---|
| POST `/generate`, `WorkflowGenerator.generate` | Raw object with supported plan aliases → `WorkflowCreate` (201) | Body parsing or conversion errors produce 422. The published route invokes generation without the official readiness gate. No persistence. |
| POST `/generate-from-prompt` | `GenerateFromPromptRequest` → `GenerateFromPromptResponse` (201), containing plan, workflow and validation | 503 if the local architect is unavailable; 422 on processing failure. This is separate from the published M2 `/agents/analyze` DTO handoff. |
| `to_workflow_definition` / `from_workflow_definition` | Flat workflow model ↔ canonical document with `schemaVersion`, `metadata`, configuration, nodes, edges | Export accepts a caller-supplied workflow ID and can generate a UUID and timestamps. Flat import carries editable metadata and graph data. Persistence owns authoritative IDs and revision lifecycle timestamps. |
| POST `/to-react-flow` and `/from-react-flow` | `WorkflowBase` → canvas dictionary; `ReactFlowPayload` → `WorkflowCreate` | Invalid input or import conversion returns 422. The Python export adapter also accepts a canonical dictionary. Node IDs, handles, position and config, edge IDs and conditions, editable metadata and configuration are preserved. |
| GET `/components`; `ComponentLibrary.validate_node_config` | Catalogue request → `ComponentCatalogResponse`; node type and config → validated config | Config validation raises on invalid known fields. Catalogue defaults describe graph creation behavior. |
| POST `/validate` | `WorkflowValidationRequest` containing a graph dictionary → `ValidationResult` with errors, warnings and metrics (200) | Graph issues are in the report. Request schema failures may return 422. A warning-only report can be valid even where the runtime rejects execution. |
| POST `/modify` | `WorkflowModifyRequest` containing workflow and patch → workflow and `WorkflowDiff` | Conversion/modification failures return 400. Generic immutable edit, no repair authorization or persistence. |
| POST `/compare` and `/rollback` | Two caller-supplied workflow snapshots → diff or forward-version rollback candidate and diff | Uses local graph snapshots. Durable compare/restore requires authoritative revisions from M1. Rollback processing failures return 400. |
| `apply_repair(patch, modifier)` | In-process typed `WorkflowBase`, approved operation/field policy, nonempty provenance, optional digest, allowed operations → detached validated candidate | Rejects malformed or unauthorized changes. The local digest checks supplied content. The service does not authenticate caller evidence and has no persistence, activation or public repair route. |
| **Unbound** `validate_official_plan`, `read_official_connections` | Explicitly selected raw M2 plan → preflight or list of translated connection records using producer task IDs | Fails closed on the five readiness fields before inspecting tasks; checks component/config and references, named ports and connection shape. Raises local `ValueError` without a public 422 contract. Conversion preserves ID, endpoints, `sourceHandle`, `targetHandle` and condition. No route calls it yet. |

`WorkflowBase`, `WorkflowCreate`, node and edge models live in `backend/app/schemas/workflow.py`. The shared canonical document is described by `shared/workflow.schema.json`. A graph revision `version` is separate from M2's `schema_version` and `contract_version`, both `1.1.0` at official ingress.

| Component | Input handles | Output handles |
|---|---|---|
| Input | — | `output` |
| LLM | `prompt`, `context` | `response`, `tokens` |
| Document Reader | `filePath` | `content`, `metadata` |
| Tool | `params` | `result`, `error` |
| Condition | `input` | `true`, `false` |
| Human Approval | `payload` | `approved`, `rejected` |
| Output | `input` | — |

These are graph handle names from the M3 catalogue and shared definitions. Condition and Approval labels survive graph conversion. Runtime execution behavior is tracked separately.

- **M1** owns authenticated storage, stable workflow/revision IDs, save/reload, explicit promotion, and durable restore. M3 supplies graphs and candidates.
- **M2** supplies the execution plan including raw readiness fields and explicit connections. The inspected official MEMBER2_READY.json is a three-node summary plan. Standalone conversion preserved `conn_T1_T2` as `output → prompt` and `conn_T2_T3` as `response → input`. The actual clarification body failed standalone readiness. SHARED_CONTRACT_DECISION_REGISTER.md (lines 3 and 9–12) records architectural approval for readiness and explicit connection preservation. Owners still need to confirm gate ordering, legacy migration, exact 422 diagnostics, task-to-node binding, routing reconciliation, payload types and requirements metadata carriage. The public endpoint remains unbound.
- **M4** accepts nodes and edges through its actual runner. Its runtime interpretation of branch labels, named handles and metrics needs agreement with M3.
- **M5** validates candidate snapshots via the M6 bridge and owns revision-scoped test evidence.
- **M6** owns trusted recovery planning and orchestration. Its snapshot bridge interoperates with an M3 candidate. An approved adapter must translate a verified permit into the controlled patch without losing identity or evidence.

## Authorized local binding

In the unpublished implementation, generate_workflow accepts only official Member 2 DTOs. official_schema_errors checks the supplied Draft 7 schema (a copy of the official schema held in the M3 workflow package). prepare_official_plan runs raw readiness, rejects conflicting aliases and routing, validates named ports and topology, and returns shaped tasks plus explicit connections. WorkflowGenerator.generate receives the explicit list as a keyword and maps producer task IDs onto stable node IDs. It then runs structural validation. It returns the existing unsaved WorkflowCreate output. Graph/schema failures are HTTP 422 in FastAPI detail, with stable code and message. Schema and readiness failures include field locations where available. Non-ready plan diagnostics include counts instead of returning raw producer strings.

Direct unversioned plans are internal generator inputs. The server-side prompt architect remains a separate path; it does not accept a client-submitted plan. This branch lacks an authoritative Member 1 auth binding. No identity or authorization shim was added.

WorkflowCreate, canonical graph export/import, ReactFlowPayload, and the authoritative persistence update DTO do not expose an approved carrier for original requirements, typed acceptance criteria or baseline linkage. The caller must retain the producer DTO. This patch does not establish round-trip metadata preservation or satisfy that acceptance criterion.

## Option B carrier proposal for owner confirmation

Use the single optional object `requirements_baseline: {baseline_id, baseline_digest}` at the top level of the flat workflow DTO and React Flow export/import payload, and at `metadata.requirements_baseline` of the canonical workflow and revision snapshot. Translate the existing top-level Member 2 plan fields into this object. Propose strict strings matching `^bl-[0-9a-f]{16}$` and `^[0-9a-f]{64}$` respectively. Both keys are required whenever the object appears, and explicit null, a half-pair, or a malformed value fails validation. Official ready generation requires the pair. Historical graphs and internal fixtures may omit the whole object; an omitted field on a historical graph grants no baseline-backed verification. An edit of a bound graph inherits its existing pair.

Generation and editor round trips carry the reference without writes. The composed backend must check existence, authorization and equality to the authoritative full digest using the agreed Member 1 interface. Treat incoming metadata as a claim to verify. Keep the requirements digest separate from the repair stale-check graph digest. Preserve original requirements and criteria in the immutable store.

Member 2's published `ee3038d0` already provides `POST /api/v1/agents/baselines/bind`, `GET /api/v1/agents/baselines/{workflow_id}/{revision_id}` and its `/testing` view. The published bind uses an optional digest and a separate commit. Reuse its data and lookup semantics behind the authorized Member 1 revision boundary. Member 1's published `6165c83` canonical snapshot supports dictionary metadata but has no typed reference or atomic save/bind integration. On save, verify the principal owns the workflow and may use the baseline, resolve the exact pair, and commit the revision and binding together. On restore, select the authorized target revision's pair and bind it to the new forward revision. Promotion must verify the candidate's existing binding before activation. Repair candidates inherit their base pair. Business requirement changes require explicit creation and authorization of a new immutable baseline and a new bound revision.

Acceptance cases must cover exact producer pair and exact lookup of original text, requirement IDs, acceptance criteria and criterion IDs; missing, partial and malformed pairs; canonical and React Flow round trips; layout and executable edits; comparison of changed or removed references; authorized target rollback; repair denial and failed-edit immutability; atomic write failure; revision readback after restart; wrong owner, revision or digest denial; and original verification inputs delivered to Members 5 and 6. Use untouched ready and clarification for producer replay. Label failure injection and modified baseline values as synthetic. Composed persistence evidence requires the real authorized service.

## Implemented Member 3 boundary

The carrier described above is now implemented for local generation and graph transformations. `RequirementsBaselineReference` validates strict Member 2 strings. `WorkflowBaselineCarrier` provides the optional pair in flat workflow DTOs and React Flow payloads, omits it for historical graphs, and rejects explicit null. The reference is frozen. Canonical graph conversion uses `metadata.requirements_baseline`. The React Flow export route accepts both flat and canonical input. The official plan preflight validates before generation and forwards the exact fields through the existing explicit-connection path.

The modifier rejects attempts to edit the carrier via a graph patch. Comparison reports reference changes. Detached rollback retains the target workflow pair. Controlled repair includes the pair in protected metadata and the workflow integrity check still hashes the workflow separately. Generation, import, edits and candidate preparation perform no baseline lookup or persistence. A syntactically valid reference in these payloads is an unverified claim.

## Authoritative service boundary

At cached Member 2 `ee3038d0`, `RequirementBaselineService.assert_immutable_identity(baseline_id, expected_digest)` checks existence and full stored digest equality without principal or ownership checks. `BaselineLookupResponse` is a revision-bound readback DTO. `BaselineBindRequest.baseline_digest` is optional, and binding commits separately. The bare service or bind endpoint cannot authorize public generation. At cached Member 1 `6165c83`, the workflow owner authorization and revision lifecycle lack a baseline resolver and a typed, atomic bind contract.

The current frontend unversioned stub is assembled at `frontend/src/context/WorkflowContext.tsx:560` and posted at line 571. Member 1/frontend must remove the stub fallback or submit an untouched official Member 2 ready plan with the five explicit readiness fields, baseline pair, tasks and explicit connections. When planning is unavailable or non-ready, keep the last valid graph and present failure or clarification. Acceptance requires no stub POST, an authorized ready graph with the exact pair, and a bound revision readback after a restart.

## Fail-closed HTTP behavior

In `backend/app/api/v1/endpoints/workflows.py`, `generate_workflow` runs official schema and preflight checks before the authoritative verification guard. The current guard raises HTTP 503, and the generator and structural validation are unreachable from that request. This standalone router has no composed verified-principal dependency. The prompt route also stops with HTTP 503, before calling its architect or generating a graph. Neither route creates workflow records. The established 422 schema, readiness and baseline format errors still take precedence on the official plan route.

The next integration is the real Member 1 authenticated resolver and the Member 2 official stored baseline readback, then authenticated verification before the generator. Members 2 and 4 must coordinate the caller/runtime migration with the frontend owner. `WorkflowContext.tsx:545` handles prompt 503 by posting the unversioned stub at lines 560–574. The stub now receives 422, and the outer handler at lines 615–624 falls back to a local template. Migrate to an actual official plan or retain the current canvas and show the failure; a local preview must not be treated as an authorized workflow.

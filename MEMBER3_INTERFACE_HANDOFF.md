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

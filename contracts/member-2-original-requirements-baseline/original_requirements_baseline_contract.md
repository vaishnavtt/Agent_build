# Original Requirements Baseline Contract (`Member 2` Producer Specification)

- **Baseline Schema Version:** `1.0.0` (`BASELINE_SCHEMA_VERSION`)
- **Execution-Plan Compatibility Version:** `1.1.0` (`shared/execution_plan.schema.json`)
- **Pydantic Producer Model:** `OriginalRequirementsBaselinePayload` (`backend/app/schemas/requirement_analysis.py`)
- **JSON Schema:** `original_requirements_baseline.schema.json`
- **Member 2 Branch:** `member-2` (`87eaa34f368c8adda1f610d55cd708f0f7f9811b` prior base; active working release on `member-2`)

---

## 1. Authority & Responsibility Split (Confirmed vs. Blocked)

- **Member 2 (Implemented locally):** Extracts original natural-language prompt verbatim (`original_text`), clarification answers, inclusions, exclusions, requested output format, explicit conditions/thresholds, stable requirement IDs (`REQ-01..`), typed acceptance criteria with stable IDs (`AC1..`), computes compatibility canonical digests (`bl-<16 hex>` + 64-hex SHA-256), and propagates `baseline_id` + `baseline_digest` inside `ExecutionPlanResponse` (`1.1.0`).
- **Member 1 (`BLOCKED` on `origin/feat/m2-backend-workflow-crud` @ `6165c83`):** Member 1 owns authoritative storage, ownership enforcement (`HostPrincipal`), registration, and retrieval. Member 1 currently has **no** baseline models or baseline API endpoints.
- **Explicit Distinction Rule:** Until Member 1 implements authoritative storage and retrieval, `OriginalRequirementsBaselinePayload.baseline_authority` **MUST** remain `"local_compatibility_only"`, never `"member1_authoritative"`.

---

## 2. Versioning Separation Rules

| Artifact | Version Field | Value | Scope |
|---|---|---|---|
| Execution Plan DTO | `schema_version` / `contract_version` | `1.1.0` | Task graph, ports, connections, readiness gating (M2 -> M3) |
| Original Requirements Baseline | `baseline_schema_version` | `1.0.0` | Immutable original requirements, stable `REQ-*` / `AC*` IDs, and canonical digest |
| Cross-Reference Link | `execution_plan_schema_version` | `1.1.0` | Declares baseline payload compatibility with `ExecutionPlanResponse` v1.1.0 |

- Adding `OriginalRequirementsBaselinePayload` introduces **zero** breaking changes to `shared/execution_plan.schema.json` (`1.1.0`).

---

## 3. Identifier & Immutability Guarantees

1. `REQ-01`, `REQ-02`, ... are assigned deterministically from requirement extraction BEFORE task decomposition and do not depend on downstream task ordering or layout edits.
2. `AC1`, `AC2`, ... link directly to `REQ-*` (`requirement_id`) and preserve typed assertions (`expected`, `verification_intent`, `operator`, `expected_value`).
3. Neither Member 5 testing nor Member 6 repair may regenerate, rename, or mutate baseline `REQ-*` or `AC*` records or overwrite `baseline_id`/`baseline_digest`.
4. Altered criteria or requirements MUST mint a new baseline identity (`baseline_id`, `baseline_digest`) while retaining `parent_baseline_id` lineage if amended.

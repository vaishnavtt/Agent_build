# Member 2 Original Requirements Baseline — Final Cross-Member Handoff

- **Producer Role & Branch:** Member 2 (`member-2`, base verified SHA `87eaa34f368c8adda1f610d55cd708f0f7f9811b`)
- **Baseline Schema Version:** `1.0.0` (`OriginalRequirementsBaselinePayload`)
- **Execution-Plan Compatibility:** `1.1.0` (`shared/execution_plan.schema.json`)

---

## 1. Confirmed Shared Contract vs. Pending / Blocked Dependencies

### Implemented & Verified by Member 2
1. **Producer Model & Schema (`1.0.0`):** `OriginalRequirementsBaselinePayload` (`backend/app/schemas/requirement_analysis.py`) + `original_requirements_baseline.schema.json` preserves exact original text, SHA-256 digests, clarification answers/fingerprint, explicit inclusions & exclusions (`CON-02`), output format (`CON-01`), structured `REQ-01..` IDs (independent of task ordering), typed `AC1..` criteria mapped to `REQ-*`, edge cases, and test scenarios.
2. **Strict Deterministic Canonicalization & Digest (`bl-<16hex>` / `<64hex>`):** `canonical_json` & `compute_baseline_digests` (`backend/app/services/baseline_service.py`) enforce UTF-8, `ensure_ascii=False`, `sort_keys=True`, `separators=(",", ":")`, `allow_nan=False`, and reject `NaN`/non-string dict keys.
3. **Member 3 `1.1.0` Readiness & Reference Handoff:** Untouched Echo capture (`evidence/member-2/corrected_ready_echo.json`) passes M3 (`4995afc`) `official_schema_errors`, `prepare_official_plan`, `WorkflowGenerator.generate`, canonical/ReactFlow/modifier round trips, preserving `requirements_baseline` (`bl-cfcce7d439f725a5` / `cfcce7d4...`), `conn_T1_T2`, and `raw_text`. Untouched Contradictory capture (`evidence/member-2/contradictory_response.json`) is rejected by M3 with `HTTP 422 EXECUTION_PLAN_NOT_READY`.

### Pending / Blocked on External Owners
1. **Member 1 Authoritative Baseline Persistence (`BLOCKED` — `origin/feat/m2-backend-workflow-crud` @ `6165c83`):** Member 1 has workflow/revision CRUD and `HostPrincipal` auth, but has no baseline tables, register/retrieve routes, or `requirements_baseline` revision binding yet (see `member1_baseline_interface_handoff.md`).
2. **Member 3 Public Save & Verification Binding (`BLOCKED` — `origin/feat/member-3-workflow-generation` @ `4995afc`):** Public `POST /api/v1/workflows/generate` intentionally fails closed with `HTTP 503 BASELINE_VERIFICATION_UNAVAILABLE` until Member 1's authoritative resolver exists, and creates `0` `workflow_baseline_bindings` rows (see `member3_baseline_preservation_handoff.md`).
3. **Member 5 & Member 6 Authoritative Production Wiring (`PENDING`):** Local schema & canonical shape compatibility verified against `origin/member-5` (`a114aee`) and `origin/feature/member6-self-repair` (`52b0e5d`); authoritative runtime binding awaits Member 1 (see `member5_acceptance_criteria_handoff.md` and `member6_repair_preservation_handoff.md`).

---

## 2. Deliverable Inventory (`contracts/member-2-original-requirements-baseline/`)

1. `original_requirements_baseline.schema.json`
2. `original_requirements_baseline_contract.md`
3. `baseline_canonicalization_and_digest.md`
4. `member1_baseline_interface_handoff.md`
5. `member3_baseline_preservation_handoff.md`
6. `member5_acceptance_criteria_handoff.md`
7. `member6_repair_preservation_handoff.md`
8. `baseline_registration_request.json`
9. `baseline_registration_actual_response.json`
10. `baseline_retrieval_actual_response.json`
11. `baseline_contract_verification_results.md`
12. `MEMBER2_ORIGINAL_REQUIREMENTS_BASELINE_FINAL_HANDOFF.md`

# Member 5 Acceptance Criteria & Reliability Testing Handoff (`Member 2` → `Member 5`)

- **Verified Member 5 Branch / SHA:** `origin/member-5` @ `a114aee5c0e9ee0ca1f89d36e9758d4ad16d283`
- **Inspected Member 5 Interfaces:** `backend/app/schemas/testing.py` (`StructuredRequirementsInput`, `StructuredAcceptanceCriterionInput`), `backend/app/services/testing/definition_digest.py` (`compute_definition_digest`)

---

## 1. Contract Compatibility Verified

- **Member 2 → Member 5 Schema Alignment:** Member 2's local compatibility readback (`GET /api/v1/agents/baselines/{workflow_id}/{revision_id}` captured in `baseline_retrieval_actual_response.json`) validated cleanly against Member 5's `StructuredRequirementsInput.model_validate(...)` with `criteria_ids=['AC1', 'AC2']`.
- **Canonical Digest Parity:** Member 2's `canonical_json` (`UTF-8`, `sort_keys=True`, `separators=(",", ":")`, `ensure_ascii=False`, `allow_nan=False`, rejecting `NaN`/`Infinity`/non-string dict keys) matches Member 5's `definition_digest.py` canonical JSON serialization rules.

---

## 2. Consumer Obligations for Member 5

1. **Authoritative Source (`BLOCKED` on Member 1 `6165c83`):** Once Member 1 ships authoritative retrieval (`GET /api/v1/baselines/by-revision/{workflow_id}/{revision_id}`), fetch immutable original acceptance criteria from Member 1 scoped by `(workflow_id, revision_id)` and verify `baseline_digest`.
2. **Never Regenerate Criteria:** Evaluate generated workflows strictly against original baseline `acceptance_criteria` (`AC1`, `AC2`, ...) mapped to original requirements (`REQ-01`, `REQ-02`, ...). Do not alter or renumber `criterion_id` / `requirement_id`.
3. **Traceability in Evidence:** Always record `criterion_id`, `requirement_id`, `baseline_id`, and `baseline_digest` in test case results and reliability reports, keeping original baseline criteria clearly separated from any extra exploratory test cases.

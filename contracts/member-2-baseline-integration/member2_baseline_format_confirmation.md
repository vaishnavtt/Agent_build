# Member 2 Baseline Format & Storage Status Confirmation

- **Branch:** `member-2`
- **Producer Modules:** `backend/app/services/baseline_service.py`, `backend/app/schemas/requirement_analysis.py`, `backend/app/models/requirement_baseline.py`
- **Published Evidence Inspected:**
  - `evidence/member-2/corrected_ready_echo.json`
  - `evidence/member-2/contradictory_response.json`
  - `evidence/member-2/verification_results.md`
  - `evidence/member-2/published_commit.txt`

---

## 1. Confirmed Published ID & Digest Formats

| Property | Exact Format / Implementation | Example from `evidence/member-2/corrected_ready_echo.json` |
|---|---|---|
| **Baseline ID** | `f"bl-{baseline_digest[:16]}"` (`^bl-[0-9a-f]{16}$`) | `"bl-cfcce7d439f725a5"` |
| **Baseline Digest** | 64-character lowercase SHA-256 hex digest (`^[0-9a-f]{64}$`) | `"cfcce7d439f725a5a315a03369d4c3814c0ba5f8892450b7f4fa3f1afebf9959"` |
| **Source Text Digest** | SHA-256 hex over whitespace-normalized UTF-8 `original_text` | `"2c38d8d7c6b2a20f26016d2726bef1ba2f00526d609bb2281efa34630e76aea5"` |
| **Digest Algorithm & Canonicalizer** | `hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()` using `json.dumps(normalized, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)` | Includes `original_text`, `clarification_answers`, `requirements`, `acceptance_criteria`, `edge_cases`, `test_scenarios`; excludes `baseline_id` and timestamps. |

---

## 2. Authority & Persistence Status Accounting

| Checkpoint | Status Tag | Verification Evidence |
|---|---|---|
| Canonical baseline payload prepared by M2 (`OriginalRequirementsBaselinePayload`) | **`LOCAL_BASELINE_PAYLOAD`** | `contracts/member-2-original-requirements-baseline/baseline_registration_request.json` validated against `original_requirements_baseline.schema.json`. |
| Deterministic canonical digest & `bl-<16hex>` ID computed/verified locally | **`LOCAL_DIGEST_VERIFIED`** | Identical `baseline_id`/`baseline_digest` across repeated `POST /api/v1/agents/analyze` calls; matches Member 3 `RequirementsBaselineReference` regexes & Member 5 `definition_digest.py` JSON rules. Local M2 compatibility SQLite rows preserve original text, requirements (`REQ-*`), acceptance criteria (`AC*`), edge cases, and test scenarios. |
| Registered in Member 1 authoritative ownership-scoped store | **`NOT ACHIEVED (BLOCKED ON M1 6165c83)`** | Do **not** label as `AUTHORITATIVE_BASELINE_REGISTERED`; Member 1 (`6165c83`) has no baseline registration endpoint or storage table. |
| Retrieved via Member 1 authoritative ownership-scoped endpoint | **`NOT ACHIEVED (BLOCKED ON M1 6165c83)`** | Do **not** label as `AUTHORITATIVE_BASELINE_RETRIEVED`; authorized retrieval on M1 (`6165c83`) does not exist yet. Local compatibility lookup (`GET /api/v1/agents/baselines/{workflow_id}/{revision_id}`) works inside Member 2's local store only. |

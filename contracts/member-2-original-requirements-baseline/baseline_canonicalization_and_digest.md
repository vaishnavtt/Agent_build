# Canonical Serialization & Digest Compatibility (`Member 2` ↔ `Member 1` / `Member 3` / `Member 5` / `Member 6`)

- **Producer Implementation:** `canonical_json`, `compute_sha256`, `compute_baseline_digests` in `backend/app/services/baseline_service.py`
- **Member 5 Parity Reference:** `compute_definition_digest` in `origin/member-5:backend/app/services/testing/definition_digest.py` (`a114aee`)

---

## 1. Exact Canonical Serialization Rules

1. **Encoding:** UTF-8 (`text.encode("utf-8")`).
2. **Unicode:** `ensure_ascii=False` (preserves UTF-8 characters without `\uXXXX` escaping variance).
3. **Key Ordering:** Recursive `sort_keys=True` across all dictionary levels.
4. **Whitespace / Separators:** Compact `separators=(",", ":")` (zero whitespace after `,` or `:`).
5. **Non-Finite / Invalid Values:** `allow_nan=False`; `_canonical_value` rejects `NaN`, `Infinity`, `-Infinity`, and non-string dictionary keys with `CanonicalSerializationError`.
6. **Array Ordering:** Ordered arrays (`acceptance_criteria`, `edge_cases`, `test_scenarios`, `requirement_records`) preserve their deterministic array order.
7. **Text Normalization Before Digest:** `" ".join((original_text or "").strip().split())` (`source_text_digest`), trimmed non-empty `clarification_answers` (`clarification_fingerprint`).

---

## 2. Digest Algorithm & Reference Format

- **Algorithm:** `SHA-256` hexadecimal lowercase digest (`^[0-9a-f]{64}$`).
- **Baseline ID Format:** `f"bl-{baseline_digest[:16]}"` matching Member 3's strict pattern `^bl-[0-9a-f]{16}$` (`RequirementsBaselineReference`).
- **Included Payload Fields (Excluded: `baseline_id`, timestamps, task graph/layout, execution results):**
```json
{
  "original_text": "<normalized original_text>",
  "clarification_answers": { "<q_id>": "<trimmed_answer>" },
  "requirements": { "...": "..." },
  "acceptance_criteria": [ ... ],
  "edge_cases": [ ... ],
  "test_scenarios": [ ... ]
}
```
- **Invariant Under Downstream Edits:** Reordering or editing downstream tasks/nodes/edges/positions/node-configs does **not** alter `baseline_id` or `baseline_digest`.

---

## 3. Member 1 Parity Status

- **Local Compatibility Verification:** **PASS** — Verified deterministic across repeated calls, mutated requirements/AC/constraints, key permutations, UTF-8 characters, and aligned with Member 3's `RequirementsBaselineReference` regexes and Member 5's `json.dumps(..., sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)` canonical rules.
- **Authoritative Member 1 Parity:** **BLOCKED** — Member 1 (`origin/feat/m2-backend-workflow-crud` @ `6165c83`) has not yet implemented baseline storage, canonical serialization, or digest verification endpoints.

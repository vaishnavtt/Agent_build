# Member 6 Repair & Recovery Baseline Preservation Handoff (`Member 2` → `Member 6`)

- **Verified Member 6 Branch / SHA:** `origin/feature/member6-self-repair` @ `52b0e5d87d5285bfc5f2aad6d57527a193508fdf`
- **Inspected Member 6 Interfaces:** `backend/app/services/repair/diagnosis.py` (`OriginalRequirements`, `AcceptanceCriterion`), `backend/app/services/repair/service.py` (`RequirementsSource.get_original_requirements`), `backend/app/services/repair/consumer_adapter.py` (`_baseline(graph)`)

---

## 1. Contract Compatibility Verified

- **Canonical Graph Baseline Reference:** Member 6 `consumer_adapter.py:_baseline(graph)` expects `graph["metadata"]["requirements_baseline"]` containing **exact keys** `{"baseline_id", "baseline_digest"}` (`bl-<16hex>`, 64-hex SHA-256) and forbids root-level `"requirements_baseline"` in canonical definitions. Member 3 (`4995afc`) `to_workflow_definition` output from Member 2's Echo plan satisfies this exact shape (`keys == {"baseline_id", "baseline_digest"}`).
- **`RequirementsSource` Record Shape:** Member 2's `RequirementBaselineService.get_original_requirements(workflow_id, revision_id)` returns immutable `OriginalRequirementsRecord(description=..., acceptance_criteria=(OriginalCriterionRecord(criterion_id, description), ...), baseline_id=..., baseline_digest=...)` matching Member 6's `OriginalRequirements` / `AcceptanceCriterion` dataclasses. (Production authoritative wiring remains `PENDING` until Member 1 implements authoritative retrieval.)

---

## 2. Consumer Obligations for Member 6

1. **Preserve Baseline Identity & Digest Across Repair:** Never strip, overwrite, regenerate, or amend `metadata.requirements_baseline` (`baseline_id`, `baseline_digest`) during diagnosis or repair candidate construction.
2. **Preserve Original IDs & Criteria:** Retain original `REQ-*` requirement IDs and `AC*` acceptance criterion IDs verbatim across all repair attempts (`check_registered_candidate_run` verification gate).
3. **Separate Repair Artifacts from Baseline:** Persist repair attempts, failure diagnoses, and recovery evidence strictly in repair-scoped records (`workflow_recoveries`), never mutating the immutable requirements baseline store.
4. **Never Regenerate Criteria During Repair:** Validate repaired candidates exclusively against the authoritative original requirements & acceptance criteria retrieved for `(workflow_id, revision_id)`.

# Member 5 Acceptance Criteria Handoff

- **Owner:** Member 5 (`origin/member-5` @ `a114aee5c0e9ee0ca1f89d36e9758d4ad16d283`)
- **Producer:** Member 2 (`member-2`)

## Verified Status

- Executed Member 5 `TestCaseGenerator.generate` against M2's `StructuredRequirementsInput` + M3's Echo workflow:
  - Emitted 4 test cases with `generation_source='structured_requirement'`.
  - Preserved exact original IDs **`criterion_ids=['AC1', 'AC2', None, None]`** (`source_scenario_id=['TS1', 'TS2', 'EC1', 'EC2']`) and **`req_ids=['REQ-01', 'REQ-02', None, None]`** without mutating or regenerating M2's acceptance criteria.
- **Remaining Blocker:** Authoritative retrieval of original acceptance criteria from Member 1 (`6165c83`) is `BLOCKED` pending M1 backend implementation.

## Required Next Actions for Member 5

1. Read authoritative `StructuredRequirementsInput` via Member 1's scoped `(workflow_id, revision_id)` lookup endpoint once published.
2. Continue preserving `criterion_id`, `requirement_id`, `baseline_id`, and `baseline_digest` in test/reliability/regression reports and keep any newly generated tests distinct from immutable `AC*` records.

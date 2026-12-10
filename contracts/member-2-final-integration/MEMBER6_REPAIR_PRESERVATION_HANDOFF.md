# Member 6 Repair & Recovery Preservation Handoff

- **Owner:** Member 6 (`origin/feature/member6-self-repair` @ `52b0e5d87d5285bfc5f2aad6d57527a193508fdf`)
- **Producer:** Member 2 (`member-2`)

## Verified Status

- Canonical graph exported by Member 3 (`4995afc`) from Member 2's Echo plan contains `metadata["requirements_baseline"]` with exact 2 keys `{"baseline_id", "baseline_digest"}` (`bl-cfcce7d439f725a5` / `cfcce7d439f725a5a315a03369d4c3814c0ba5f8892450b7f4fa3f1afebf9959`), matching Member 6 `consumer_adapter._baseline(graph)`.
- **Remaining Blocker:** As documented in `docs/MEMBER6_IMPLEMENTATION.md`, production `RequirementsSource.get_original_requirements` (Member 1/2), `WorkflowExecutor` (Member 4), and `RecoveryVerification` (Member 5) runtime bindings remain pending.

## Required Next Actions for Member 6

1. Wire `RequirementsSource.get_original_requirements(workflow_id, revision_id)` to Member 1's authoritative scoped lookup once published.
2. Ensure repair candidates always retain identical `metadata.requirements_baseline`, original `REQ-*`, and original `AC*` criteria without regenerating or mutating the baseline.

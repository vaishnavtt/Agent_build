"""Offline review of a recovery composition before any production mounting."""

from inspect import getattr_static

from app.services.repair.integration import Availability, Dependency, RepairBindings, RepairService


def production_composition_blockers(bindings: RepairBindings) -> tuple[str, ...]:
    """Check explicit availability and separate adapter slots without calling any provider."""
    readiness = RepairService(bindings).readiness()
    blockers = [
        dependency.value
        for dependency, status in readiness.dependencies.items()
        if status is not Availability.AVAILABLE
        or (
            dependency is not Dependency.RECOVERY_RUNTIME
            and bindings.availability.get(dependency) is not Availability.AVAILABLE
        )
    ]
    # Check provider shape without executing descriptors or contacting a provider.
    # Structural policy and history need their own adapters even when a legacy
    # combined verifier satisfies runtime readiness.
    for key, adapter, methods in (
        (Dependency.AUTHORIZATION.value, bindings.access, ("allows",)),
        (Dependency.FAILURE_EVIDENCE.value, bindings.failures, ("get_failure",)),
        (Dependency.SNAPSHOT.value, bindings.snapshots, ("save_snapshot",)),
        (Dependency.REPLACEMENT.value, bindings.replacements, ("get_replacement",)),
        (Dependency.ORIGINAL_REQUIREMENTS.value, bindings.requirements, ("get_original_requirements",)),
        (Dependency.ATTEMPT_RESERVATION.value, bindings.attempts, ("begin", "reserve", "finish")),
        (Dependency.CANDIDATE_EXECUTION.value, bindings.verifier, ("verify",)),
        (Dependency.REGRESSION_VERIFICATION.value, bindings.verifier, ("get_baseline", "verify")),
        (Dependency.REVISION_LIFECYCLE.value, bindings.lifecycle,
         ("promote_candidate", "find_last_working_snapshot", "restore_snapshot")),
        (Dependency.REPAIR_RECORDING.value, bindings.recorder, ("record_attempt", "record_outcome")),
        ("graph_authority", bindings.graph_authority, ("permit", "working_snapshot")),
        ("structural_validator", bindings.structural, ("check", "inspect_candidate")),
        ("history_reader", bindings.history, ("read",)),
    ):
        if key not in blockers and any(not callable(getattr_static(adapter, method, None)) for method in methods):
            blockers.append(key)
    return tuple(blockers)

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
    # Runtime readiness supports older combined verification fixtures. A production
    # review must separately identify graph policy, structural validation and history.
    for key, adapter, methods in (
        ("graph_authority", bindings.graph_authority, ("permit", "working_snapshot")),
        ("structural_validator", bindings.structural, ("check", "inspect_candidate")),
        ("history_reader", bindings.history, ("read",)),
    ):
        if any(not callable(getattr_static(adapter, method, None)) for method in methods):
            blockers.append(key)
    return tuple(blockers)

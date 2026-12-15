"""Offline review of a recovery composition before any production mounting."""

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
    for key, adapter in (
        ("graph_authority", bindings.graph_authority),
        ("structural_validator", bindings.structural),
        ("history_reader", bindings.history),
    ):
        if adapter is None:
            blockers.append(key)
    return tuple(blockers)

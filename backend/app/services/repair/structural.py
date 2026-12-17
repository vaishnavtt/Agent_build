"""Member 6 bridge to Member 5's published, in-process WorkflowValidator."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Protocol

from app.schemas.repair import VerificationStatus
from app.services.repair.graph_policy import fingerprint, read_graph
from app.services.repair.service import WorkflowSnapshot


class ValidationReport(Protocol):
    workflow_id: str | None
    is_valid: bool
    total_nodes: int
    total_connections: int
    errors: list


class PublishedValidator(Protocol):
    def validate(
        self, nodes: Sequence[Mapping[str, Any]], edges: Sequence[Mapping[str, Any]], workflow_id: str,
    ) -> ValidationReport: ...


def _read_only_json(value: Any) -> Any:
    """Preserve JSON values and array order without exposing mutable containers."""
    if isinstance(value, dict):
        return MappingProxyType({key: _read_only_json(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_read_only_json(item) for item in value)
    return value


@dataclass(frozen=True)
class StructuralCandidateIdentity:
    workflow_id: str
    revision_id: str
    graph_digest: str


@dataclass(frozen=True)
class StructuralEvidence:
    candidate: StructuralCandidateIdentity
    status: VerificationStatus
    node_count: int
    connection_count: int
    error_codes: tuple[str, ...]


class Member5StructuralValidation:
    def __init__(self, validator: PublishedValidator):
        self.validator = validator

    def _validate(self, graph: dict, workflow_id: str) -> tuple[VerificationStatus, ValidationReport | None]:
        try:
            nodes, edges = graph["nodes"], graph["edges"]
            if not isinstance(nodes, list) or not isinstance(edges, list):
                return VerificationStatus.NOT_RUN, None
            # Bind the report to the candidate by preventing changes even during validation.
            report = self.validator.validate(
                nodes=_read_only_json(nodes), edges=_read_only_json(edges), workflow_id=workflow_id,
            )
            if (report.workflow_id != workflow_id
                    or (report.total_nodes, report.total_connections) != (len(nodes), len(edges))
                    or type(report.is_valid) is not bool or not isinstance(report.errors, list)
                    or report.is_valid == bool(report.errors)):
                return VerificationStatus.NOT_RUN, None
            status = VerificationStatus.PASSED if report.is_valid else VerificationStatus.FAILED
            return status, report
        except Exception:
            return VerificationStatus.NOT_RUN, None

    def check(self, candidate: WorkflowSnapshot) -> VerificationStatus:
        try:
            graph = read_graph(candidate)
        except (AttributeError, TypeError, ValueError, RecursionError):
            return VerificationStatus.NOT_RUN
        status, _ = self._validate(graph, candidate.workflow_id)
        return status

    def inspect_candidate(
        self, candidate: WorkflowSnapshot, *, expected: StructuralCandidateIdentity
    ) -> StructuralEvidence | None:
        """Give local structural evidence for exactly the expected candidate.

        The caller supplies the expected identity. This method establishes
        graph consistency, not storage authority or execution evidence.
        """
        try:
            graph = read_graph(candidate)
            actual = StructuralCandidateIdentity(candidate.workflow_id, candidate.revision_id, fingerprint(graph))
            if not actual.workflow_id or not actual.revision_id or actual != expected:
                return None
            status, report = self._validate(graph, candidate.workflow_id)
            if report is None:
                return None
            codes = tuple(getattr(issue, "issue_type", None) for issue in report.errors)
            if any(not isinstance(code, str) or not code for code in codes):
                return None
            return StructuralEvidence(actual, status, report.total_nodes, report.total_connections, codes)
        except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
            return None

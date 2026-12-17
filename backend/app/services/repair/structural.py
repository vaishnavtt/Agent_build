"""Member 6 bridge to Member 5's published, in-process WorkflowValidator."""

from dataclasses import dataclass
from typing import Protocol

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
    def validate(self, nodes: list, edges: list, workflow_id: str) -> ValidationReport: ...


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

    def _validate(self, graph: dict, workflow_id: str) -> tuple[VerificationStatus, ValidationReport]:
        nodes, edges = graph["nodes"], graph["edges"]
        counts = len(nodes), len(edges)
        digest = fingerprint(graph)
        report = self.validator.validate(nodes=nodes, edges=edges, workflow_id=workflow_id)
        if (fingerprint(graph) != digest or report.workflow_id != workflow_id
                or (report.total_nodes, report.total_connections) != counts
                or type(report.is_valid) is not bool or not isinstance(report.errors, list)
                or report.is_valid == bool(report.errors)):
            return VerificationStatus.NOT_RUN, report
        status = VerificationStatus.PASSED if report.is_valid else VerificationStatus.FAILED
        return status, report

    def check(self, candidate: WorkflowSnapshot) -> VerificationStatus:
        status, _ = self._validate(read_graph(candidate), candidate.workflow_id)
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
            if not isinstance(graph, dict) or not all(
                isinstance(graph.get(key), list) for key in ("nodes", "edges")
            ):
                return None
            actual = StructuralCandidateIdentity(candidate.workflow_id, candidate.revision_id, fingerprint(graph))
            if not actual.workflow_id or not actual.revision_id or actual != expected:
                return None
            status, report = self._validate(graph, candidate.workflow_id)
            if status == VerificationStatus.NOT_RUN:
                return None
            codes = tuple(getattr(issue, "issue_type", None) for issue in report.errors)
            if any(not isinstance(code, str) or not code for code in codes):
                return None
        except (AttributeError, KeyError, TypeError, ValueError):
            return None
        return StructuralEvidence(actual, status, report.total_nodes, report.total_connections, codes)

"""Consumer for M4's isolated candidate runner. This module grants no execution authority."""

from collections.abc import Awaitable, Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Protocol

from app.services.member4_execution_adapter import HostPrincipal, _input_digest
from app.services.repair.consumer_adapter import _baseline
from app.services.repair.graph_policy import fingerprint, read_graph
from app.services.repair.recovery_contracts import RecoveryScope
from app.services.repair.service import WorkflowSnapshot
from app.services.repair.structural import StructuralCandidateIdentity


@dataclass(frozen=True)
class CandidateRegistration:
    scope: RecoveryScope
    subject_id: str
    original: WorkflowSnapshot
    original_graph_digest: str
    candidate: StructuralCandidateIdentity
    requirements_reference: tuple[str, str]


class AuthorizedCandidateReader(Protocol):
    """Host read enforcing workflow ownership and current recovery eligibility."""

    def __call__(
        self, principal: HostPrincipal, scope: RecoveryScope, candidate_revision_id: str,
    ) -> CandidateRegistration | None: ...


class IsolatedResult(Protocol):
    run_id: str
    workflow_id: str
    candidate_revision_id: str
    status: str
    input_digest: str


class IsolatedRunner(Protocol):
    def __call__(
        self, *, principal: HostPrincipal, workflow_id: str, candidate_revision_id: str,
        graph: Mapping[str, Any], inputs: Mapping[str, Any], expected_graph_digest: str,
        registered_subject_id: str,
    ) -> Awaitable[IsolatedResult]: ...


class IsolatedCandidateConsumer:
    """Use an authorized registration and the actual M4 side-effect policy before dispatch."""

    def __init__(
        self, read_registration: AuthorizedCandidateReader,
        side_effect_gate: Callable[[Mapping[str, Any]], None], runner: IsolatedRunner,
    ) -> None:
        self._read_registration = read_registration
        self._side_effect_gate = side_effect_gate
        self._runner = runner

    async def execute(
        self, principal: HostPrincipal, scope: RecoveryScope, candidate: WorkflowSnapshot,
        inputs: Mapping[str, Any],
    ) -> IsolatedResult:
        subject = principal.principal_id
        if principal.is_authenticated is not True or not subject or subject != subject.strip():
            raise PermissionError("Verified principal required.")
        registration = self._read_registration(principal, scope, candidate.revision_id)
        if registration is None or registration.scope != scope or registration.subject_id != subject:
            raise PermissionError("Authorized candidate registration required.")
        original = registration.original
        if ((original.workflow_id, original.revision_id) != (scope.workflow_id, scope.workflow_revision_id)
                or candidate.workflow_id != scope.workflow_id or candidate.revision_id == original.revision_id):
            raise ValueError("Candidate revision is outside the recovery scope.")

        original_graph = read_graph(original)
        graph = read_graph(candidate)
        identity = StructuralCandidateIdentity(candidate.workflow_id, candidate.revision_id, fingerprint(graph))
        baseline = _baseline(original_graph)
        if (registration.candidate != identity or registration.original_graph_digest != fingerprint(original_graph)
                or baseline is None or baseline != registration.requirements_reference or _baseline(graph) != baseline):
            raise ValueError("Candidate graph or original requirements do not match registration.")

        self._side_effect_gate(graph)
        run_inputs = deepcopy(dict(inputs))
        input_digest = _input_digest(run_inputs)
        result = await self._runner(
            principal=principal, workflow_id=candidate.workflow_id, candidate_revision_id=candidate.revision_id,
            graph=graph, inputs=run_inputs, expected_graph_digest=identity.graph_digest, registered_subject_id=subject,
        )
        if ((result.workflow_id, result.candidate_revision_id) != (candidate.workflow_id, candidate.revision_id)
                or not result.run_id or result.run_id != result.run_id.strip()
                or result.run_id == scope.execution_run_id
                or result.input_digest != input_digest or result.status not in {"SUCCESS", "FAILED"}):
            raise ValueError("Isolated runner returned mismatched terminal evidence.")
        return result

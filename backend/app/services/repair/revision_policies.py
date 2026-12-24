"""Request-scoped policies over authoritative, immutable workflow revisions."""

from collections.abc import Callable, Mapping
from copy import deepcopy
from types import MappingProxyType

from fastapi import HTTPException
from pydantic import TypeAdapter
from sqlalchemy.exc import SQLAlchemyError

from app.core.security import PERM_RECOVERY_WRITE, VerifiedPrincipal
from app.schemas.repair import FailureInformation, VerificationStatus
from app.services.member4_candidate_execution import assert_candidate_side_effect_safe
from app.services.repair.consumer_adapter import _baseline
from app.services.repair.diagnosis import ConfigurationFieldDefinition
from app.services.repair.graph_policy import GRAPH_OPERATIONS, GraphPermit, canonical, fingerprint
from app.services.repair.planning import (
    ConfigurationLayout, FieldPurpose, RepairTarget, ReplacementProvenance,
    ReplacementSource, ScalarFieldPolicy, TrustedReplacement, _configuration,
)
from app.services.repair.recovery_contracts import RecoveryScope
from app.services.repair.service import WorkflowSnapshot
from app.services.repair.structural import Member5StructuralValidation
from app.services.validation import WorkflowValidator
from app.services.workflow.components import OutputNodeConfig
from app.services.workflow_service import WorkflowService


# This is a repair allowlist. The component schema still defines valid values.
_OUTPUT_FORMAT = ScalarFieldPolicy(
    ConfigurationFieldDefinition("outputFormat", required=True, allow_automatic_repair=True),
    "member3-named-handles-v1",
    ConfigurationLayout.NODE_CONFIG,
    FieldPurpose.DATA,
    TypeAdapter(OutputNodeConfig.model_fields["outputFormat"].annotation),
)
SCALAR_POLICIES: Mapping[str, tuple[ScalarFieldPolicy, ...]] = MappingProxyType({"Output": (_OUTPUT_FORMAT,)})
_PUBLIC_OUTPUT_FORMATS = frozenset({"markdown", "json", "raw_text"})

# Both callbacks belong to the host. Neither graph metadata nor the request
# supplies a baseline binding or approves a graph operation.
BaselineBindingReader = Callable[[VerifiedPrincipal, str, str], tuple[str, str] | None]
GraphPermitReader = Callable[[VerifiedPrincipal, FailureInformation, str], GraphPermit | None]
_READ_ERRORS = (HTTPException, SQLAlchemyError, PermissionError, TypeError, ValueError, KeyError, AttributeError)


class RevisionRepairPolicies:
    """Read repair inputs; never write, dispatch or authorize promotion."""

    def __init__(
        self,
        workflows: WorkflowService,
        principal: VerifiedPrincipal,
        scope: RecoveryScope,
        *,
        read_baseline_binding: BaselineBindingReader,
        read_graph_permit: GraphPermitReader | None = None,
    ) -> None:
        self._workflows = workflows
        self._principal = principal
        self._scope = scope
        self._read_baseline_binding = read_baseline_binding
        self._read_graph_permit = read_graph_permit
        self._issued_permit: GraphPermit | None = None
        self._structural = Member5StructuralValidation(WorkflowValidator())

    def _revisions(self):
        principal, scope = self._principal, self._scope
        if principal.is_authenticated is not True or not principal.has_permission(PERM_RECOVERY_WRITE):
            return None
        workflow = self._workflows.authorize_workflow(scope.workflow_id, principal)
        if workflow.active_revision_id != scope.workflow_revision_id:
            return None
        original = self._workflows.get_authorized_revision(
            scope.workflow_id, scope.workflow_revision_id, principal, require_graph_digest=True,
        )
        latest = self._workflows.get_last_working_revision(scope.workflow_id)
        if latest is None or latest.id == original.id:
            return None
        prior = self._workflows.get_authorized_revision(
            scope.workflow_id, latest.id, principal, require_graph_digest=True,
        )
        if (
            original.is_candidate or original.is_active is not True
            or prior.is_candidate or prior.is_active or prior.is_verified is not True
            or prior.revision_number >= original.revision_number
        ):
            return None
        baseline = _baseline(original.snapshot)
        if baseline is None:
            return None
        reference = dict(zip(("baseline_id", "baseline_digest"), baseline))
        for revision in (original, prior):
            if (
                fingerprint(revision.snapshot) != revision.graph_digest
                or _baseline(revision.snapshot) != baseline
                or revision.requirements_baseline != reference
                or self._read_baseline_binding(principal, scope.workflow_id, revision.id) != baseline
            ):
                return None
        return original, prior

    def get_replacement(self, target: RepairTarget) -> TrustedReplacement | None:
        policy = _OUTPUT_FORMAT
        if (
            (target.workflow_id, target.workflow_revision_id) != (
                self._scope.workflow_id, self._scope.workflow_revision_id,
            )
            or (target.node_type, target.field_name, target.schema_id, target.layout)
            != ("Output", policy.definition.name, policy.schema_id, policy.layout)
        ):
            return None
        try:
            revisions = self._revisions()
            if revisions is None:
                return None
            original, prior = revisions
            candidate = deepcopy(original.snapshot)
            assert_candidate_side_effect_safe(candidate)
            if candidate.get("configuration", {}).get("autoRepairEnabled", True) is not True:
                return None
            if not all(
                isinstance(edge.get(handle), str) and edge[handle].strip()
                for edge in candidate["edges"] for handle in ("sourceHandle", "targetHandle")
            ):
                return None
            current_node = _unique_node(candidate, target.node_id)
            previous_node = _unique_node(prior.snapshot, target.node_id)
            current = _configuration(current_node, target)
            previous = _configuration(previous_node, target)
            value = policy.value_schema.validate_python(previous.get(target.field_name), strict=True)
            if value not in _PUBLIC_OUTPUT_FORMATS or not policy.definition.is_missing(current.get(target.field_name)):
                return None
            current[target.field_name] = value
            if canonical(candidate) != canonical(prior.snapshot):
                return None
            working = WorkflowSnapshot(target.workflow_id, prior.id, canonical(candidate))
            if self._structural.check(working) is not VerificationStatus.PASSED:
                return None
            return TrustedReplacement(
                value, ReplacementProvenance(target, prior.id, ReplacementSource.LAST_KNOWN_WORKING_REVISION),
            )
        except _READ_ERRORS:
            return None

    def permit(self, failure: FailureInformation, edge_id: str) -> GraphPermit | None:
        self._issued_permit = None
        if self._read_graph_permit is None or (
            failure.workflow_id, failure.workflow_revision_id, failure.execution_run_id
        ) != (self._scope.workflow_id, self._scope.workflow_revision_id, self._scope.execution_run_id):
            return None
        try:
            revisions = self._revisions()
            if revisions is None:
                return None
            permit = self._read_graph_permit(self._principal, failure, edge_id)
            if not isinstance(permit, GraphPermit):
                return None
            permit = GraphPermit.model_validate(permit.model_dump())
            original, prior = revisions
            if (
                (permit.workflow_id, permit.workflow_revision_id, permit.execution_run_id,
                 permit.failed_node_id, permit.error_code, permit.edge_id)
                != (failure.workflow_id, failure.workflow_revision_id, failure.execution_run_id,
                    failure.failed_node_id, failure.error_code, edge_id)
                or permit.operation != GRAPH_OPERATIONS.get(failure.error_code)
                or (permit.fingerprint, permit.source_revision_id) != (original.graph_digest, prior.id)
            ):
                return None
            self._issued_permit = permit
            return permit
        except _READ_ERRORS:
            return None

    def working_snapshot(self, permit: GraphPermit) -> WorkflowSnapshot | None:
        if self._issued_permit is None or permit != self._issued_permit:
            return None
        try:
            revisions = self._revisions()
            if revisions is None:
                return None
            original, prior = revisions
            if (permit.fingerprint, permit.source_revision_id) != (original.graph_digest, prior.id):
                return None
            assert_candidate_side_effect_safe(prior.snapshot)
            snapshot = WorkflowSnapshot(prior.workflow_id, prior.id, canonical(prior.snapshot))
            return snapshot if self._structural.check(snapshot) is VerificationStatus.PASSED else None
        except _READ_ERRORS:
            return None


def _unique_node(graph: dict, node_id: str) -> dict:
    node, = (node for node in graph["nodes"] if node["id"] == node_id)
    return node

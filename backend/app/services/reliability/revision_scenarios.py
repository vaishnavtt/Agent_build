"""Read-only revision-scoped scenario enumeration; no provider is configured here.

The definition reader is an integration boundary. Its scoped completeness
attestation must be backed by an accepted authoritative provider; fixture
attestations and validation of returned items do not establish authority.
"""

from dataclasses import dataclass
from typing import Protocol

from pydantic import ValidationError

from app.schemas.testing import TestCaseSchema
from app.services.member4_execution_adapter import ExecutionIntegrationError, HostPrincipal, Member4AuthorizedExecutionAdapter, _input_digest
from app.services.repair.receipt_verification import ImmutableTestDefinition
from app.services.repair.recovery_contracts import BaselineTest
from app.services.testing.definition_digest import compute_test_definition_digest
from app.services.testing.registered_case_registry import _valid_identifier


class AuthorizedRevisionBaselineReader(Protocol):
    def read_revision_baseline(self, principal: HostPrincipal, *, workflow_id: str,
            workflow_revision_id: str) -> tuple[str, str] | None: ...


class RegisteredDefinitionReader(Protocol):
    def read_registered_definitions(self, principal: HostPrincipal, *, workflow_id: str,
            workflow_revision_id: str, baseline_id: str, baseline_digest: str
            ) -> "RevisionDefinitionInventory | None": ...


@dataclass(frozen=True)
class RevisionDefinitionInventory:
    """Provider attestation of a complete, revision-bound definition inventory."""
    subject_id: str
    workflow_id: str
    workflow_revision_id: str
    baseline_id: str
    baseline_digest: str
    definitions: tuple[ImmutableTestDefinition, ...]
    complete: bool


class ScenarioInventoryIncomplete(ValueError):
    """The reader explicitly withheld completeness."""


class ScenarioEvidenceInvalid(ValueError):
    """The reader returned malformed or contradictory enumeration data."""


@dataclass(frozen=True)
class RevisionScenarios:
    baseline_id: str
    baseline_digest: str
    definitions: tuple[ImmutableTestDefinition, ...]


class RevisionScenarioService:
    def __init__(self, baselines: AuthorizedRevisionBaselineReader, definitions: RegisteredDefinitionReader):
        self._baselines = baselines
        self._definitions = definitions

    def scenarios(self, principal: HostPrincipal, *, workflow_id: str,
                  workflow_revision_id: str) -> RevisionScenarios | None:
        subject = getattr(principal, "principal_id", None)
        if (getattr(principal, "is_authenticated", False) is not True
                or not isinstance(subject, str) or not subject or subject != subject.strip()
                or not _valid_identifier(workflow_id) or not _valid_identifier(workflow_revision_id)
                or not callable(getattr(self._baselines, "read_revision_baseline", None))
                or not callable(getattr(self._definitions, "read_registered_definitions", None))):
            return None
        try:
            pair = self._baselines.read_revision_baseline(
                principal, workflow_id=workflow_id, workflow_revision_id=workflow_revision_id)
        except PermissionError:
            raise
        except (OSError, RuntimeError):
            return None
        if pair is None:
            return None
        if (type(pair) is not tuple or len(pair) != 2 or not _valid_identifier(pair[0])
                or not Member4AuthorizedExecutionAdapter._valid_digest(pair[1])):
            raise ScenarioEvidenceInvalid("Invalid revision baseline binding")
        try:
            inventory = self._definitions.read_registered_definitions(
                principal, workflow_id=workflow_id, workflow_revision_id=workflow_revision_id,
                baseline_id=pair[0], baseline_digest=pair[1])
        except PermissionError:
            raise
        except (OSError, RuntimeError):
            return None
        if inventory is None:
            return None
        if (type(inventory) is not RevisionDefinitionInventory
                or (inventory.subject_id, inventory.workflow_id, inventory.workflow_revision_id,
                    inventory.baseline_id, inventory.baseline_digest)
                != (subject, workflow_id, workflow_revision_id, pair[0], pair[1])
                or type(inventory.complete) is not bool or type(inventory.definitions) is not tuple):
            raise ScenarioEvidenceInvalid("Invalid revision definition inventory")
        if not inventory.complete:
            raise ScenarioInventoryIncomplete("Revision definition inventory is incomplete")
        definitions = inventory.definitions
        ids = set()
        validated = []
        for definition in definitions:
            if (not isinstance(definition, ImmutableTestDefinition)
                    or not isinstance(definition.reference, BaselineTest)
                    or not isinstance(definition.case, TestCaseSchema)):
                raise ScenarioEvidenceInvalid("Invalid registered definition")
            ref = definition.reference
            if (not _valid_identifier(getattr(ref, "test_id", None))
                    or not _valid_identifier(getattr(ref, "definition_revision_id", None))
                    or not Member4AuthorizedExecutionAdapter._valid_digest(definition.digest)):
                raise ScenarioEvidenceInvalid("Invalid registered definition identity")
            try:
                case = TestCaseSchema.model_validate(definition.case.model_dump())
                if (case.status != "NOT_RUN" or case.test_case_id != ref.test_id or case.test_case_id in ids
                        or compute_test_definition_digest(case) != definition.digest):
                    raise ScenarioEvidenceInvalid("Invalid registered definition content")
                _input_digest(case.sample_input)
            except ScenarioEvidenceInvalid:
                raise
            except (ValidationError, ExecutionIntegrationError, AttributeError, TypeError, ValueError) as exc:
                raise ScenarioEvidenceInvalid("Invalid registered definition data") from exc
            ids.add(case.test_case_id)
            validated.append(ImmutableTestDefinition(ref, definition.digest, case))
        return RevisionScenarios(pair[0], pair[1], tuple(validated))

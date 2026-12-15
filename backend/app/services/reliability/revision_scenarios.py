"""Revision-bound registered definition consumption; no production provider is mounted."""
from dataclasses import dataclass
from typing import Protocol

from app.schemas.testing import TestCaseSchema
from app.services.member4_execution_adapter import HostPrincipal, Member4AuthorizedExecutionAdapter, _input_digest
from app.services.repair.receipt_verification import ImmutableTestDefinition
from app.services.testing.definition_digest import compute_test_definition_digest


class AuthorizedRevisionBaselineReader(Protocol):
    """Return only the authorized immutable revision binding for the verified subject."""
    def read_revision_baseline(self, principal: HostPrincipal, *, workflow_id: str,
            workflow_revision_id: str) -> tuple[str, str] | None: ...


class RegisteredDefinitionReader(Protocol):
    """Independently authorize the exact subject, revision and baseline association."""
    def read_registered_definitions(self, principal: HostPrincipal, *, workflow_id: str,
            workflow_revision_id: str, baseline_id: str, baseline_digest: str
            ) -> tuple[ImmutableTestDefinition, ...] | None: ...


@dataclass(frozen=True)
class RevisionScenarios:
    baseline_id: str
    baseline_digest: str
    definitions: tuple[ImmutableTestDefinition, ...]


class RevisionScenarioService:
    def __init__(self, baselines: AuthorizedRevisionBaselineReader, definitions: RegisteredDefinitionReader):
        self._baselines = baselines
        self._definitions = definitions

    def scenarios(self, principal: HostPrincipal, *, workflow_id: str, workflow_revision_id: str
                  ) -> RevisionScenarios | None:
        try:
            subject = getattr(principal, "principal_id", None)
            if (getattr(principal, "is_authenticated", False) is not True or not isinstance(subject, str)
                    or not subject or subject != subject.strip()):
                return None
            pair = self._baselines.read_revision_baseline(principal, workflow_id=workflow_id,
                                                          workflow_revision_id=workflow_revision_id)
            if (type(pair) is not tuple or len(pair) != 2 or not isinstance(pair[0], str)
                    or not pair[0] or pair[0] != pair[0].strip()
                    or not Member4AuthorizedExecutionAdapter._valid_digest(pair[1])):
                return None
            definitions = self._definitions.read_registered_definitions(principal, workflow_id=workflow_id,
                workflow_revision_id=workflow_revision_id, baseline_id=pair[0], baseline_digest=pair[1])
            if type(definitions) is not tuple:
                return None
            ids = set()
            revisions = set()
            validated = []
            for definition in definitions:
                if type(definition) is not ImmutableTestDefinition:
                    return None
                reference = definition.reference
                case = TestCaseSchema.model_validate(definition.case.model_dump())
                revision = reference.definition_revision_id
                if (case.status != "NOT_RUN" or reference.test_id != case.test_case_id or case.test_case_id in ids
                        or (case.test_case_id, revision) in revisions
                        or not isinstance(revision, str) or not revision or revision != revision.strip()
                        or not Member4AuthorizedExecutionAdapter._valid_digest(definition.digest)
                        or compute_test_definition_digest(case) != definition.digest):
                    return None
                _input_digest(case.sample_input)
                ids.add(case.test_case_id)
                revisions.add((case.test_case_id, revision))
                validated.append(ImmutableTestDefinition(reference, definition.digest, case))
            return RevisionScenarios(pair[0], pair[1], tuple(validated))
        except (AttributeError, KeyError, TypeError, ValueError, RuntimeError, PermissionError):
            return None

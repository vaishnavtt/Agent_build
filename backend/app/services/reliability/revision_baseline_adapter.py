"""Compose existing authorized revision and baseline reads for M5 enumeration.

Dependencies are supplied by the host; this module creates no store, database
session or application binding. A revision without matching committed binding
and owner-authorized baseline readback remains unavailable.
"""

from collections.abc import Mapping

from sqlalchemy.exc import SQLAlchemyError

from app.services.member4_execution_adapter import Member4AuthorizedExecutionAdapter
from app.services.testing.registered_case_registry import _valid_identifier


class RevisionBaselineAdapter:
    """Adapt M4's revision reader and M1's baseline service without mounting them."""

    def __init__(self, revisions, baselines) -> None:
        self._revisions = revisions
        self._baselines = baselines

    def read_revision_baseline(self, principal, *, workflow_id: str,
                               workflow_revision_id: str) -> tuple[str, str] | None:
        subject = getattr(principal, "principal_id", None)
        if (getattr(principal, "is_authenticated", False) is not True
                or not isinstance(subject, str) or not subject or subject != subject.strip()
                or not _valid_identifier(workflow_id) or not _valid_identifier(workflow_revision_id)
                or not callable(getattr(self._revisions, "get_authorized_revision", None))
                or not callable(getattr(self._baselines, "get_revision_bound_pair", None))
                or not callable(getattr(self._baselines, "authoritative_baseline_lookup", None))):
            return None
        try:
            revision = self._revisions.get_authorized_revision(principal, workflow_id, workflow_revision_id)
            if (revision is None or getattr(revision, "id", None) != workflow_revision_id
                    or getattr(revision, "workflow_id", None) != workflow_id
                    or getattr(revision, "is_candidate", None) is not False):
                return None
            pair = self._baselines.get_revision_bound_pair(workflow_id, workflow_revision_id)
            if (type(pair) is not tuple or len(pair) != 2 or not _valid_identifier(pair[0])
                    or not Member4AuthorizedExecutionAdapter._valid_digest(pair[1])):
                return None
            revision_binding = getattr(revision, "requirements_baseline", None)
            if (not isinstance(revision_binding, Mapping)
                    or revision_binding.get("baseline_id") != pair[0]
                    or revision_binding.get("baseline_digest") != pair[1]):
                return None
            baseline = self._baselines.authoritative_baseline_lookup(
                baseline_id=pair[0], baseline_digest=pair[1], principal=principal)
            if (baseline is None or getattr(baseline, "baseline_id", None) != pair[0]
                    or getattr(baseline, "baseline_digest", None) != pair[1]):
                return None
            return pair
        except PermissionError:
            raise
        except (SQLAlchemyError, OSError, RuntimeError):
            return None

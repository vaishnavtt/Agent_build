"""M1-owned durable persistence for M5 assertion results."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Optional, Sequence

from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.models.assertion_result import AssertionResultModel


@dataclass(frozen=True)
class AssertionPersistenceAcknowledgment:
    principal_id: str
    workflow_id: str
    workflow_revision_id: str
    baseline_id: str
    baseline_digest: str
    case_id: str
    definition_digest: str
    input_digest: str
    execution_id: str
    outcomes: tuple[tuple[str, bool], ...]
    accepted: bool


class M1AssertionResultStore:
    """Durable, owner-scoped M1 implementation of the M5 assertion store."""

    def __init__(self, session_factory: Optional[Callable[[], Any]] = None) -> None:
        self._session_factory = session_factory

    def _session(self):
        if self._session_factory is not None:
            return self._session_factory()
        from app.database.session import SessionLocal

        return SessionLocal()

    def persist(
        self,
        principal: Any,
        context: Any,
        execution_id: str,
        outcomes: Sequence[Sequence[Any]],
    ) -> Optional[AssertionPersistenceAcknowledgment]:
        if principal is None or not getattr(principal, "principal_id", None):
            return None
        principal_id = str(principal.principal_id)
        normalized_outcomes = tuple(
            (str(pair[0]), bool(pair[1])) for pair in (outcomes or ())
        )
        db = self._session()
        try:
            existing = (
                db.query(AssertionResultModel)
                .filter(
                    AssertionResultModel.principal_id == principal_id,
                    AssertionResultModel.execution_id == str(execution_id),
                    AssertionResultModel.case_id == str(getattr(context, "case_id")),
                    AssertionResultModel.definition_digest
                    == str(getattr(context, "definition_digest")),
                )
                .first()
            )
            if existing is not None:
                existing_outcomes = tuple(
                    (str(pair[0]), bool(pair[1]))
                    for pair in (existing.outcomes_json or [])
                )
                if existing_outcomes != normalized_outcomes:
                    return None
                if (
                    existing.workflow_id != str(getattr(context, "workflow_id"))
                    or existing.workflow_revision_id
                    != str(getattr(context, "workflow_revision_id"))
                    or existing.baseline_id != str(getattr(context, "baseline_id"))
                    or existing.baseline_digest
                    != str(getattr(context, "baseline_digest"))
                    or existing.definition_revision_id
                    != str(getattr(context, "definition_revision_id"))
                    or existing.input_digest != str(getattr(context, "input_digest"))
                    or existing.execution_id != str(execution_id)
                ):
                    return None
                return AssertionPersistenceAcknowledgment(
                    principal_id=existing.principal_id,
                    workflow_id=existing.workflow_id,
                    workflow_revision_id=existing.workflow_revision_id,
                    baseline_id=existing.baseline_id,
                    baseline_digest=existing.baseline_digest,
                    case_id=existing.case_id,
                    definition_digest=existing.definition_digest,
                    input_digest=existing.input_digest,
                    execution_id=existing.execution_id,
                    outcomes=existing_outcomes,
                    accepted=bool(existing.accepted),
                )

            row = AssertionResultModel(
                principal_id=principal_id,
                workflow_id=str(getattr(context, "workflow_id")),
                workflow_revision_id=str(getattr(context, "workflow_revision_id")),
                baseline_id=str(getattr(context, "baseline_id")),
                baseline_digest=str(getattr(context, "baseline_digest")),
                case_id=str(getattr(context, "case_id")),
                definition_digest=str(getattr(context, "definition_digest")),
                definition_revision_id=str(getattr(context, "definition_revision_id")),
                input_digest=str(getattr(context, "input_digest")),
                execution_id=str(execution_id),
                outcomes_json=[list(pair) for pair in normalized_outcomes],
                accepted=True,
            )
            db.add(row)
            db.commit()
            db.refresh(row)
            return AssertionPersistenceAcknowledgment(
                principal_id=row.principal_id,
                workflow_id=row.workflow_id,
                workflow_revision_id=row.workflow_revision_id,
                baseline_id=row.baseline_id,
                baseline_digest=row.baseline_digest,
                case_id=row.case_id,
                definition_digest=row.definition_digest,
                input_digest=row.input_digest,
                execution_id=row.execution_id,
                outcomes=normalized_outcomes,
                accepted=bool(row.accepted),
            )
        except IntegrityError:
            db.rollback()
            existing = (
                db.query(AssertionResultModel)
                .filter(
                    AssertionResultModel.principal_id == principal_id,
                    AssertionResultModel.execution_id == str(execution_id),
                    AssertionResultModel.case_id == str(getattr(context, "case_id")),
                    AssertionResultModel.definition_digest
                    == str(getattr(context, "definition_digest")),
                )
                .first()
            )
            if existing is None:
                return None
            existing_outcomes = tuple(
                (str(pair[0]), bool(pair[1]))
                for pair in (existing.outcomes_json or [])
            )
            if existing_outcomes != normalized_outcomes:
                return None
            return AssertionPersistenceAcknowledgment(
                principal_id=existing.principal_id,
                workflow_id=existing.workflow_id,
                workflow_revision_id=existing.workflow_revision_id,
                baseline_id=existing.baseline_id,
                baseline_digest=existing.baseline_digest,
                case_id=existing.case_id,
                definition_digest=existing.definition_digest,
                input_digest=existing.input_digest,
                execution_id=existing.execution_id,
                outcomes=existing_outcomes,
                accepted=bool(existing.accepted),
            )
        except SQLAlchemyError:
            db.rollback()
            return None
        finally:
            db.close()

    def read_assertion_results(
        self,
        principal: Any,
        *,
        execution_id: Optional[str] = None,
        workflow_id: Optional[str] = None,
    ) -> list[AssertionResultModel]:
        if principal is None or not getattr(principal, "principal_id", None):
            return []
        principal_id = str(principal.principal_id)
        db = self._session()
        try:
            query = db.query(AssertionResultModel).filter(
                AssertionResultModel.principal_id == principal_id
            )
            if execution_id is not None:
                query = query.filter(AssertionResultModel.execution_id == str(execution_id))
            if workflow_id is not None:
                query = query.filter(AssertionResultModel.workflow_id == str(workflow_id))
            return list(query.order_by(AssertionResultModel.created_at.asc()).all())
        finally:
            db.close()

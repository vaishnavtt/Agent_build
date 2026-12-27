"""Member 2 -> Member 1 authoritative baseline registrar adapter.

This module provides a narrow adapter that satisfies Member 2's
``AuthoritativeBaselineRegistrar`` protocol (``register(envelope)``) by
delegating to Alan's authoritative DB-backed ``RequirementBaselineService``.

It does not duplicate Alan's persistence, ownership, or digest logic.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Mapping, Optional

from fastapi import Request

from app.core.security import VerifiedPrincipal, verify_supabase_jwt
from app.schemas.requirement_analysis import BaselineReference
from app.services.baseline_payload import BaselineReferenceError, validate_baseline_reference

SessionFactory = Callable[[], Any]


def _import_requirement_baseline_service():
    try:
        module = __import__(
            "app.services.requirement_baseline_service",
            fromlist=["RequirementBaselineService"],
        )
    except ImportError as exc:
        raise ImportError(
            "Authoritative baseline registrar provider is unavailable: "
            "app.services.requirement_baseline_service.RequirementBaselineService is not published."
        ) from exc
    service_cls = getattr(module, "RequirementBaselineService", None)
    if service_cls is None:
        raise ImportError(
            "Authoritative baseline registrar provider is unavailable: "
            "RequirementBaselineService is missing."
        )
    return service_cls


def _resolve_principal(request: Any) -> Optional[VerifiedPrincipal]:
    state = getattr(request, "state", None)
    for attribute in ("verified_principal", "principal"):
        candidate = getattr(state, attribute, None)
        if isinstance(candidate, VerifiedPrincipal):
            return candidate
    if isinstance(request, VerifiedPrincipal):
        return request
    authorization = None
    headers = getattr(request, "headers", None)
    if headers is not None:
        try:
            authorization = headers.get("Authorization") or headers.get("authorization")
        except Exception:
            authorization = None
    if authorization and str(authorization).lower().startswith("bearer "):
        token = str(authorization).split(" ", 1)[1].strip()
        try:
            return verify_supabase_jwt(token)
        except Exception:
            return None
    return None


class _BoundM1AuthoritativeBaselineRegistrar:
    def __init__(
        self,
        *,
        session_factory: SessionFactory,
        principal: Optional[VerifiedPrincipal],
    ) -> None:
        self._session_factory = session_factory
        self._principal = principal

    def register(self, envelope: Dict[str, Any]) -> Optional[Any]:
        if not isinstance(envelope, Mapping):
            raise BaselineReferenceError("Baseline registration envelope must be a mapping.")
        required = (
            "original_text",
            "project_objective",
            "clarification_answers",
            "requirements",
            "acceptance_criteria",
            "edge_cases",
            "test_scenarios",
            "plan_snapshot",
        )
        missing = [key for key in required if key not in envelope]
        if missing:
            raise BaselineReferenceError(
                f"Baseline registration envelope is missing required fields: {', '.join(missing)}"
            )
        if not isinstance(envelope.get("original_text"), str) or not envelope["original_text"].strip():
            raise BaselineReferenceError("Baseline registration envelope original_text is required.")
        if not isinstance(envelope.get("project_objective"), str) or not envelope["project_objective"].strip():
            raise BaselineReferenceError("Baseline registration envelope project_objective is required.")
        for key in ("clarification_answers", "requirements", "plan_snapshot"):
            if not isinstance(envelope.get(key), Mapping):
                raise BaselineReferenceError(f"Baseline registration envelope {key} must be an object.")
        for key in ("acceptance_criteria", "edge_cases", "test_scenarios"):
            if not isinstance(envelope.get(key), list):
                raise BaselineReferenceError(f"Baseline registration envelope {key} must be a list.")

        plan_snapshot = dict(envelope["plan_snapshot"])
        validate_baseline_reference(
            {
                "baseline_id": envelope.get("baseline_id"),
                "baseline_digest": envelope.get("baseline_digest"),
            },
            strict_published_format=True,
            expected_reference={
                "baseline_id": plan_snapshot.get("baseline_id"),
                "baseline_digest": plan_snapshot.get("baseline_digest"),
            },
        )

        if self._principal is None:
            raise PermissionError("Authoritative baseline registration requires an authenticated principal.")

        service_cls = _import_requirement_baseline_service()
        db = self._session_factory()
        try:
            service = service_cls(db)
            record = service.register_baseline(
                original_text=envelope["original_text"],
                project_objective=envelope["project_objective"],
                clarification_answers=dict(envelope.get("clarification_answers") or {}),
                requirements=dict(envelope.get("requirements") or {}),
                acceptance_criteria=list(envelope.get("acceptance_criteria") or []),
                edge_cases=list(envelope.get("edge_cases") or []),
                test_scenarios=list(envelope.get("test_scenarios") or []),
                plan_snapshot=plan_snapshot,
                parent_baseline_id=envelope.get("parent_baseline_id"),
                principal=self._principal,
                trusted_service=False,
            )
            verified = validate_baseline_reference(
                {
                    "baseline_id": getattr(record, "baseline_id", None),
                    "baseline_digest": getattr(record, "baseline_digest", None),
                },
                strict_published_format=True,
                expected_reference={
                    "baseline_id": envelope.get("baseline_id"),
                    "baseline_digest": envelope.get("baseline_digest"),
                },
            )
            return BaselineReference(
                baseline_id=verified.baseline_id,
                baseline_digest=verified.baseline_digest,
            )
        finally:
            db.close()


class M1AuthoritativeBaselineRegistrar:
    """Request-bindable registrar adapter backed by Alan's DB provider."""

    def __init__(
        self,
        session_factory: Optional[SessionFactory] = None,
        *,
        principal_resolver: Optional[Callable[[Any], Optional[VerifiedPrincipal]]] = None,
    ) -> None:
        self._session_factory = session_factory
        self._principal_resolver = principal_resolver

    def _session_factory_or_default(self) -> SessionFactory:
        if self._session_factory is not None:
            return self._session_factory
        from app.database.session import SessionLocal

        return SessionLocal

    def bind_request(self, request: Request) -> _BoundM1AuthoritativeBaselineRegistrar:
        resolver = self._principal_resolver or _resolve_principal
        return _BoundM1AuthoritativeBaselineRegistrar(
            session_factory=self._session_factory_or_default(),
            principal=resolver(request),
        )


__all__ = ["M1AuthoritativeBaselineRegistrar"]

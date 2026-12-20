"""Member 3 ``AuthorizedPlanReader`` production adapter (Member 1 owned).

Satisfies the exact host contract declared in
``backend/app/api/v1/endpoints/official_generation.py``::

    class AuthorizedPlanReader(Protocol):
        def read(self, request: Request, baseline_id: str, baseline_digest: str)
            -> ExecutionPlanResponse | None

Behavior:
- Resolves the authenticated requesting principal from the request (host
  resolver, request state, or the verified Supabase bearer token). Unverified
  or absent identity raises ``PermissionError`` (endpoint maps to 403).
- Returns the immutable approved plan only when the exact
  ``(baseline_id, baseline_digest)`` pair matches the authoritative persisted
  record for that principal; unknown ids, malformed references, digest
  mismatches, tampered records, and missing plan snapshots return ``None``
  (endpoint maps to 404), never a partial or substitute plan.
- The host-level mount at ``request.app.state.authorized_plan_reader`` is
  owned by the team lead; this module only provides the adapter.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

from fastapi import Request

from app.core.security import VerifiedPrincipal, verify_supabase_jwt
from app.schemas.requirement_analysis import ExecutionPlanResponse
from app.services.requirement_baseline_service import (
    BaselineAuthorizationError,
    RequirementBaselineService,
)

SessionFactory = Callable[[], Any]


class M1AuthorizedPlanReader:
    """Database-backed implementation of Member 3's ``AuthorizedPlanReader``."""

    def __init__(
        self,
        session_factory: Optional[SessionFactory] = None,
        *,
        principal_resolver: Optional[Callable[[Any], Optional[VerifiedPrincipal]]] = None,
    ) -> None:
        self._session_factory = session_factory
        self._principal_resolver = principal_resolver

    def _session(self):
        if self._session_factory is not None:
            return self._session_factory()
        from app.database.session import SessionLocal

        return SessionLocal()

    def _resolve_principal(self, request: Any) -> Optional[VerifiedPrincipal]:
        if self._principal_resolver is not None:
            return self._principal_resolver(request)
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

    def read(
        self, request: Request, baseline_id: str, baseline_digest: str
    ) -> Optional[ExecutionPlanResponse]:
        principal = self._resolve_principal(request)
        if principal is None:
            raise PermissionError("Authorized plan readback requires an authenticated principal.")
        db = self._session()
        try:
            return RequirementBaselineService(db).read_authorized_plan_snapshot(
                baseline_id=baseline_id,
                baseline_digest=baseline_digest,
                principal=principal,
            )
        except BaselineAuthorizationError as exc:
            raise PermissionError(str(exc)) from exc
        finally:
            db.close()


__all__ = ["M1AuthorizedPlanReader"]

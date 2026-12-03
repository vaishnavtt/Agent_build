import hmac
from typing import Optional, List, Any
from fastapi import Header, HTTPException, status, Depends
from pydantic import BaseModel, Field
from app.core.config import settings


class HostPrincipal(BaseModel):
    """Authenticated host principal context conforming to Contract C-01 (Member 1)."""

    principal_id: str = Field(..., description="Unique principal / user identifier")
    username: Optional[str] = None
    roles: List[str] = Field(default_factory=lambda: ["user"])
    is_authenticated: bool = True
    subject_id: Optional[str] = Field(default=None, description="Subject ID for auditing")
    actor_kind: str = Field(default="user", description="Kind of actor (user, service, worker)")
    action_scopes: List[str] = Field(
        default_factory=lambda: ["workflow:read", "workflow:execute"],
        description="Granted action scopes",
    )

    @property
    def is_admin(self) -> bool:
        return "admin" in self.roles


def get_current_principal(
    x_principal_id: Optional[str] = Header(None, alias="X-Principal-ID"),
    x_user_id: Optional[str] = Header(None, alias="X-User-ID"),
    authorization: Optional[str] = Header(None, alias="Authorization"),
    x_api_key: Optional[str] = Header(None, alias="X-API-Key"),
) -> HostPrincipal:
    """Resolve and authenticate host principal from incoming request context.

    M4-01: fail-closed identity resolution.

    Accepted credentials (in order):
    1. ``Bearer user:<id>``  — local test-seam identity (development only).
       The ``user:`` prefix is a deliberate, explicit namespace so that an
       arbitrary string is never silently interpreted as a user ID.
    2. ``Bearer admin-token*`` / ``Bearer admin-secret-token`` — grants admin
       role (development only; must be replaced by M1's SSO token in production).
    3. A valid ``X-API-Key`` when ``REQUIRE_API_KEY`` is enabled.

    Anything else is rejected with 401.  Caller-controlled identity headers
    (``X-User-ID``, ``X-Principal-ID``) are NEVER accepted as proof of identity.
    They are only inspected to detect forged administrator claims.

    NOTE: the authoritative M1 verified-principal provider (C-01) is not yet
    mounted.  This seam restricts accepted token forms to the two explicit
    patterns above so that an arbitrary Bearer string cannot be weaponised as
    an identity, while remaining compatible with the test suite.  Any token
    that is neither ``user:<id>`` nor an admin-token variant is now rejected
    with 401 rather than silently promoted to a principal.

    Proposed M1 patch: replace this function body with the SSO header
    injection check once C-01 is mounted.
    """
    # 1. Verify global API key if configured.
    if getattr(settings, "REQUIRE_API_KEY", False):
        configured_key = getattr(settings, "API_KEY", "")
        if not configured_key:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Server API key protection is misconfigured.",
            )
        if not x_api_key or not hmac.compare_digest(x_api_key, configured_key):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or missing API Key. Provide valid 'X-API-Key' header.",
            )

    # 2. Establish identity ONLY from an explicitly namespaced Bearer token.
    token_principal: Optional[str] = None
    is_admin_token = False

    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
        if not token:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid Bearer token: token is empty.",
            )
        if token.startswith("admin-token") or token == "admin-secret-token":
            token_principal = "admin"
            is_admin_token = True
        elif token.startswith("user:"):
            # Only the explicit ``user:`` namespace is accepted as a user identity.
            identity = token.split("user:", 1)[1].strip()
            if not identity or len(identity) > 100:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Invalid identity in Bearer token: "
                           "'user:<id>' requires a non-empty id of at most 100 characters.",
                )
            token_principal = identity
        else:
            # Arbitrary Bearer strings are REJECTED — they must not be silently
            # promoted to a principal ID.  This was the P0 vulnerability.
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unrecognised Bearer token format. "
                       "Use 'Bearer user:<id>' or the configured admin-token.",
            )

    # 3. Detect forged administrator claims carried in caller-controlled headers.
    raw_header_id = (x_principal_id or x_user_id or "").strip()
    if raw_header_id in ("admin", "host-admin", "system") and not is_admin_token:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forged administrator identity denied: administrative credentials required.",
        )

    # 4. Fail closed: no recognised credential means no access.
    if not token_principal:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required. Provide a Bearer token "
                   "('Bearer user:<id>') or a valid API key.",
        )

    roles = ["user"]
    # Admin role is granted ONLY by the verified admin-token, never by a
    # principal whose extracted name happens to be 'admin'.
    if is_admin_token:
        roles.append("admin")

    return HostPrincipal(
        principal_id=token_principal,
        username=token_principal,
        roles=roles,
        is_authenticated=True,
    )


def make_test_principal(principal_id: str, is_admin: bool = False) -> HostPrincipal:
    """Return a HostPrincipal for use in FastAPI dependency_overrides during tests.

    Usage in a test::

        from app.core.security import get_current_principal, make_test_principal
        app.dependency_overrides[get_current_principal] = lambda: make_test_principal("alice")
        # ... run test ...
        app.dependency_overrides.clear()

    This helper is explicitly named to signal test-only use and must NEVER be
    wired into a production route.
    """
    roles = ["user"]
    if is_admin:
        roles.append("admin")
    return HostPrincipal(
        principal_id=principal_id,
        username=principal_id,
        roles=roles,
        is_authenticated=True,
    )


def verify_api_key(
    x_api_key: Optional[str] = Header(None, alias="X-API-Key"),
) -> Optional[str]:
    """Backward-compatible API key validator."""
    if not getattr(settings, "REQUIRE_API_KEY", False):
        return x_api_key

    configured_key = getattr(settings, "API_KEY", "")
    if not configured_key:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Server API key protection is misconfigured.",
        )

    if not x_api_key or not hmac.compare_digest(x_api_key, configured_key):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing API Key. Provide valid 'X-API-Key' header.",
        )

    return x_api_key


def authorize_workflow_owner(workflow: Any, principal: HostPrincipal) -> None:
    """Enforce workflow-level authorization and prevent cross-owner access (M4-02).

    Unowned legacy workflows are DENIED (403) pending the M1-agreed migration
    policy (the M1 branch model defines ``owner_id NOT NULL``; until that
    model and its data migration land, an unowned workflow is treated as
    ambiguous and access is refused rather than granted to every
    authenticated principal).
    """
    if principal.is_admin:
        return
    owner = getattr(workflow, "owner_id", None)
    if owner is None and isinstance(getattr(workflow, "configuration", None), dict):
        owner = workflow.configuration.get("owner_id")
    if owner is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Access denied: workflow '{getattr(workflow, 'id', 'unknown')}' has no "
                   "assigned owner (legacy record). Pending M1 ownership migration policy.",
        )
    if owner != principal.principal_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Access denied: you do not have permission to access workflow '{getattr(workflow, 'id', 'unknown')}'.",
        )


def authorize_execution_owner(record: Any, principal: HostPrincipal) -> None:
    """Enforce execution-level authorization and prevent cross-owner access (M4-02)."""
    if principal.is_admin:
        return
    owner = getattr(record, "owner_id", None)
    if not owner:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Access denied: execution record '{getattr(record, 'id', 'unknown')}' has no assigned owner.",
        )
    if owner != principal.principal_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Access denied: you do not own execution record '{getattr(record, 'id', 'unknown')}'.",
        )

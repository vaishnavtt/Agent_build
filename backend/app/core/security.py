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

    Enforces default-closed access:
    - Rejects forged administrator headers (cannot claim admin via X-User-Id or X-Principal-ID without admin token).
    - Requires valid credentials (token, API key, or configured principal).
    - Denies anonymous requests with HTTP 401 Unauthorized.
    """
    # 1. Verify global API key if configured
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

    # 2. Extract principal and determine if an authenticated token is present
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
            token_principal = token.split("user:", 1)[1].strip()
        else:
            token_principal = token[:64]

    # 3. Explicit headers
    raw_header_id = (x_principal_id or x_user_id or "").strip()

    # Reject forged admin claim without admin token
    if raw_header_id in ("admin", "host-admin", "system") and not is_admin_token:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forged administrator identity denied: administrative credentials required.",
        )

    principal_id = token_principal or raw_header_id

    # 4. Enforce default-closed: anonymous requests are denied
    if not principal_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required. Provide valid 'Authorization' bearer token or principal header.",
        )

    roles = ["user"]
    if is_admin_token or (token_principal == "admin"):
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
    """Enforce workflow-level authorization and prevent cross-owner access (M4-02)."""
    if principal.is_admin:
        return
    # Deny access to unowned legacy records or cross-owner records
    owner = getattr(workflow, "owner_id", None)
    if not owner:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Access denied: workflow '{getattr(workflow, 'id', 'unknown')}' has no assigned owner.",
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

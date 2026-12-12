"""Authentication and server-side authorization boundary for AgentForge AI.

Verifies Supabase Auth JWT access tokens (ES256 via trusted JWKS), exposes a
shared ``VerifiedPrincipal`` (aliased as ``HostPrincipal``), and enforces
server-side permissions and workflow/execution ownership.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Optional, Tuple
from urllib.parse import urlparse

import httpx
import jwt
from fastapi import Depends, Header, HTTPException, status
from jwt.algorithms import ECAlgorithm, RSAAlgorithm
from pydantic import BaseModel, Field

from app.core.config import settings

logger = logging.getLogger(__name__)

# Canonical server-side permissions
PERM_WORKFLOW_READ = "workflow:read"
PERM_WORKFLOW_WRITE = "workflow:write"
PERM_WORKFLOW_DELETE = "workflow:delete"
PERM_WORKFLOW_VALIDATE = "workflow:validate"
PERM_EXECUTION_READ = "execution:read"
PERM_EXECUTION_WRITE = "execution:write"
PERM_REVISION_READ = "revision:read"
PERM_REVISION_WRITE = "revision:write"
PERM_REVISION_PROMOTE = "revision:promote"
PERM_REVISION_RESTORE = "revision:restore"
PERM_RECOVERY_READ = "recovery:read"
PERM_RECOVERY_WRITE = "recovery:write"
PERM_ADMIN_ALL = "admin:*"

DEFAULT_USER_PERMISSIONS: FrozenSet[str] = frozenset(
    {
        PERM_WORKFLOW_READ,
        PERM_WORKFLOW_WRITE,
        PERM_WORKFLOW_DELETE,
        PERM_WORKFLOW_VALIDATE,
        PERM_EXECUTION_READ,
        PERM_EXECUTION_WRITE,
        PERM_REVISION_READ,
        PERM_REVISION_WRITE,
        PERM_REVISION_PROMOTE,
        PERM_REVISION_RESTORE,
        PERM_RECOVERY_READ,
        PERM_RECOVERY_WRITE,
    }
)

ADMIN_PERMISSIONS: FrozenSet[str] = DEFAULT_USER_PERMISSIONS | frozenset({PERM_ADMIN_ALL})

_ALLOWED_ASYMMETRIC_ALGORITHMS: FrozenSet[str] = frozenset(
    {"ES256", "ES384", "ES512", "RS256", "RS384", "RS512", "EdDSA"}
)


def derive_principal_id(issuer: str, subject: str) -> str:
    """Derive a deterministic internal principal ID from the verified (issuer, sub) pair."""
    digest = hashlib.sha256(f"{issuer}|{subject}".encode("utf-8")).hexdigest()[:40]
    return f"sb:{digest}"


class VerifiedPrincipal(BaseModel):
    """Shared verified principal context produced exclusively from verified auth."""

    principal_id: str = Field(..., description="Deterministic internal principal identifier")
    issuer: str = Field(..., description="Verified token issuer")
    subject: str = Field(..., description="Verified token subject (sub)")
    provider_role: str = Field(..., description="Verified provider role (e.g. 'authenticated')")
    roles: List[str] = Field(default_factory=lambda: ["user"])
    permissions: FrozenSet[str] = Field(default_factory=lambda: DEFAULT_USER_PERMISSIONS)
    is_service_principal: bool = False
    is_authenticated: bool = True

    @property
    def external_identity(self) -> Tuple[str, str]:
        """Return the canonical verified (issuer, subject) pair."""
        return (self.issuer, self.subject)

    @property
    def is_admin(self) -> bool:
        """True only when server-side role resolution granted 'admin'."""
        return "admin" in self.roles

    def has_permission(self, permission: str) -> bool:
        """Check whether this principal holds the given server-resolved permission."""
        return PERM_ADMIN_ALL in self.permissions or permission in self.permissions


HostPrincipal = VerifiedPrincipal


@dataclass(frozen=True)
class SupabaseAuthConfig:
    """Validated Supabase JWT verification configuration."""

    issuer: str
    jwks_url: str
    audience: str
    algorithm: str
    cache_ttl_seconds: int
    timeout_seconds: float


def _is_valid_http_url(value: str) -> bool:
    parsed = urlparse(value)
    return parsed.scheme in ("https", "http") and bool(parsed.netloc)


def get_supabase_auth_config() -> SupabaseAuthConfig:
    """Load and validate Supabase auth configuration; fail closed if missing/invalid."""
    base_url = (settings.SUPABASE_URL or "").strip().rstrip("/")
    issuer = (settings.SUPABASE_JWT_ISSUER or "").strip().rstrip("/")
    jwks_url = (settings.SUPABASE_JWKS_URL or "").strip()
    audience = (settings.SUPABASE_JWT_AUDIENCE or "").strip()
    algorithm = (settings.SUPABASE_JWT_ALGORITHM or "").strip()

    if not issuer and base_url:
        issuer = f"{base_url}/auth/v1"
    if not jwks_url and base_url:
        jwks_url = f"{base_url}/auth/v1/.well-known/jwks.json"

    if (
        not issuer
        or not jwks_url
        or not audience
        or not _is_valid_http_url(issuer)
        or not _is_valid_http_url(jwks_url)
        or algorithm not in _ALLOWED_ASYMMETRIC_ALGORITHMS
    ):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service is not configured.",
        )

    return SupabaseAuthConfig(
        issuer=issuer,
        jwks_url=jwks_url,
        audience=audience,
        algorithm=algorithm,
        cache_ttl_seconds=max(1, int(settings.SUPABASE_JWKS_CACHE_TTL_SECONDS)),
        timeout_seconds=max(0.5, float(settings.SUPABASE_JWKS_TIMEOUT_SECONDS)),
    )


def _jwk_to_public_key(jwk_dict: Dict[str, Any]) -> Any:
    kty = jwk_dict.get("kty")
    jwk_json = json.dumps(jwk_dict)
    if kty == "EC":
        return ECAlgorithm.from_jwk(jwk_json)
    if kty == "RSA":
        return RSAAlgorithm.from_jwk(jwk_json)
    raise ValueError(f"Unsupported JWK key type: {kty}")


class JWKSCache:
    """Thread-safe JWKS cache with timeout and safe single-refresh on key rotation."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._keys_by_url: Dict[str, Dict[str, Any]] = {}
        self._fetched_at_by_url: Dict[str, float] = {}

    def clear(self) -> None:
        with self._lock:
            self._keys_by_url.clear()
            self._fetched_at_by_url.clear()

    def _fetch_jwks(self, jwks_url: str, timeout_seconds: float) -> Dict[str, Any]:
        try:
            with httpx.Client(timeout=timeout_seconds) as client:
                response = client.get(jwks_url)
                response.raise_for_status()
                payload = response.json()
        except httpx.HTTPError as exc:
            logger.warning("JWKS fetch failed for configured auth endpoint: %s", type(exc).__name__)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Authentication verification keys are temporarily unavailable.",
            ) from exc
        except ValueError as exc:
            logger.warning("JWKS response was not valid JSON.")
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Authentication verification keys are temporarily unavailable.",
            ) from exc

        keys_list = payload.get("keys") if isinstance(payload, dict) else None
        if not isinstance(keys_list, list):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Authentication verification keys are invalid.",
            )

        parsed_keys: Dict[str, Any] = {}
        for jwk_dict in keys_list:
            if not isinstance(jwk_dict, dict):
                continue
            kid = jwk_dict.get("kid")
            if not isinstance(kid, str) or not kid.strip():
                continue
            try:
                parsed_keys[kid] = _jwk_to_public_key(jwk_dict)
            except Exception:
                continue
        return parsed_keys

    def get_signing_key(self, config: SupabaseAuthConfig, kid: str) -> Any:
        now = time.monotonic()
        with self._lock:
            cached = self._keys_by_url.get(config.jwks_url)
            fetched_at = self._fetched_at_by_url.get(config.jwks_url, 0.0)
            is_fresh = cached is not None and (now - fetched_at) < config.cache_ttl_seconds
            if is_fresh and kid in cached:
                return cached[kid]

        refreshed = self._fetch_jwks(config.jwks_url, config.timeout_seconds)
        with self._lock:
            self._keys_by_url[config.jwks_url] = refreshed
            self._fetched_at_by_url[config.jwks_url] = time.monotonic()

        if kid not in refreshed:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid token signing key.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return refreshed[kid]


_jwks_cache = JWKSCache()


def clear_jwks_cache() -> None:
    """Clear the module-level JWKS cache (primarily for tests)."""
    _jwks_cache.clear()


def _resolve_server_roles_and_permissions(issuer: str, subject: str) -> Tuple[List[str], FrozenSet[str]]:
    """Resolve application roles and permissions strictly server-side."""
    external_id = f"{issuer}|{subject}"
    admin_identities = {item.strip() for item in settings.AUTH_ADMIN_IDENTITIES if item and item.strip()}
    if external_id in admin_identities:
        return ["user", "admin"], ADMIN_PERMISSIONS
    return ["user"], DEFAULT_USER_PERMISSIONS


def verify_supabase_jwt(token: str, config: Optional[SupabaseAuthConfig] = None) -> VerifiedPrincipal:
    """Verify a Supabase JWT access token and return a VerifiedPrincipal."""
    auth_config = config or get_supabase_auth_config()

    try:
        header = jwt.get_unverified_header(token)
    except jwt.InvalidTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Malformed authentication token.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    alg = header.get("alg")
    kid = header.get("kid")
    if alg != auth_config.algorithm:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unsupported token signing algorithm.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not isinstance(kid, str) or not kid.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token header is missing a valid key identifier.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    signing_key = _jwks_cache.get_signing_key(auth_config, kid)

    try:
        claims = jwt.decode(
            token,
            key=signing_key,
            algorithms=[auth_config.algorithm],
            issuer=auth_config.issuer,
            audience=auth_config.audience,
            options={
                "require": ["exp", "iss", "aud", "sub"],
                "verify_signature": True,
                "verify_exp": True,
                "verify_iss": True,
                "verify_aud": True,
            },
        )
    except jwt.ExpiredSignatureError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication token has expired.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except jwt.InvalidIssuerError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token issuer.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except jwt.InvalidAudienceError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token audience.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except jwt.InvalidTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication token.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token is missing a valid subject.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    provider_role = claims.get("role")
    if provider_role != "authenticated":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Token provider role is not permitted for user access.",
        )

    roles, permissions = _resolve_server_roles_and_permissions(auth_config.issuer, subject)
    return VerifiedPrincipal(
        principal_id=derive_principal_id(auth_config.issuer, subject),
        issuer=auth_config.issuer,
        subject=subject,
        provider_role=provider_role,
        roles=roles,
        permissions=permissions,
        is_service_principal=False,
        is_authenticated=True,
    )


def get_current_principal(
    authorization: Optional[str] = Header(None, alias="Authorization"),
) -> VerifiedPrincipal:
    """FastAPI dependency that verifies the Bearer JWT and returns a VerifiedPrincipal.

    Caller-supplied identity headers (X-Principal-ID, X-User-ID, X-API-Key, etc.)
    are intentionally ignored and never trusted.
    """
    auth_config = get_supabase_auth_config()

    if not authorization or not isinstance(authorization, str):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing bearer authentication token.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authorization header format.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return verify_supabase_jwt(token.strip(), config=auth_config)


def require_permission(permission: str) -> Callable[[VerifiedPrincipal], VerifiedPrincipal]:
    """Return a FastAPI dependency enforcing a server-resolved permission."""

    def _dependency(
        principal: VerifiedPrincipal = Depends(get_current_principal),
    ) -> VerifiedPrincipal:
        if not principal.has_permission(permission):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Permission '{permission}' is required.",
            )
        return principal

    return _dependency


def create_service_principal(
    service_name: str,
    permissions: Optional[Iterable[str]] = None,
) -> VerifiedPrincipal:
    """Create an explicit trusted internal service principal for server-side jobs."""
    clean_name = service_name.strip()
    if not clean_name:
        raise ValueError("service_name must be non-empty")
    resolved_perms = frozenset(permissions) if permissions is not None else ADMIN_PERMISSIONS
    return VerifiedPrincipal(
        principal_id=f"service:{clean_name}",
        issuer="agentforge:internal",
        subject=clean_name,
        provider_role="internal_service",
        roles=["service"],
        permissions=resolved_perms,
        is_service_principal=True,
        is_authenticated=True,
    )


def authorize_workflow_owner(workflow: Any, principal: VerifiedPrincipal) -> None:
    """Ensure the verified principal owns the workflow or holds server-resolved admin/service access."""
    if principal.is_admin or principal.is_service_principal:
        return
    if not workflow.owner_id or workflow.owner_id == "default-owner" or workflow.owner_id != principal.principal_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Access denied: you do not have permission to access workflow '{workflow.id}'.",
        )


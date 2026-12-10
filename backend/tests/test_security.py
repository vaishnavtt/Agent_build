import json
import logging
import time
from typing import Any, Dict

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from jwt.algorithms import ECAlgorithm

from app.core.config import settings
from app.core.logging import SensitiveDataFilter, redact_sensitive_text
from app.core.security import (
    PERM_WORKFLOW_DELETE,
    PERM_WORKFLOW_READ,
    VerifiedPrincipal,
    clear_jwks_cache,
    create_service_principal,
    derive_principal_id,
    get_current_principal,
    require_permission,
)
from app.main import app as fastapi_app

TEST_SUPABASE_URL = "https://test-ref.supabase.co"
TEST_ISSUER = "https://test-ref.supabase.co/auth/v1"
TEST_JWKS_URL = "https://test-ref.supabase.co/auth/v1/.well-known/jwks.json"
TEST_AUDIENCE = "authenticated"


def _generate_es256_keypair(kid: str):
    private_key = ec.generate_private_key(ec.SECP256R1())
    public_jwk = json.loads(ECAlgorithm.to_jwk(private_key.public_key()))
    public_jwk["kid"] = kid
    public_jwk["use"] = "sig"
    public_jwk["alg"] = "ES256"
    return private_key, public_jwk


def _sign_jwt(
    private_key,
    *,
    kid: str = "key-1",
    sub: str | None = "user-uuid-1",
    role: str | None = "authenticated",
    iss: str = TEST_ISSUER,
    aud: str = TEST_AUDIENCE,
    exp_offset: int = 300,
    alg: str = "ES256",
) -> str:
    now = int(time.time())
    payload: Dict[str, Any] = {
        "iss": iss,
        "aud": aud,
        "iat": now,
        "exp": now + exp_offset,
    }
    if sub is not None:
        payload["sub"] = sub
    if role is not None:
        payload["role"] = role
    return jwt.encode(payload, private_key, algorithm=alg, headers={"kid": kid})


@pytest.fixture
def supabase_auth_env(monkeypatch):
    clear_jwks_cache()
    monkeypatch.setattr(settings, "SUPABASE_URL", TEST_SUPABASE_URL)
    monkeypatch.setattr(settings, "SUPABASE_JWT_ISSUER", TEST_ISSUER)
    monkeypatch.setattr(settings, "SUPABASE_JWKS_URL", TEST_JWKS_URL)
    monkeypatch.setattr(settings, "SUPABASE_JWT_AUDIENCE", TEST_AUDIENCE)
    monkeypatch.setattr(settings, "SUPABASE_JWT_ALGORITHM", "ES256")
    monkeypatch.setattr(settings, "AUTH_ADMIN_IDENTITIES", [])

    priv1, jwk1 = _generate_es256_keypair("key-1")
    priv2, jwk2 = _generate_es256_keypair("key-2")
    jwks_state = {"keys": [jwk1], "fetches": 0}

    class _MockResponse:
        def __init__(self, data):
            self._data = data

        def raise_for_status(self):
            return None

        def json(self):
            return self._data

    class _MockHttpxClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def get(self, url: str):
            assert url == TEST_JWKS_URL
            jwks_state["fetches"] += 1
            return _MockResponse({"keys": list(jwks_state["keys"])})

    monkeypatch.setattr(httpx, "Client", _MockHttpxClient)
    yield {"priv1": priv1, "jwk1": jwk1, "priv2": priv2, "jwk2": jwk2, "jwks": jwks_state}
    clear_jwks_cache()


def test_valid_es256_jwt_authenticates_and_derives_principal(raw_client, supabase_auth_env):
    token = _sign_jwt(supabase_auth_env["priv1"], sub="alice-123")
    res = raw_client.get("/api/v1/workflows", headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 200
    assert res.json() == []


def test_invalid_signature_rejected(raw_client, supabase_auth_env):
    other_priv, _ = _generate_es256_keypair("key-1")
    token = _sign_jwt(other_priv, kid="key-1")
    res = raw_client.get("/api/v1/workflows", headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 401


def test_expired_token_rejected(raw_client, supabase_auth_env):
    token = _sign_jwt(supabase_auth_env["priv1"], exp_offset=-60)
    res = raw_client.get("/api/v1/workflows", headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 401


def test_wrong_issuer_and_audience_rejected(raw_client, supabase_auth_env):
    wrong_iss = _sign_jwt(supabase_auth_env["priv1"], iss="https://evil.supabase.co/auth/v1")
    assert raw_client.get("/api/v1/workflows", headers={"Authorization": f"Bearer {wrong_iss}"}).status_code == 401

    wrong_aud = _sign_jwt(supabase_auth_env["priv1"], aud="service_role")
    assert raw_client.get("/api/v1/workflows", headers={"Authorization": f"Bearer {wrong_aud}"}).status_code == 401


def test_missing_subject_and_malformed_token_rejected(raw_client, supabase_auth_env):
    missing_sub = _sign_jwt(supabase_auth_env["priv1"], sub=None)
    assert raw_client.get("/api/v1/workflows", headers={"Authorization": f"Bearer {missing_sub}"}).status_code == 401
    assert raw_client.get("/api/v1/workflows", headers={"Authorization": "Bearer not.a.jwt"}).status_code == 401


def test_service_role_and_anon_tokens_rejected(raw_client, supabase_auth_env):
    svc_tok = _sign_jwt(supabase_auth_env["priv1"], role="service_role")
    assert raw_client.get("/api/v1/workflows", headers={"Authorization": f"Bearer {svc_tok}"}).status_code == 403

    anon_tok = _sign_jwt(supabase_auth_env["priv1"], role="anon")
    assert raw_client.get("/api/v1/workflows", headers={"Authorization": f"Bearer {anon_tok}"}).status_code == 403

    missing_role_tok = _sign_jwt(supabase_auth_env["priv1"], role=None)
    assert raw_client.get("/api/v1/workflows", headers={"Authorization": f"Bearer {missing_role_tok}"}).status_code == 403


def test_unknown_signing_key_and_jwks_rotation(raw_client, supabase_auth_env):
    # Unknown kid initially rejected
    unknown_tok = _sign_jwt(supabase_auth_env["priv2"], kid="key-2")
    assert raw_client.get("/api/v1/workflows", headers={"Authorization": f"Bearer {unknown_tok}"}).status_code == 401

    # Rotate JWKS to include key-2; unknown kid triggers refresh and succeeds
    supabase_auth_env["jwks"]["keys"] = [supabase_auth_env["jwk1"], supabase_auth_env["jwk2"]]
    res = raw_client.get("/api/v1/workflows", headers={"Authorization": f"Bearer {unknown_tok}"})
    assert res.status_code == 200
    assert supabase_auth_env["jwks"]["fetches"] >= 2


def test_missing_auth_configuration_fails_closed(raw_client, monkeypatch):
    monkeypatch.setattr(settings, "SUPABASE_URL", "")
    monkeypatch.setattr(settings, "SUPABASE_JWT_ISSUER", "")
    monkeypatch.setattr(settings, "SUPABASE_JWKS_URL", "")
    res = raw_client.get("/api/v1/workflows", headers={"Authorization": "Bearer anything"})
    assert res.status_code == 503


def test_caller_supplied_identity_headers_rejected(raw_client, supabase_auth_env):
    res = raw_client.get(
        "/api/v1/workflows",
        headers={
            "X-Principal-ID": "admin",
            "X-User-ID": "admin",
            "X-API-Key": "fake-key",
        },
    )
    assert res.status_code == 401


def test_workflow_and_execution_ownership_isolation(raw_client, supabase_auth_env):
    alice_tok = _sign_jwt(supabase_auth_env["priv1"], sub="alice")
    bob_tok = _sign_jwt(supabase_auth_env["priv1"], sub="bob")

    # Alice creates workflow (even if body attempts owner_id spoofing)
    create_res = raw_client.post(
        "/api/v1/workflows",
        json={"name": "Alice Agent", "owner_id": "bob", "nodes": [], "edges": []},
        headers={"Authorization": f"Bearer {alice_tok}", "X-Principal-ID": "bob"},
    )
    assert create_res.status_code == 201
    wf = create_res.json()
    wf_id = wf["id"]
    assert wf["owner_id"] == derive_principal_id(TEST_ISSUER, "alice")

    # Alice records execution
    exec_res = raw_client.post(
        f"/api/v1/workflows/{wf_id}/execute",
        json={"workflow_id": wf_id, "status": "completed", "input_payload": {"q": "hi"}},
        headers={"Authorization": f"Bearer {alice_tok}"},
    )
    assert exec_res.status_code == 201
    exec_id = exec_res.json()["id"]

    # Bob cannot read, update, delete, or list Alice's workflow or executions
    bob_headers = {"Authorization": f"Bearer {bob_tok}"}
    assert raw_client.get(f"/api/v1/workflows/{wf_id}", headers=bob_headers).status_code == 403
    assert raw_client.put(f"/api/v1/workflows/{wf_id}", json={"name": "Stolen"}, headers=bob_headers).status_code == 403
    assert raw_client.delete(f"/api/v1/workflows/{wf_id}", headers=bob_headers).status_code == 403
    assert raw_client.get("/api/v1/workflows", headers=bob_headers).json() == []
    assert raw_client.get(f"/api/v1/workflows/{wf_id}/executions", headers=bob_headers).status_code == 403
    assert raw_client.get(f"/api/v1/executions/{exec_id}", headers=bob_headers).status_code == 403
    assert raw_client.patch(f"/api/v1/executions/{exec_id}", json={"status": "failed"}, headers=bob_headers).status_code == 403
    assert raw_client.get("/api/v1/executions", headers=bob_headers).json() == []


def test_server_side_permissions_and_service_principal():
    limited = VerifiedPrincipal(
        principal_id="sb:limited",
        issuer=TEST_ISSUER,
        subject="limited",
        provider_role="authenticated",
        roles=["user"],
        permissions=frozenset({PERM_WORKFLOW_READ}),
    )
    dep = require_permission(PERM_WORKFLOW_DELETE)
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc_info:
        dep(principal=limited)
    assert exc_info.value.status_code == 403

    svc = create_service_principal("recovery-worker")
    assert svc.is_service_principal is True
    assert svc.has_permission(PERM_WORKFLOW_DELETE) is True


def test_sensitive_data_filter_redacts_credentials_and_tokens():
    raw_msg = "Failed connecting to postgresql://dbuser:s3cr3tPass@localhost:5432/db with Bearer eyJhbGciOiJFUzI1NiJ9.abc.xyz"
    redacted = redact_sensitive_text(raw_msg)
    assert "s3cr3tPass" not in redacted
    assert "eyJhbGciOiJFUzI1NiJ9" not in redacted
    assert "dbuser:[REDACTED]@" in redacted

    record = logging.LogRecord(
        name="test",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="Auth header %s failed for %s",
        args=("Bearer secret-token-123", "sqlite:///user:secret@host/db"),
        exc_info=None,
    )
    assert SensitiveDataFilter().filter(record) is True
    assert "secret-token-123" not in record.msg
    assert ":secret@" not in record.msg


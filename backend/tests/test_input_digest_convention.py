"""Input digest convention tests: M4-delegated SHA-256 canonical JSON digest.

On the reconciliation branch, ``compute_input_digest`` in workflow_service
delegates to M4's ``_input_digest``, which uses sorted keys, compact
separators, ``ensure_ascii=False``, ``allow_nan=False``, UTF-8, SHA-256.
These tests verify that M1's execution persistence uses that exact convention.
"""

import hashlib
import json

import pytest

from app.services.workflow_service import (
    DigestMismatchError,
    WorkflowService,
    canonical_graph_digest,
    compute_input_digest,
)
from app.services.member4_execution_adapter import _input_digest


def _reference_digest(payload):
    """Independent reimplementation of the approved shared M4/M6 convention."""
    canonical = json.dumps(
        payload if payload is not None else {},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


ENGLISH = {"workflow": "billing-run", "attempt": 2, "ok": True}
NESTED = {"b": {"z": ["e", {"k": 1}], "a": None}, "a": 3.5}


def test_compute_input_digest_delegates_to_m4():
    """M1 compute_input_digest must be bit-for-bit identical to M4 _input_digest."""
    assert compute_input_digest(ENGLISH) == _input_digest(ENGLISH)
    assert compute_input_digest(NESTED) == _input_digest(NESTED)
    assert compute_input_digest(None) == _input_digest({})


def test_compute_input_digest_matches_reference_convention():
    """The convention uses sorted keys, compact separators, ensure_ascii=False."""
    assert compute_input_digest(ENGLISH) == _reference_digest(ENGLISH)
    assert compute_input_digest(NESTED) == _reference_digest(NESTED)


def test_compute_input_digest_is_insertion_order_independent():
    first = {"z": 1, "a": {"m": ["x"], "b": 2}, "k": None}
    second = {"k": None, "a": {"b": 2, "m": ["x"]}, "z": 1}
    assert compute_input_digest(first) == compute_input_digest(second)


def test_compute_input_digest_output_is_lowercase_sha256_hex():
    value = compute_input_digest(ENGLISH)
    assert len(value) == 64
    assert value == value.lower()
    assert all(ch in "0123456789abcdef" for ch in value)


def test_canonical_graph_digest_uses_ensure_ascii_true():
    """Graph digest convention keeps ensure_ascii=True (intentionally differs from input digest)."""
    payload = {"k": "e", "nodes": [{"id": "n1"}]}
    escaped = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    assert canonical_graph_digest(payload) == hashlib.sha256(escaped.encode("utf-8")).hexdigest()


def test_claim_and_receipt_verification_use_m4_digest(client, db_session):
    """Persisted claim digests must equal the shared M4 convention."""
    wf = client.post(
        "/api/v1/workflows",
        json={"name": "Digest WF", "nodes": [{"id": "n1"}], "edges": []},
    ).json()
    wf_id = wf["id"]
    rev_id = wf["active_revision_id"]

    payload = {"greeting": "hello", "num": 42}
    claim = client.post(
        f"/api/v1/workflows/{wf_id}/executions/claim",
        json={
            "idempotency_key": "digest-convention-key",
            "revision_id": rev_id,
            "input_payload": payload,
        },
    ).json()
    exec_id = claim["execution_id"]

    expected = _input_digest(payload)
    assert claim["input_digest"] == expected

    svc = WorkflowService(db_session)
    verified = svc.verify_execution_digests(exec_id, expected_input_payload=payload)
    assert verified.id == exec_id
    with pytest.raises(DigestMismatchError):
        svc.verify_execution_digests(exec_id, expected_input_payload={"greeting": "tampered"})

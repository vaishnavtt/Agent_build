"""Input digest convention tests: shared literal-Unicode SHA-256 canonical JSON.

Covers the approved shared M4/M6 execution-input digest convention and proves
historical (escaped-Unicode) stored digests remain acceptable without rewriting.
"""

import hashlib
import json

import pytest

from app.models.workflow import WorkflowExecutionModel
from app.services.workflow_service import (
    DigestMismatchError,
    WorkflowService,
    _legacy_escaped_input_digest,
    canonical_graph_digest,
    compute_input_digest,
)


def _shared_convention_digest(payload):
    """Independent reimplementation of the approved shared M4/M6 convention."""
    canonical = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


MALAYALAM = {"greeting": "നമസ്കാരം", "node": "നോഡ്"}
EMOJI = {"reaction": "🚀🎉☕", "flags": ["✅", "❌"]}
ENGLISH = {"workflow": "billing-run", "attempt": 2, "ok": True}
NESTED = {
    "b": {"z": ["é", {"k": 1}], "a": None},
    "a": 3.5,
    "c": [{"id": "n1"}, {"id": "n2"}],
}


def test_input_digest_english_matches_shared_convention():
    assert compute_input_digest(ENGLISH) == _shared_convention_digest(ENGLISH)


def test_input_digest_malayalam_matches_shared_convention():
    expected = _shared_convention_digest(MALAYALAM)
    assert compute_input_digest(MALAYALAM) == expected
    # Literal Unicode must reach the hash, not an escaped surrogate sequence.
    assert compute_input_digest(MALAYALAM) != _legacy_escaped_input_digest(MALAYALAM)


def test_input_digest_emoji_matches_shared_convention():
    assert compute_input_digest(EMOJI) == _shared_convention_digest(EMOJI)
    assert compute_input_digest(EMOJI) != _legacy_escaped_input_digest(EMOJI)


def test_input_digest_nested_json_matches_shared_convention():
    assert compute_input_digest(NESTED) == _shared_convention_digest(NESTED)


def test_input_digest_is_insertion_order_independent():
    first = {"z": 1, "a": {"m": ["é"], "b": 2}, "k": None}
    second = {"k": None, "a": {"b": 2, "m": ["é"]}, "z": 1}
    assert first != second or True  # dicts may compare equal; key order differs below
    assert (
        compute_input_digest(first)
        == compute_input_digest(second)
        == _shared_convention_digest(second)
    )


def test_input_digest_none_payload_uses_empty_object():
    assert compute_input_digest(None) == _shared_convention_digest({})
    assert compute_input_digest(None) == compute_input_digest({})


def test_input_digest_output_is_lowercase_sha256_hex():
    value = compute_input_digest(MALAYALAM)
    assert len(value) == 64 and value == value.lower()
    assert all(ch in "0123456789abcdef" for ch in value)


def test_graph_digest_convention_unchanged_escaped_unicode():
    # The approved graph convention keeps ensure_ascii=True; this must not drift.
    payload = {"k": "é", "nodes": [{"id": "n1"}]}
    escaped = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    assert canonical_graph_digest(payload) == hashlib.sha256(
        escaped.encode("utf-8")
    ).hexdigest()
    assert canonical_graph_digest(payload) != hashlib.sha256(
        json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()


def test_legacy_escaped_digest_equals_canonical_for_ascii_only():
    assert _legacy_escaped_input_digest(ENGLISH) == compute_input_digest(ENGLISH)


def test_idempotency_match_accepts_historical_escaped_digest_without_rewriting():
    payload = dict(MALAYALAM, extra="✅")
    canonical = compute_input_digest(payload)
    legacy = _legacy_escaped_input_digest(payload)
    assert legacy != canonical

    legacy_row = type(
        "LegacyExecution",
        (),
        {
            "input_data": payload,
            "input_digest": legacy,
            "revision_id": "rev-1",
            "idempotency_key": "legacy-key",
        },
    )()
    # A historical stored digest still satisfies idempotent replay.
    assert (
        WorkflowService._evaluate_idempotency_match(
            legacy_row, revision_id="rev-1", input_digest=canonical
        )
        is None
    )
    # A tampered payload digest is still rejected.
    assert (
        WorkflowService._evaluate_idempotency_match(
            legacy_row,
            revision_id="rev-1",
            input_digest=compute_input_digest(dict(payload, extra="tampered")),
        )
        is not None
    )
    # A stored digest unrelated to the payload is rejected.
    forged_row = type(
        "ForgedExecution",
        (),
        {
            "input_data": payload,
            "input_digest": "0" * 64,
            "revision_id": "rev-1",
            "idempotency_key": "forged-key",
        },
    )()
    assert (
        WorkflowService._evaluate_idempotency_match(
            forged_row, revision_id="rev-1", input_digest=canonical
        )
        is not None
    )


def test_claim_and_receipt_verification_use_shared_digest_convention(client, db_session):
    """Persisted claim digests must equal the shared literal-Unicode convention."""
    wf = client.post(
        "/api/v1/workflows",
        json={"name": "Digest WF", "nodes": [{"id": "n1"}], "edges": []},
    ).json()
    wf_id = wf["id"]
    rev_id = wf["active_revision_id"]

    payload = dict(MALAYALAM, emoji="🚀", nested={"list": ["é", 1, None]})
    claim = client.post(
        f"/api/v1/workflows/{wf_id}/executions/claim",
        json={
            "idempotency_key": "shared-convention-key",
            "revision_id": rev_id,
            "input_payload": payload,
        },
    ).json()
    exec_id = claim["execution_id"]

    expected = _shared_convention_digest(payload)
    assert claim["input_digest"] == expected

    svc = WorkflowService(db_session)
    verified = svc.verify_execution_digests(exec_id, expected_input_payload=payload)
    assert verified.id == exec_id
    with pytest.raises(DigestMismatchError):
        svc.verify_execution_digests(exec_id, expected_input_payload=dict(payload, emoji="tampered"))

    # Historical compatibility: a row still holding a legacy escaped digest must
    # verify without being rewritten.
    row = db_session.query(WorkflowExecutionModel).filter_by(id=exec_id).one()
    assert row.input_digest == expected
    row.input_digest = _legacy_escaped_input_digest(payload)
    db_session.commit()
    svc.verify_execution_digests(exec_id, expected_input_payload=payload)
    db_session.expire_all()
    assert (
        db_session.query(WorkflowExecutionModel).filter_by(id=exec_id).one().input_digest
        == _legacy_escaped_input_digest(payload)
    )

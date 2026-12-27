"""Ordinary canonical input-digest vectors; no execution or receipt provider."""

from app.services.member4_execution_adapter import _input_digest


def test_canonical_input_digest_matches_independent_utf8_vector():
    # SHA-256 of the explicitly canonical UTF-8 bytes:
    # {"nested":{"a":true,"b":[1,null]},"text":"café"}
    payload = {'text': 'café', 'nested': {'b': [1, None], 'a': True}}
    assert _input_digest(payload) == '9d8a42dbb1a2fa23369e0784b6dc952014b2703d4e5dbd03e4ff9c8c67dec6fa'


def test_equivalent_canonical_input_has_deterministic_digest():
    left = {'text': 'café', 'nested': {'b': [1, None], 'a': True}}
    right = {'nested': {'a': True, 'b': [1, None]}, 'text': 'café'}
    assert _input_digest(left) == _input_digest(right)


def test_changed_input_has_a_different_digest():
    original = {'text': 'café', 'nested': {'b': [1, None], 'a': True}}
    changed = {'text': 'café', 'nested': {'b': [2, None], 'a': True}}
    assert _input_digest(original) != _input_digest(changed)

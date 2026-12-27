"""A fixed v1 projection vector established independently with stdlib SHA-256."""

from app.schemas.testing import TestCaseSchema as RegisteredCase
from app.services.testing.definition_digest import compute_test_definition_digest


def test_definition_digest_fixed_canonical_vector():
    case = RegisteredCase(
        test_case_id='case-1', name='Fixture', description='Controlled vector', category='normal',
        sample_input={'text': 'hello', 'options': [1, True]}, expected_behavior='Echo input',
    )
    # Fixed expected value was computed from the documented v1 projection,
    # sorted compact UTF-8 JSON and hashlib.sha256, without the production helper.
    assert compute_test_definition_digest(case) == '30e75da544774039601a5d90f7abcbd70493fe9801c51fa3968af3e32d9eb8b5'

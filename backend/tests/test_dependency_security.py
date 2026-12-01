"""Keep JWT parser errors inside the authentication rejection boundary."""

from datetime import timedelta

import jwt
import pytest

from auth import create_access_token, decode_access_token
from config import TokenSettings


SETTINGS = TokenSettings("synthetic-dependency-security-test-key", "HS256")


@pytest.mark.parametrize("claim,value", [("iat", []), ("nbf", {}), ("exp", None)])
def test_rejects_wrong_claim_types(claim, value):
    token = jwt.encode({"sub": "test-account", claim: value}, SETTINGS.secret_key,
                       algorithm=SETTINGS.algorithm)
    assert decode_access_token(token, settings=SETTINGS) is None


@pytest.mark.parametrize("failure", [OverflowError, RecursionError])
def test_rejects_decoder_conversion_and_structure_errors(monkeypatch, failure):
    def malformed(*args, **kwargs):
        raise failure("synthetic parser failure")

    monkeypatch.setattr(jwt, "decode", malformed)
    assert decode_access_token("malformed", settings=SETTINGS) is None


def test_session_claims_require_signature_and_expiry():
    token = create_access_token({"sub": "test-account", "sid": "fixture"}, settings=SETTINGS)
    assert decode_access_token(token, settings=SETTINGS)["sid"] == "fixture"
    other_signer = TokenSettings("another-synthetic-dependency-test-key", "HS256")
    assert decode_access_token(token, settings=other_signer) is None
    expired = create_access_token({"sub": "test-account"}, timedelta(seconds=-1), settings=SETTINGS)
    assert decode_access_token(expired, settings=SETTINGS) is None

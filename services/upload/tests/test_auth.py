from __future__ import annotations

import time
import uuid

import pytest

from app.web.auth import CognitoVerifier, InvalidTokenError, KeysUnavailableError
from tests.fakes import CLIENT_ID, Issuer

SUB = uuid.UUID("11111111-2222-4333-8444-555555555555")


@pytest.fixture
def verifier(issuer: Issuer) -> CognitoVerifier:
    return CognitoVerifier(issuer=issuer.url, jwks_url=issuer.jwks_url, client_id=CLIENT_ID)


def test_valid_access_token(issuer: Issuer, verifier: CognitoVerifier) -> None:
    claims = verifier.verify(issuer.token(SUB, groups=["operators"]))
    assert claims.user_id == SUB
    assert claims.groups == ("operators",)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"ttl": -120},  # expired beyond the 30 s leeway
        {"token_use": "id"},
        {"client_id": "someone-else"},
        {"issuer": "https://cognito-idp.us-east-1.amazonaws.com/other-pool"},
        {"kid": "unknown-kid"},
    ],
)
def test_rejected_tokens(
    issuer: Issuer, verifier: CognitoVerifier, kwargs: dict[str, object]
) -> None:
    with pytest.raises(InvalidTokenError):
        verifier.verify(issuer.token(SUB, **kwargs))  # type: ignore[arg-type]


def test_leeway_accepts_just_expired(issuer: Issuer, verifier: CognitoVerifier) -> None:
    assert verifier.verify(issuer.token(SUB, ttl=-5)).user_id == SUB


def test_non_uuid_sub_and_garbage(issuer: Issuer, verifier: CognitoVerifier) -> None:
    with pytest.raises(InvalidTokenError):
        verifier.verify(issuer.token("not-a-uuid"))
    with pytest.raises(InvalidTokenError):
        verifier.verify("not.a.jwt")


def test_tampered_signature(issuer: Issuer, verifier: CognitoVerifier) -> None:
    head, payload, sig = issuer.token(SUB).split(".")
    flipped = sig[:-2] + ("AA" if sig[-2:] != "AA" else "BB")
    with pytest.raises(InvalidTokenError):
        verifier.verify(f"{head}.{payload}.{flipped}")


def test_unreachable_jwks_is_keys_unavailable(issuer: Issuer) -> None:
    v = CognitoVerifier(
        issuer=issuer.url, jwks_url="http://127.0.0.1:9/.well-known/jwks.json", client_id=CLIENT_ID
    )
    started = time.monotonic()
    with pytest.raises(KeysUnavailableError):
        v.verify(issuer.token(SUB))
    assert time.monotonic() - started < 5

"""Cognito access-token validation in the service (SEC-01), mirroring
``libs/go/middleware/jwtauth``. API Gateway checks the token at the edge; this is the
second, independent check.

A token is accepted only if:
- its RS256 signature verifies against the user pool's JWKS (fetched and cached);
- ``iss`` is the user pool, ``token_use`` is ``access`` and ``client_id`` is our app client;
- it is not expired (30 seconds of clock skew allowed);
- ``sub`` is a UUID (Cognito user ids are; the service stores them as ``uuid``).

ID tokens are rejected. Failures return 401 with ``WWW-Authenticate``; when the signing
keys cannot be fetched the request cannot be judged and gets 503.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Protocol

import jwt
from fastapi import Request
from jwt import PyJWKClient, PyJWKClientConnectionError, PyJWKClientError

from app.web.problem import ProblemError, ProblemType

LEEWAY_SECONDS = 30


class InvalidTokenError(Exception):
    """Missing, malformed, badly signed, expired, or for another client."""


class KeysUnavailableError(Exception):
    """The JWKS could not be fetched; the token cannot be judged."""


@dataclass(frozen=True)
class Claims:
    user_id: uuid.UUID
    groups: tuple[str, ...]


class Verifier(Protocol):
    def verify(self, token: str) -> Claims: ...


class CognitoVerifier:
    def __init__(self, *, issuer: str, jwks_url: str, client_id: str) -> None:
        self._issuer = issuer
        self._client_id = client_id
        # Keys are cached for an hour; an unknown kid triggers a refetch (key rotation).
        self._jwks = PyJWKClient(jwks_url, cache_keys=True, lifespan=3600, timeout=3)

    def verify(self, token: str) -> Claims:
        try:
            key = self._jwks.get_signing_key_from_jwt(token)
        except PyJWKClientConnectionError as exc:
            raise KeysUnavailableError(str(exc)) from exc
        except (PyJWKClientError, jwt.DecodeError) as exc:
            # Unknown kid, malformed header, or an unusable key set.
            raise InvalidTokenError("no matching signing key") from exc

        try:
            claims: dict[str, Any] = jwt.decode(
                token,
                key.key,
                algorithms=["RS256"],
                issuer=self._issuer,
                leeway=LEEWAY_SECONDS,
                # Cognito access tokens have no aud; client_id is checked below.
                options={"require": ["exp", "iss", "sub"], "verify_aud": False},
            )
        except jwt.PyJWTError as exc:
            raise InvalidTokenError(type(exc).__name__) from exc

        if claims.get("token_use") != "access":
            raise InvalidTokenError("not an access token")
        if claims.get("client_id") != self._client_id:
            raise InvalidTokenError("wrong client")
        try:
            user_id = uuid.UUID(str(claims["sub"]))
        except ValueError as exc:
            raise InvalidTokenError("sub is not a UUID") from exc
        groups = claims.get("cognito:groups") or []
        return Claims(user_id=user_id, groups=tuple(g for g in groups if isinstance(g, str)))


def _unauthenticated(detail: str, error: str | None) -> ProblemError:
    challenge = f'Bearer error="{error}"' if error else "Bearer"
    return ProblemError(
        401,
        ProblemType.UNAUTHENTICATED,
        detail,
        headers={"WWW-Authenticate": challenge},
    )


def require_user(request: Request) -> Claims:
    """FastAPI dependency: the verified caller, or 401 / 503."""
    header = request.headers.get("Authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise _unauthenticated("missing bearer token", None)
    verifier: Verifier = request.app.state.verifier
    try:
        claims = verifier.verify(token.strip())
    except InvalidTokenError as exc:
        raise _unauthenticated("invalid or expired token", "invalid_token") from exc
    except KeysUnavailableError as exc:
        raise ProblemError(
            503,
            ProblemType.UNAVAILABLE,
            "token signing keys unavailable",
            headers={"Retry-After": "5"},
        ) from exc
    return claims

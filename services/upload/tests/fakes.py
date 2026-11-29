"""Test doubles: a Cognito-shaped token issuer and an in-memory S3 storage.

``Issuer`` signs tokens with a throwaway RSA key and serves ``/.well-known/jwks.json`` on a
local HTTP server, like ``libs/go/middleware/jwtauth/jwtauthtest``, so the real
``CognitoVerifier`` (and its JWKS client) is exercised.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from app.storage.presigner import CompletedPart, InvalidPartsError, UploadNotFoundError

CLIENT_ID = "test-client"


class Issuer:
    def __init__(self, client_id: str = CLIENT_ID) -> None:
        self.client_id = client_id
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.kid = "test-key-1"
        jwk = json.loads(RSAAlgorithm.to_jwk(self.key.public_key()))
        jwk.update({"kid": self.kid, "alg": "RS256", "use": "sig"})
        body = json.dumps({"keys": [jwk]}).encode()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path != "/.well-known/jwks.json":
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        host, port = self._server.server_address[:2]
        self.url = f"http://{host!s}:{port}"

    @property
    def jwks_url(self) -> str:
        return self.url + "/.well-known/jwks.json"

    def token(
        self,
        sub: uuid.UUID | str,
        *,
        token_use: str = "access",
        client_id: str | None = None,
        ttl: int = 600,
        issuer: str | None = None,
        groups: Sequence[str] = (),
        kid: str | None = None,
    ) -> str:
        now = int(time.time())
        claims: dict[str, Any] = {
            "sub": str(sub),
            "iss": issuer or self.url,
            "token_use": token_use,
            "client_id": client_id or self.client_id,
            "iat": now,
            "exp": now + ttl,
        }
        if groups:
            claims["cognito:groups"] = list(groups)
        return jwt.encode(claims, self.key, algorithm="RS256", headers={"kid": kid or self.kid})

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@dataclass
class FakeStorage:
    """Records calls; URLs are deterministic and contain no secrets."""

    calls: list[tuple[Any, ...]] = field(default_factory=list)
    complete_error: Exception | None = None
    create_error: Exception | None = None
    _n: int = 0

    def presign_put(self, video_id: uuid.UUID, content_type: str, size_bytes: int) -> str:
        self.calls.append(("presign_put", video_id, content_type, size_bytes))
        return f"https://raw.test/raw/{video_id}/source?sig=put"

    def presign_parts(
        self, video_id: uuid.UUID, upload_id: str, part_numbers: Sequence[int]
    ) -> list[tuple[int, str]]:
        numbers = list(part_numbers)
        self.calls.append(("presign_parts", video_id, upload_id, numbers))
        return [
            (n, f"https://raw.test/raw/{video_id}/source?partNumber={n}&uploadId={upload_id}")
            for n in numbers
        ]

    def create_multipart(self, video_id: uuid.UUID, content_type: str) -> str:
        if self.create_error:
            raise self.create_error
        self._n += 1
        upload_id = f"mpu-{self._n}"
        self.calls.append(("create_multipart", video_id, content_type, upload_id))
        return upload_id

    def complete_multipart(
        self, video_id: uuid.UUID, upload_id: str, parts: Sequence[CompletedPart]
    ) -> None:
        self.calls.append(("complete_multipart", video_id, upload_id, list(parts)))
        if self.complete_error:
            raise self.complete_error

    def abort_multipart(self, video_id: uuid.UUID, upload_id: str) -> None:
        self.calls.append(("abort_multipart", video_id, upload_id))

    def names(self) -> list[str]:
        return [c[0] for c in self.calls]


__all__ = ["CLIENT_ID", "FakeStorage", "InvalidPartsError", "Issuer", "UploadNotFoundError"]

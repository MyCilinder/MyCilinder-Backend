"""``X-Origin-Verify`` check (Interface Design §3.2, Architecture §5 F1).

CloudFront adds a secret header to every ``/api/*`` request, so API Gateway's own endpoint
cannot be used to bypass CloudFront and WAF. Only ``/api/`` paths are checked: ALB health
checks do not pass through CloudFront. Disabled locally (``ORIGIN_VERIFY_ENABLED=false``).
"""

from __future__ import annotations

import hmac

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from app.web.problem import ProblemType, problem_response

HEADER = "X-Origin-Verify"


class OriginVerifyMiddleware:
    def __init__(self, app: ASGIApp, *, enabled: bool, secret: str) -> None:
        self.app = app
        self.enabled = enabled
        self.secret = secret.encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = str(scope.get("path", ""))
        if not self.enabled or scope["type"] != "http" or not path.startswith("/api/"):
            await self.app(scope, receive, send)
            return
        got = (Headers(scope=scope).get(HEADER) or "").encode()
        if not self.secret or not hmac.compare_digest(got, self.secret):
            await problem_response(path, 403, ProblemType.FORBIDDEN)(scope, receive, send)
            return
        await self.app(scope, receive, send)

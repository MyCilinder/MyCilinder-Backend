"""Correlation id, request log line, and the last-resort 500 problem (MAINT-05).

Pure ASGI middleware, so the context variables it sets (correlation id, log context) are
visible to dependencies and to synchronous handlers, which FastAPI runs in worker threads
with a copy of the current context.
"""

from __future__ import annotations

import re
import time
import uuid

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app import tracing
from app.web.problem import ProblemType, correlation_id, problem_response
from mycilinder import logging as log

HEADER = "X-Correlation-Id"

# Same rule as libs/go/middleware: short, safe characters only, so a client cannot inject
# text into logs.
_VALID = re.compile(r"[A-Za-z0-9._-]{1,128}")


def valid_correlation_id(value: str | None) -> bool:
    return bool(value) and _VALID.fullmatch(value or "") is not None


class CorrelationMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = Headers(scope=scope).get(HEADER)
        cid = incoming if incoming and valid_correlation_id(incoming) else str(uuid.uuid4())
        token = correlation_id.set(cid)
        tracing.annotate(correlation_id=cid)
        started = False
        status = 500

        async def send_with_id(message: Message) -> None:
            nonlocal started, status
            if message["type"] == "http.response.start":
                started = True
                status = int(message["status"])
                MutableHeaders(scope=message)[HEADER] = cid
            await send(message)

        path = str(scope.get("path", ""))
        began = time.perf_counter()
        log.clear()
        try:
            with log.bound(correlationId=cid):
                try:
                    await self.app(scope, receive, send_with_id)
                except Exception:
                    log.get_logger("http").exception("unhandled error", path=path)
                    if not started:
                        response = problem_response(path, 500, ProblemType.INTERNAL)
                        await response(scope, receive, send_with_id)
                finally:
                    # Paths carry only ids; query strings are never logged (they could hold
                    # signatures in other services).
                    if path not in ("/healthz", "/readyz"):
                        log.get_logger("http").info(
                            "request",
                            method=scope.get("method"),
                            path=path,
                            status=status,
                            durationMs=round((time.perf_counter() - began) * 1000, 1),
                        )
        finally:
            correlation_id.reset(token)

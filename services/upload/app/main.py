"""Application factory.

Middleware, outermost first: correlation id (and the last-resort 500), then the origin
check. ``/healthz`` and ``/readyz`` are outside ``/api/``, so the origin check skips them.
"""

from __future__ import annotations

from fastapi import FastAPI

from app.api import health
from app.config import Settings
from app.web import problem
from app.web.correlation import CorrelationMiddleware
from app.web.origin import OriginVerifyMiddleware


def create_app(settings: Settings) -> FastAPI:
    app = FastAPI(
        title="MyCilinder Upload / Ingest",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,  # the contract is docs/openapi.yaml (MAINT-01)
    )
    app.state.settings = settings
    app.state.readiness_checks = []
    app.state.readiness_timeout = 2.0

    problem.install(app)
    app.include_router(health.router)

    # add_middleware wraps: the last one added is the outermost.
    app.add_middleware(
        OriginVerifyMiddleware,
        enabled=settings.origin_verify_enabled,
        secret=settings.origin_verify_secret,
    )
    app.add_middleware(CorrelationMiddleware)
    return app

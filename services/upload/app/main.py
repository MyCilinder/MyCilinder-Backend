"""Application factory.

Middleware, outermost first: correlation id (and the last-resort 500), then the origin
check. ``/healthz`` and ``/readyz`` are outside ``/api/``, so the origin check skips them.

Dependencies (database, and later Redis, S3 and the JWT verifier) are created in the
lifespan unless a test passes them in.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api import health
from app.api.health import Check
from app.config import Settings
from app.db import Database, create_pool
from app.web import problem
from app.web.correlation import CorrelationMiddleware
from app.web.origin import OriginVerifyMiddleware


def create_app(settings: Settings, *, db: Database | None = None) -> FastAPI:
    owned: list[Database] = []

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        database = app.state.db
        if database is None:
            database = Database(create_pool(settings))
            owned.append(database)
            app.state.db = database
        app.state.readiness_checks = [Check("database", database.ping)]
        try:
            yield
        finally:
            for d in owned:
                d.close()

    app = FastAPI(
        title="MyCilinder Upload / Ingest",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,  # the contract is docs/openapi.yaml (MAINT-01)
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.db = db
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

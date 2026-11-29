"""Application factory.

Middleware, outermost first: correlation id (and the last-resort 500), then the origin
check. ``/healthz`` and ``/readyz`` are outside ``/api/``, so the origin check skips them.

Dependencies (database, Redis, S3 storage, JWT verifier) are created in the lifespan unless a
test passes them in.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime

import psycopg
import redis
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app import tracing
from app.api import health, uploads
from app.api.health import Check
from app.config import Settings
from app.db import Database, create_pool
from app.ratelimit import make_limiters, make_redis
from app.services.plan import utcnow
from app.services.uploads import Storage, UploadService
from app.storage.presigner import Presigner, StorageError, make_client
from app.web import problem
from app.web.auth import CognitoVerifier, Verifier
from app.web.correlation import CorrelationMiddleware
from app.web.origin import OriginVerifyMiddleware
from app.web.problem import ProblemType, problem_response
from mycilinder import logging as log


def create_app(
    settings: Settings,
    *,
    db: Database | None = None,
    storage: Storage | None = None,
    verifier: Verifier | None = None,
    clock: Callable[[], datetime] = utcnow,
    redis_client: redis.Redis | None = None,
) -> FastAPI:
    owned: list[Database] = []
    owned_redis: list[redis.Redis] = []

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        database = app.state.db
        if database is None:
            database = Database(create_pool(settings))
            owned.append(database)
            app.state.db = database
        if app.state.storage is None:
            app.state.storage = Presigner(make_client(settings), settings)
        if app.state.verifier is None:
            app.state.verifier = CognitoVerifier(
                issuer=settings.issuer,
                jwks_url=settings.jwks_url,
                client_id=settings.cognito_client_id,
            )
        client = redis_client
        if client is None:
            client = make_redis(settings)
            owned_redis.append(client)
        app.state.limiters = make_limiters(client, settings)
        app.state.uploads = UploadService(database, app.state.storage, settings, clock=clock)
        app.state.readiness_checks = [Check("database", database.ping)]
        try:
            yield
        finally:
            for d in owned:
                d.close()
            for r in owned_redis:
                r.close()

    app = FastAPI(
        title="MyCilinder Upload / Ingest",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,  # the contract is docs/openapi.yaml (MAINT-01)
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.db = db
    app.state.storage = storage
    app.state.verifier = verifier
    app.state.readiness_checks = []
    app.state.readiness_timeout = 2.0

    problem.install(app)

    @app.exception_handler(StorageError)
    async def _storage_error(request: Request, exc: StorageError) -> JSONResponse:
        log.get_logger("storage").warning("s3 unavailable", error=str(exc))
        return problem_response(
            request.url.path,
            503,
            ProblemType.UNAVAILABLE,
            "object storage is temporarily unavailable",
            headers={"Retry-After": "5"},
        )

    # Database unreachable, pool exhausted for DB_POOL_TIMEOUT (RDS Proxy borrow timeout,
    # Architecture §4.3), statement timeout, or a connection dropped mid-request. All are
    # psycopg OperationalError (PoolTimeout included) or InterfaceError. A failed
    # transaction has been rolled back, so the client can retry the same request.
    @app.exception_handler(psycopg.OperationalError)
    @app.exception_handler(psycopg.InterfaceError)
    async def _database_error(request: Request, exc: psycopg.Error) -> JSONResponse:
        log.get_logger("db").warning("database unavailable", error=type(exc).__name__)
        return problem_response(
            request.url.path,
            503,
            ProblemType.UNAVAILABLE,
            "the database is temporarily unavailable",
            headers={"Retry-After": "5"},
        )

    app.include_router(health.router)
    app.include_router(uploads.router)

    # add_middleware wraps: the last one added is the outermost.
    app.add_middleware(
        OriginVerifyMiddleware,
        enabled=settings.origin_verify_enabled,
        secret=settings.origin_verify_secret,
    )
    app.add_middleware(CorrelationMiddleware)
    # Outermost when enabled, so the request span covers the correlation middleware.
    tracing.instrument_app(app)
    return app

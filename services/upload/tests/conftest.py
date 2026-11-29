"""Shared fixtures for unit tests."""

from __future__ import annotations

import os
import uuid
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

import fakeredis
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import Database, create_pool
from app.main import create_app
from app.web.auth import CognitoVerifier
from mycilinder.config import Loader
from tests.fakes import FakeStorage, Issuer

BASE_ENV: dict[str, str] = {
    "ORIGIN_VERIFY_ENABLED": "false",
    "DATABASE_URL": "postgres://upload_svc:upload_svc_local@127.0.0.1:5432/mycilinder",
    "COGNITO_USER_POOL_ID": "us-east-1_TEST",
    "COGNITO_CLIENT_ID": "test-client",
    "RAW_BUCKET": "test-raw-bucket",
    # High by default so tests that create several uploads are not rate limited; the
    # rate-limit tests set their own values.
    "RATE_UPLOADS_PER_MIN": "1000",
    "RATE_WRITES_PER_MIN": "1000",
}


def make_settings(overrides: Mapping[str, str] | None = None) -> Settings:
    return Settings.load(Loader.from_mapping({**BASE_ENV, **(overrides or {})}))


# Compose Postgres (deploy/local) as the upload_svc role; override with TEST_DATABASE_URL.
TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgres://upload_svc:upload_svc_local@127.0.0.1:5432/mycilinder?sslmode=disable",
)
# Superuser connection for test setup and cleanup only (rows the service may not delete).
TEST_ADMIN_DATABASE_URL = os.environ.get(
    "TEST_ADMIN_DATABASE_URL",
    "postgres://postgres:postgres@127.0.0.1:5432/mycilinder?sslmode=disable",
)


def _reachable(url: str) -> bool:
    import psycopg

    try:
        with psycopg.connect(url, connect_timeout=2):
            return True
    except psycopg.Error:
        return False


@pytest.fixture(scope="session")
def database() -> Iterator[Database]:
    """The real pool against Compose Postgres. Tests using it are marked ``db``."""
    if not _reachable(TEST_DATABASE_URL):
        pytest.skip("Compose Postgres not reachable (docker compose -f deploy/local/... up)")
    settings = make_settings({"DATABASE_URL": TEST_DATABASE_URL})
    pool = create_pool(settings, open_=False)
    pool.open(wait=True, timeout=10)
    db = Database(pool)
    yield db
    db.close()


@pytest.fixture(scope="session")
def admin_url() -> str:
    if not _reachable(TEST_ADMIN_DATABASE_URL):
        pytest.skip("Compose Postgres admin connection not reachable")
    return TEST_ADMIN_DATABASE_URL


@pytest.fixture(scope="session")
def issuer() -> Iterator[Issuer]:
    iss = Issuer()
    yield iss
    iss.close()


class NoDatabase(Database):
    """For tests that must be answered before any database access."""

    def __init__(self) -> None:
        pass

    def transaction(self) -> Any:
        raise AssertionError("database must not be used")

    def ping(self) -> None:
        pass

    def close(self) -> None:
        pass


@dataclass
class Api:
    client: TestClient
    storage: FakeStorage
    issuer: Issuer
    app: FastAPI

    def headers(self, user: uuid.UUID, key: str | None = None, **extra: str) -> dict[str, str]:
        out = {"Authorization": f"Bearer {self.issuer.token(user)}", **extra}
        if key is not None:
            out["Idempotency-Key"] = key
        return out


def make_api(
    issuer: Issuer,
    db: Database,
    overrides: Mapping[str, str] | None = None,
    **state: Any,
) -> Iterator[Api]:
    storage = FakeStorage()
    settings = make_settings({"COGNITO_ISSUER": issuer.url, **(overrides or {})})
    verifier = CognitoVerifier(
        issuer=issuer.url, jwks_url=issuer.jwks_url, client_id=issuer.client_id
    )
    state.setdefault("redis_client", fakeredis.FakeRedis())
    app = create_app(settings, db=db, storage=storage, verifier=verifier, **state)
    with TestClient(app) as client:
        yield Api(client=client, storage=storage, issuer=issuer, app=app)


@pytest.fixture
def offline_api(issuer: Issuer) -> Iterator[Api]:
    """No database: for requests rejected before any query (401, 400, 422)."""
    yield from make_api(issuer, NoDatabase())


@pytest.fixture
def users(admin_url: str) -> Iterator[Callable[[], uuid.UUID]]:
    """Random user ids whose upload rows and videos are removed afterwards."""
    created: list[uuid.UUID] = []

    def new() -> uuid.UUID:
        u = uuid.uuid4()
        created.append(u)
        return u

    yield new
    import psycopg

    with psycopg.connect(admin_url) as conn:
        for u in created:
            conn.execute("DELETE FROM upload.upload_requests WHERE user_id = %s", (u,))
            conn.execute("DELETE FROM upload.daily_quota WHERE user_id = %s", (u,))
            conn.execute("DELETE FROM catalog.videos WHERE owner_id = %s", (u,))


@pytest.fixture
def api(issuer: Issuer, database: Database, users: Callable[[], uuid.UUID]) -> Iterator[Api]:
    """Real Compose Postgres, fake S3. Tests using it are marked ``db``."""
    yield from make_api(issuer, database)


@pytest.fixture
def settings() -> Settings:
    return make_settings()

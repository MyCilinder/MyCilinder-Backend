"""Shared fixtures for unit tests."""

from __future__ import annotations

import os
from collections.abc import Iterator, Mapping

import pytest

from app.config import Settings
from app.db import Database, create_pool
from mycilinder.config import Loader

BASE_ENV: dict[str, str] = {
    "ORIGIN_VERIFY_ENABLED": "false",
    "DATABASE_URL": "postgres://upload_svc:upload_svc_local@127.0.0.1:5432/mycilinder",
    "COGNITO_USER_POOL_ID": "us-east-1_TEST",
    "COGNITO_CLIENT_ID": "test-client",
    "RAW_BUCKET": "test-raw-bucket",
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


@pytest.fixture
def settings() -> Settings:
    return make_settings()

"""Shared fixtures for unit tests."""

from __future__ import annotations

from collections.abc import Mapping

import pytest

from app.config import Settings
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


@pytest.fixture
def settings() -> Settings:
    return make_settings()

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.db import Database
from app.main import create_app
from tests.conftest import make_settings
from tests.fakes import FakeStorage


class _NoVerifier:
    def verify(self, token: str) -> Any:
        raise AssertionError("not used")


class _FakeDB(Database):
    def __init__(self, *, healthy: bool) -> None:
        self.healthy = healthy
        self.closed = False

    @contextmanager
    def transaction(self) -> Iterator[Any]:
        raise NotImplementedError
        yield

    def ping(self) -> None:
        if not self.healthy:
            raise ConnectionError("down")

    def close(self) -> None:
        self.closed = True


def test_readyz_follows_database() -> None:
    for healthy, code in ((True, 200), (False, 503)):
        db = _FakeDB(healthy=healthy)
        with TestClient(
            create_app(make_settings(), db=db, storage=FakeStorage(), verifier=_NoVerifier())
        ) as client:
            r = client.get("/readyz")
        assert r.status_code == code
        assert r.json()["checks"] == {"database": "ok" if healthy else "fail"}
        # An injected database belongs to the caller.
        assert not db.closed


@pytest.mark.db
def test_real_pool_ping_and_role_settings(database: Database) -> None:
    database.ping()
    with database.transaction() as conn:
        row = conn.execute(
            "SELECT current_user AS u, current_setting('search_path') AS sp,"
            " current_setting('TimeZone') AS tz"
        ).fetchone()
    assert row == {"u": "upload_svc", "sp": "upload", "tz": "UTC"}


@pytest.mark.db
def test_app_owns_and_closes_its_pool() -> None:
    from tests.conftest import TEST_DATABASE_URL, _reachable

    if not _reachable(TEST_DATABASE_URL):
        pytest.skip("Compose Postgres not reachable")
    app = create_app(
        make_settings({"DATABASE_URL": TEST_DATABASE_URL}),
        storage=FakeStorage(),
        verifier=_NoVerifier(),
    )
    with TestClient(app) as client:
        # The pool opens in the background; readiness turns ok once connected.
        for _ in range(50):
            if client.get("/readyz").status_code == 200:
                break
        assert client.get("/readyz").json() == {"status": "ok", "checks": {"database": "ok"}}
        pool = app.state.db.pool
    assert pool.closed

"""Per-user rate limits (SEC-09): the Redis limiter and its use on ``POST /uploads``."""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable, Iterator

import fakeredis
import pytest
import redis

from app.db import Database
from app.ratelimit import Limiter, make_redis
from tests.conftest import Api, NoDatabase, make_api, make_settings
from tests.fakes import Issuer
from tests.test_create import SMALL, URL, _body

# -- limiter ---------------------------------------------------------------------------


def _pttl(client: redis.Redis, key: str) -> int:
    ttl = client.pttl(key)
    assert isinstance(ttl, int)
    return ttl


def test_allows_up_to_limit_then_rejects_with_retry_after() -> None:
    lim = Limiter(fakeredis.FakeRedis(), "t", limit=2, window_seconds=60)
    first, second, third = lim.hit("u"), lim.hit("u"), lim.hit("u")
    assert (first.allowed, second.allowed, third.allowed) == (True, True, False)
    assert third.count == 3
    assert 59 < third.retry_after_seconds <= 60
    # Other keys have their own window.
    assert lim.hit("v").allowed


def test_key_layout_matches_go_services() -> None:
    client = fakeredis.FakeRedis()
    Limiter(client, "upload:create", limit=1).hit("abc")
    assert client.get("rl:upload:create:abc") == b"1"
    assert 0 < _pttl(client, "rl:upload:create:abc") <= 60_000


def test_window_expiry_is_not_extended_by_later_hits() -> None:
    client = fakeredis.FakeRedis()
    lim = Limiter(client, "t", limit=5, window_seconds=60)
    lim.hit("u")
    client.pexpire("rl:t:u", 1500)  # pretend most of the window has passed
    lim.hit("u")
    assert _pttl(client, "rl:t:u") <= 1500


def test_missing_expiry_falls_back_to_full_window() -> None:
    client = fakeredis.FakeRedis()
    client.set("rl:t:u", 5)  # no TTL, as if EXPIRE had been lost
    client.persist("rl:t:u")
    lim = Limiter(client, "t", limit=1, window_seconds=60)
    # EXPIRE NX sets the missing TTL, so the next window still ends.
    d = lim.hit("u")
    assert not d.allowed and 0 < d.retry_after_seconds <= 60


def test_fails_open_when_redis_is_unreachable() -> None:
    client = make_redis(make_settings({"REDIS_ADDR": "127.0.0.1:1"}))
    started = time.monotonic()
    d = Limiter(client, "t", limit=1).hit("u")
    assert d.allowed
    assert time.monotonic() - started < 2


def test_make_redis_parses_address_and_tls() -> None:
    client = make_redis(
        make_settings(
            {"REDIS_ADDR": "cache.internal:6380", "REDIS_TLS": "true", "REDIS_PASSWORD": "pw"}
        )
    )
    kwargs = client.connection_pool.connection_kwargs
    assert (kwargs["host"], kwargs["port"], kwargs["password"]) == ("cache.internal", 6380, "pw")
    assert client.connection_pool.connection_class.__name__ == "SSLConnection"


# -- against the Compose Redis -------------------------------------------------------


@pytest.fixture
def compose_redis() -> Iterator[redis.Redis]:
    client = make_redis(make_settings({"REDIS_ADDR": "127.0.0.1:6379"}))
    try:
        client.ping()
    except redis.RedisError:
        pytest.skip("Compose Redis not reachable")
    yield client
    client.close()


@pytest.mark.db
def test_real_redis(compose_redis: redis.Redis) -> None:
    prefix = f"test-{uuid.uuid4().hex[:8]}"
    lim = Limiter(compose_redis, prefix, limit=1, window_seconds=5)
    try:
        assert lim.hit("u").allowed
        d = lim.hit("u")
        assert not d.allowed and 0 < d.retry_after_seconds <= 5
    finally:
        compose_redis.delete(f"rl:{prefix}:u")


# -- POST /uploads -------------------------------------------------------------------

LIMITED = {"RATE_UPLOADS_PER_MIN": "1"}


@pytest.fixture
def limited(issuer: Issuer, database: Database, users: Callable[[], uuid.UUID]) -> Iterator[Api]:
    yield from make_api(issuer, database, LIMITED)


@pytest.mark.db
def test_second_new_upload_within_a_minute_is_429(
    limited: Api, users: Callable[[], uuid.UUID]
) -> None:
    user = users()
    assert (
        limited.client.post(URL, json=SMALL, headers=limited.headers(user, "a")).status_code == 201
    )
    r = limited.client.post(URL, json=SMALL, headers=limited.headers(user, "b"))
    assert r.status_code == 429
    assert r.json()["type"] == "/problems/rate-limited"
    assert 1 <= int(r.headers["Retry-After"]) <= 60
    # Another user is not affected.
    other = users()
    assert (
        limited.client.post(URL, json=SMALL, headers=limited.headers(other, "a")).status_code == 201
    )


@pytest.mark.db
def test_retrying_the_same_key_is_not_rate_limited(
    limited: Api, users: Callable[[], uuid.UUID]
) -> None:
    user = users()
    for _ in range(3):
        r = limited.client.post(URL, json=SMALL, headers=limited.headers(user, "same"))
        assert r.status_code == 201


def test_rejected_requests_do_not_spend_the_rate_limit(issuer: Issuer) -> None:
    # 422 happens before the limiter, so a client fixing its request is not throttled.
    client = fakeredis.FakeRedis()
    for api in make_api(issuer, NoDatabase(), LIMITED, redis_client=client):
        user = uuid.uuid4()
        for key in ("a", "b"):
            r = api.client.post(
                URL, json=_body(contentType="video/avi"), headers=api.headers(user, key)
            )
            assert r.status_code == 422
    assert client.keys("rl:*") == []


@pytest.mark.db
def test_upload_works_when_redis_is_down(
    issuer: Issuer, database: Database, users: Callable[[], uuid.UUID]
) -> None:
    down = make_redis(make_settings({"REDIS_ADDR": "127.0.0.1:1"}))
    user = users()
    for api in make_api(issuer, database, LIMITED, redis_client=down):
        for key in ("a", "b"):
            assert (
                api.client.post(URL, json=SMALL, headers=api.headers(user, key)).status_code == 201
            )

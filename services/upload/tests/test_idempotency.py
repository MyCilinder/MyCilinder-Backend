"""``POST /uploads`` idempotency (REL-15) and the daily quota (BR-LIM), against the Compose
Postgres with a fake S3 (marker ``db``)."""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import Any

import psycopg
import pytest

from app.api.models import CreateUploadRequest
from app.db import Database
from app.services.uploads import UploadService, request_hash, seconds_until_utc_midnight
from app.web.problem import ProblemError, retry_after
from tests.conftest import Api, make_api, make_settings
from tests.fakes import FakeStorage, Issuer
from tests.test_create import SMALL, URL, _body

pytestmark = pytest.mark.db

BIG = _body(sizeBytes=200 * 1024 * 1024)  # multipart, 4 parts


def _count(admin_url: str, sql: str, *args: Any) -> int:
    with psycopg.connect(admin_url) as conn:
        row = conn.execute(sql, args).fetchone()
    return int(row[0]) if row else 0


def _videos(admin_url: str, user: uuid.UUID) -> int:
    return _count(admin_url, "SELECT count(*) FROM catalog.videos WHERE owner_id = %s", user)


def _quota(admin_url: str, user: uuid.UUID) -> int:
    return _count(
        admin_url,
        "SELECT coalesce(sum(uploads), 0) FROM upload.daily_quota WHERE user_id = %s",
        user,
    )


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock(datetime(2026, 11, 29, 20, 0, 0, tzinfo=UTC))


@pytest.fixture
def clocked(issuer: Issuer, database: Database, users: Any, clock: Clock) -> Iterator[Api]:
    yield from make_api(issuer, database, clock=clock)


# -- replay --------------------------------------------------------------------------


def test_same_key_and_body_replays_without_quota(
    api: Api, users: Callable[[], uuid.UUID], admin_url: str
) -> None:
    user = users()
    first = api.client.post(URL, json=SMALL, headers=api.headers(user, "k-1"))
    second = api.client.post(URL, json=SMALL, headers=api.headers(user, "k-1"))
    assert first.status_code == second.status_code == 201
    assert first.json()["videoId"] == second.json()["videoId"]
    assert second.headers["Location"] == first.headers["Location"]
    # Freshly signed each time.
    assert api.storage.names() == ["presign_put", "presign_put"]
    assert _videos(admin_url, user) == 1
    assert _quota(admin_url, user) == 1


def test_multipart_replay_reuses_the_upload_id(
    api: Api, users: Callable[[], uuid.UUID], admin_url: str
) -> None:
    user = users()
    first = api.client.post(URL, json=BIG, headers=api.headers(user, "k-mp"))
    second = api.client.post(URL, json=BIG, headers=api.headers(user, "k-mp"))
    assert first.status_code == second.status_code == 201
    assert first.json()["videoId"] == second.json()["videoId"]
    assert [p["partNumber"] for p in second.json()["parts"]] == [1, 2, 3, 4]
    # One multipart upload, presigned twice.
    assert api.storage.names() == ["create_multipart", "presign_parts", "presign_parts"]
    assert {c[2] for c in api.storage.calls if c[0] == "presign_parts"} == {"mpu-1"}
    assert _quota(admin_url, user) == 1


def test_same_key_with_different_body_is_409(api: Api, users: Callable[[], uuid.UUID]) -> None:
    user = users()
    assert api.client.post(URL, json=SMALL, headers=api.headers(user, "k")).status_code == 201
    r = api.client.post(URL, json=_body(title="Otro"), headers=api.headers(user, "k"))
    assert r.status_code == 409
    body = r.json()
    assert body["type"] == "/problems/conflict"
    assert body["errors"] == [
        {
            "rule": "idempotency-key-reused",
            "field": "Idempotency-Key",
        }
    ]


def test_keys_are_scoped_to_the_caller(
    api: Api, users: Callable[[], uuid.UUID], admin_url: str
) -> None:
    a, b = users(), users()
    ra = api.client.post(URL, json=SMALL, headers=api.headers(a, "shared"))
    rb = api.client.post(URL, json=SMALL, headers=api.headers(b, "shared"))
    assert ra.status_code == rb.status_code == 201
    assert ra.json()["videoId"] != rb.json()["videoId"]


def test_omitted_defaults_hash_like_explicit_ones() -> None:
    explicit = CreateUploadRequest.model_validate({**SMALL, "description": ""})
    omitted = CreateUploadRequest.model_validate(
        {k: v for k, v in SMALL.items() if k != "description"}
    )
    assert request_hash(explicit) == request_hash(omitted)
    other = CreateUploadRequest.model_validate({**SMALL, "sizeBytes": 52428801})
    assert request_hash(other) != request_hash(explicit)


def test_replay_after_upload_moved_on_is_409(
    api: Api, users: Callable[[], uuid.UUID], admin_url: str
) -> None:
    user = users()
    vid = api.client.post(URL, json=SMALL, headers=api.headers(user, "k")).json()["videoId"]
    with psycopg.connect(admin_url) as conn:
        conn.execute("UPDATE catalog.videos SET status = 'PROCESSING' WHERE id = %s", (vid,))
    r = api.client.post(URL, json=SMALL, headers=api.headers(user, "k"))
    assert r.status_code == 409
    assert "PENDING_UPLOAD" in r.json()["detail"]


def test_limits_are_checked_before_replay(api: Api, users: Callable[[], uuid.UUID]) -> None:
    user = users()
    assert api.client.post(URL, json=SMALL, headers=api.headers(user, "k")).status_code == 201
    r = api.client.post(URL, json=_body(sizeBytes=2 * 1024**3), headers=api.headers(user, "k"))
    assert r.status_code == 422


# -- daily quota ---------------------------------------------------------------------


def test_sixth_upload_of_the_day_is_429(
    clocked: Api, users: Callable[[], uuid.UUID], admin_url: str, clock: Clock
) -> None:
    user = users()
    for i in range(5):
        r = clocked.client.post(URL, json=SMALL, headers=clocked.headers(user, f"k{i}"))
        assert r.status_code == 201, r.text
    r = clocked.client.post(URL, json=SMALL, headers=clocked.headers(user, "k5"))
    assert r.status_code == 429
    body = r.json()
    assert body["type"] == "/problems/quota-exceeded"
    assert body["detail"] == "The limit is 5 uploads per UTC day."
    # 20:00 UTC: four hours to the next UTC midnight.
    assert r.headers["Retry-After"] == str(4 * 3600)
    assert _videos(admin_url, user) == 5
    # The rejected request left no request row behind, so its key can be used tomorrow.
    assert (
        _count(
            admin_url,
            "SELECT count(*) FROM upload.upload_requests"
            " WHERE user_id = %s AND idempotency_key = 'k5'",
            user,
        )
        == 0
    )

    # Replays still work at the limit: they consume nothing.
    assert (
        clocked.client.post(URL, json=SMALL, headers=clocked.headers(user, "k0")).status_code == 201
    )

    # The next UTC day has a fresh quota.
    clock.now = datetime(2026, 11, 30, 0, 0, 1, tzinfo=UTC)
    assert (
        clocked.client.post(URL, json=SMALL, headers=clocked.headers(user, "k5")).status_code == 201
    )
    assert _quota(admin_url, user) == 6


def test_quota_rejection_aborts_the_multipart_upload(
    issuer: Issuer, database: Database, users: Callable[[], uuid.UUID], admin_url: str
) -> None:
    user = users()
    for api in make_api(issuer, database, {"DAILY_UPLOAD_QUOTA": "1"}):
        assert api.client.post(URL, json=SMALL, headers=api.headers(user, "a")).status_code == 201
        r = api.client.post(URL, json=BIG, headers=api.headers(user, "b"))
        assert r.status_code == 429
        assert api.storage.names() == ["presign_put", "create_multipart", "abort_multipart"]
    assert _videos(admin_url, user) == 1


def test_retry_after_rounds_up_to_whole_seconds() -> None:
    assert seconds_until_utc_midnight(datetime(2026, 11, 29, 23, 59, 59, 500000, tzinfo=UTC)) == 0.5
    assert retry_after(0.5) == {"Retry-After": "1"}
    assert retry_after(3600.2) == {"Retry-After": "3601"}


# -- concurrency ---------------------------------------------------------------------


def test_concurrent_requests_with_one_key_create_one_video(
    database: Database, users: Callable[[], uuid.UUID], admin_url: str
) -> None:
    user = users()
    service = UploadService(database, FakeStorage(), make_settings())
    body = CreateUploadRequest.model_validate(SMALL)
    results: list[str] = []
    errors: list[BaseException] = []
    barrier = threading.Barrier(8)
    lock = threading.Lock()

    def run() -> None:
        barrier.wait()
        try:
            vid = str(service.create(user, "same-key", body).instructions.video_id)
            with lock:
                results.append(vid)
        except BaseException as exc:  # pragma: no cover - reported below
            with lock:
                errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert len(results) == 8 and len(set(results)) == 1
    assert _videos(admin_url, user) == 1
    assert _quota(admin_url, user) == 1


def test_concurrent_requests_with_different_keys_respect_quota(
    database: Database, users: Callable[[], uuid.UUID], admin_url: str
) -> None:
    user = users()
    service = UploadService(database, FakeStorage(), make_settings())
    body = CreateUploadRequest.model_validate(SMALL)
    statuses: list[int] = []
    barrier = threading.Barrier(10)
    lock = threading.Lock()

    def run(i: int) -> None:
        barrier.wait()
        try:
            service.create(user, f"key-{i}", body)
            code = 201
        except ProblemError as exc:
            code = exc.status
        with lock:
            statuses.append(code)

    threads = [threading.Thread(target=run, args=(i,)) for i in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(statuses) == [201] * 5 + [429] * 5
    assert _videos(admin_url, user) == 5
    assert _quota(admin_url, user) == 5

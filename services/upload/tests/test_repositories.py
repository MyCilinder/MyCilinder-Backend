"""Repository tests against the Compose Postgres, as the ``upload_svc`` role, so the
grants are exercised too. Every test uses random ids and removes its rows afterwards
through the superuser connection (``upload_svc`` may not delete videos)."""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable, Iterator
from datetime import date

import psycopg
import pytest

from app.db import Database
from app.repositories import idempotency, quota, videos
from app.repositories.idempotency import UploadRequest
from app.repositories.videos import NewVideo

pytestmark = pytest.mark.db

HASH = "a" * 64


@pytest.fixture
def cleanup(admin_url: str) -> Iterator[Callable[[uuid.UUID], None]]:
    users: list[uuid.UUID] = []
    yield users.append
    with psycopg.connect(admin_url) as conn:
        for u in users:
            conn.execute("DELETE FROM upload.upload_requests WHERE user_id = %s", (u,))
            conn.execute("DELETE FROM upload.daily_quota WHERE user_id = %s", (u,))
            conn.execute("DELETE FROM catalog.videos WHERE owner_id = %s", (u,))


def _request(user: uuid.UUID, key: str = "k1", *, parts: int | None = None) -> UploadRequest:
    return UploadRequest(
        user_id=user,
        video_id=uuid.uuid4(),
        idempotency_key=key,
        request_hash=HASH,
        content_type="video/mp4",
        size_bytes=1234,
        part_count=parts,
        multipart_upload_id=None,
    )


def _video(user: uuid.UUID, vid: uuid.UUID) -> NewVideo:
    return NewVideo(
        id=vid,
        owner_id=user,
        title="Mi video",
        description="",
        content_type="video/mp4",
        size_bytes=1234,
        duration_seconds=None,
    )


def test_quota_stops_at_limit(database: Database, cleanup: Callable[[uuid.UUID], None]) -> None:
    user = uuid.uuid4()
    cleanup(user)
    day = date(2026, 11, 29)
    with database.transaction() as conn:
        results = [quota.consume(conn, user, day, 3) for _ in range(5)]
        assert results == [True, True, True, False, False]
        assert quota.used(conn, user, day) == 3
        # Another day has its own counter.
        assert quota.consume(conn, user, date(2026, 11, 30), 3)


def test_quota_is_atomic_under_concurrency(
    database: Database, cleanup: Callable[[uuid.UUID], None]
) -> None:
    user = uuid.uuid4()
    cleanup(user)
    day = date(2026, 11, 29)
    granted: list[bool] = []
    lock = threading.Lock()

    def worker() -> None:
        with database.transaction() as conn:
            ok = quota.consume(conn, user, day, 5)
        with lock:
            granted.append(ok)

    threads = [threading.Thread(target=worker) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert granted.count(True) == 5
    with database.transaction() as conn:
        assert quota.used(conn, user, day) == 5


def test_rolled_back_quota_is_not_consumed(
    database: Database, cleanup: Callable[[uuid.UUID], None]
) -> None:
    user = uuid.uuid4()
    cleanup(user)
    day = date(2026, 11, 29)
    with pytest.raises(RuntimeError), database.transaction() as conn:
        assert quota.consume(conn, user, day, 5)
        raise RuntimeError("later step failed")
    with database.transaction() as conn:
        assert quota.used(conn, user, day) == 0


def test_request_insert_find_and_key_conflict(
    database: Database, cleanup: Callable[[uuid.UUID], None]
) -> None:
    user = uuid.uuid4()
    cleanup(user)
    req = _request(user, parts=3)
    with database.transaction() as conn:
        assert idempotency.insert(conn, req)
        # Same user and key: no second row.
        assert not idempotency.insert(conn, _request(user))
        # Same key for another user is fine (keys are scoped to the caller).
        other = uuid.uuid4()
        cleanup(other)
        assert idempotency.insert(conn, _request(other))

        idempotency.set_multipart_upload_id(conn, req.video_id, "mpu-1")
        by_key = idempotency.find_by_key(conn, user, "k1")
        by_video = idempotency.find_by_video(conn, req.video_id)
    assert by_key is not None and by_key == by_video
    assert by_key.video_id == req.video_id
    assert by_key.part_count == 3 and by_key.is_multipart
    assert by_key.multipart_upload_id == "mpu-1"
    assert by_key.created_at is not None


def test_multipart_id_requires_part_count(
    database: Database, cleanup: Callable[[uuid.UUID], None]
) -> None:
    user = uuid.uuid4()
    cleanup(user)
    req = _request(user)  # single PUT
    with pytest.raises(psycopg.errors.CheckViolation), database.transaction() as conn:
        idempotency.insert(conn, req)
        idempotency.set_multipart_upload_id(conn, req.video_id, "mpu-x")


def test_video_insert_and_visibility_under_upload_grants(
    database: Database, cleanup: Callable[[uuid.UUID], None]
) -> None:
    user = uuid.uuid4()
    cleanup(user)
    vid = uuid.uuid4()
    with database.transaction() as conn:
        videos.insert(conn, _video(user, vid))
        seen = videos.visibility(conn, vid)
        assert videos.visibility(conn, uuid.uuid4()) is None
    assert seen == videos.VideoVisibility(id=vid, owner_id=user, status="PENDING_UPLOAD")


def test_upload_role_cannot_read_or_change_videos(
    database: Database, cleanup: Callable[[uuid.UUID], None]
) -> None:
    user = uuid.uuid4()
    cleanup(user)
    vid = uuid.uuid4()
    with database.transaction() as conn:
        videos.insert(conn, _video(user, vid))
    with pytest.raises(psycopg.errors.InsufficientPrivilege), database.transaction() as conn:
        conn.execute("UPDATE catalog.videos SET status = 'READY' WHERE id = %s", (vid,))
    with pytest.raises(psycopg.errors.InsufficientPrivilege), database.transaction() as conn:
        conn.execute("SELECT title FROM catalog.videos WHERE id = %s", (vid,))

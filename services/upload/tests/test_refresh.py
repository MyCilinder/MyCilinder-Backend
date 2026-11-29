"""``POST /uploads/{videoId}/urls``: fresh upload URLs for a ``PENDING_UPLOAD`` video
(UC-03 4a, 4b, FR-UP-09), against the Compose Postgres with a fake S3 (marker ``db``)."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from typing import Any

import psycopg
import pytest

from app.db import Database
from tests.conftest import Api, make_api
from tests.fakes import Issuer
from tests.test_create import SMALL, URL, _body

BIG = _body(sizeBytes=200 * 1024 * 1024)  # 4 parts


def _urls(video_id: str) -> str:
    return f"{URL}/{video_id}/urls"


def _create(api: Api, user: uuid.UUID, body: dict[str, Any] = SMALL, key: str = "k") -> str:
    r = api.client.post(URL, json=body, headers=api.headers(user, key))
    assert r.status_code == 201, r.text
    return str(r.json()["videoId"])


def _set_status(admin_url: str, video_id: str, status: str) -> None:
    with psycopg.connect(admin_url) as conn:
        conn.execute("UPDATE catalog.videos SET status = %s WHERE id = %s", (status, video_id))


# -- before any query ----------------------------------------------------------------


def test_requires_a_token(offline_api: Api) -> None:
    r = offline_api.client.post(_urls(str(uuid.uuid4())))
    assert r.status_code == 401


def test_video_id_must_be_a_uuid(offline_api: Api) -> None:
    r = offline_api.client.post(_urls("not-a-uuid"), headers=offline_api.headers(uuid.uuid4()))
    assert r.status_code == 400
    assert r.json()["errors"][0] == {
        "rule": "format",
        "field": "videoId",
        "message": r.json()["errors"][0]["message"],
    }


@pytest.mark.parametrize(
    "body",
    [
        {"partNumbers": []},
        {"partNumbers": [0]},
        {"partNumbers": [10001]},
        {"partNumbers": [1, 1]},
        {"partNumbers": ["1"]},
        {"other": 1},
    ],
)
def test_malformed_body_is_400(offline_api: Api, body: dict[str, Any]) -> None:
    r = offline_api.client.post(
        _urls(str(uuid.uuid4())), json=body, headers=offline_api.headers(uuid.uuid4())
    )
    assert r.status_code == 400, r.text
    assert r.json()["type"] == "/problems/validation-error"


# -- with the database ---------------------------------------------------------------


@pytest.mark.db
def test_single_put_gets_a_fresh_url(
    api: Api, users: Callable[[], uuid.UUID], admin_url: str
) -> None:
    user = users()
    vid = _create(api, user)
    r = api.client.post(_urls(vid), headers=api.headers(user))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["videoId"] == vid
    assert body["method"] == "PUT"
    assert body["requiredHeaders"] == {"Content-Type": "video/mp4", "Content-Length": "52428800"}
    assert r.headers["Cache-Control"] == "no-store"
    assert api.storage.names() == ["presign_put", "presign_put"]
    # No quota for re-signing.
    with psycopg.connect(admin_url) as conn:
        row = conn.execute(
            "SELECT uploads FROM upload.daily_quota WHERE user_id = %s", (user,)
        ).fetchone()
    assert row == (1,)


@pytest.mark.db
def test_multipart_every_part_or_a_subset(api: Api, users: Callable[[], uuid.UUID]) -> None:
    user = users()
    vid = _create(api, user, BIG)

    all_parts = api.client.post(_urls(vid), headers=api.headers(user))
    assert all_parts.status_code == 200
    assert [p["partNumber"] for p in all_parts.json()["parts"]] == [1, 2, 3, 4]
    assert all_parts.json()["partSizeBytes"] == 64 * 1024 * 1024

    subset = api.client.post(_urls(vid), json={"partNumbers": [4, 2]}, headers=api.headers(user))
    assert subset.status_code == 200
    assert [p["partNumber"] for p in subset.json()["parts"]] == [2, 4]
    # Same multipart upload every time.
    presigned = [c for c in api.storage.calls if c[0] == "presign_parts"]
    assert {c[2] for c in presigned} == {"mpu-1"}


@pytest.mark.db
def test_unknown_video_is_404(api: Api, users: Callable[[], uuid.UUID]) -> None:
    r = api.client.post(_urls(str(uuid.uuid4())), headers=api.headers(users()))
    assert r.status_code == 404
    assert r.json()["type"] == "/problems/not-found"


@pytest.mark.db
def test_someone_elses_video_is_403(api: Api, users: Callable[[], uuid.UUID]) -> None:
    owner, other = users(), users()
    vid = _create(api, owner)
    r = api.client.post(_urls(vid), headers=api.headers(other))
    assert r.status_code == 403
    assert r.json()["type"] == "/problems/forbidden"
    assert api.storage.names() == ["presign_put"]  # nothing signed for the intruder


@pytest.mark.db
@pytest.mark.parametrize("status", ["PROCESSING", "READY", "EXPIRED", "FAILED", "DELETED"])
def test_not_pending_is_409(
    api: Api, users: Callable[[], uuid.UUID], admin_url: str, status: str
) -> None:
    user = users()
    vid = _create(api, user)
    _set_status(admin_url, vid, status)
    r = api.client.post(_urls(vid), headers=api.headers(user))
    assert r.status_code == 409
    assert status in r.json()["detail"]


@pytest.mark.db
def test_part_numbers_on_a_single_put_is_400(api: Api, users: Callable[[], uuid.UUID]) -> None:
    user = users()
    vid = _create(api, user)
    r = api.client.post(_urls(vid), json={"partNumbers": [1]}, headers=api.headers(user))
    assert r.status_code == 400
    assert r.json()["errors"][0]["rule"] == "part-number"


@pytest.mark.db
def test_part_numbers_beyond_the_upload_is_400(api: Api, users: Callable[[], uuid.UUID]) -> None:
    user = users()
    vid = _create(api, user, BIG)
    r = api.client.post(_urls(vid), json={"partNumbers": [4, 5]}, headers=api.headers(user))
    assert r.status_code == 400
    assert "4 parts" in r.json()["detail"]


@pytest.mark.db
def test_pending_video_without_an_upload_is_409(
    api: Api, users: Callable[[], uuid.UUID], admin_url: str
) -> None:
    user = users()
    vid = uuid.uuid4()
    with psycopg.connect(admin_url) as conn:
        conn.execute(
            "INSERT INTO catalog.videos (id, owner_id, title, content_type, size_bytes)"
            " VALUES (%s, %s, 'seeded', 'video/mp4', 10)",
            (vid, user),
        )
    r = api.client.post(_urls(str(vid)), headers=api.headers(user))
    assert r.status_code == 409


@pytest.fixture
def write_limited(
    issuer: Issuer, database: Database, users: Callable[[], uuid.UUID]
) -> Iterator[Api]:
    yield from make_api(issuer, database, {"RATE_WRITES_PER_MIN": "2"})


@pytest.mark.db
def test_refresh_is_rate_limited(write_limited: Api, users: Callable[[], uuid.UUID]) -> None:
    api = write_limited
    user = users()
    vid = _create(api, user)
    codes = [api.client.post(_urls(vid), headers=api.headers(user)).status_code for _ in range(3)]
    assert codes == [200, 200, 429]

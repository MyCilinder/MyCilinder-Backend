"""``POST /uploads/{videoId}/complete`` (FR-UP-05), against the Compose Postgres with a fake
S3 that can be told to fail like S3 does (marker ``db`` unless noted)."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from app.storage.presigner import (
    CompletedPart,
    InvalidPartsError,
    StorageError,
    UploadNotFoundError,
)
from tests.conftest import Api
from tests.test_create import SMALL, URL, _body
from tests.test_refresh import BIG, _create, _set_status

PARTS = {"parts": [{"partNumber": n, "eTag": f'"etag-{n}"'} for n in (1, 2, 3, 4)]}


def _complete(video_id: str) -> str:
    return f"{URL}/{video_id}/complete"


# -- before any query ----------------------------------------------------------------


def test_requires_a_token(offline_api: Api) -> None:
    assert offline_api.client.post(_complete(str(uuid.uuid4())), json=PARTS).status_code == 401


@pytest.mark.parametrize(
    "body",
    [
        None,
        {},
        {"parts": []},
        {"parts": [{"partNumber": 1}]},
        {"parts": [{"partNumber": 1, "eTag": ""}]},
        {"parts": [{"partNumber": 0, "eTag": '"x"'}]},
        {"parts": [{"partNumber": 1, "eTag": '"x"', "size": 3}]},
    ],
)
def test_malformed_body_is_400(offline_api: Api, body: Any) -> None:
    r = offline_api.client.post(
        _complete(str(uuid.uuid4())), json=body, headers=offline_api.headers(uuid.uuid4())
    )
    assert r.status_code == 400, r.text


# -- with the database ---------------------------------------------------------------


@pytest.mark.db
def test_completes_the_multipart_upload(api: Api, users: Callable[[], uuid.UUID]) -> None:
    user = users()
    vid = _create(api, user, BIG)
    r = api.client.post(_complete(vid), json=PARTS, headers=api.headers(user))
    assert r.status_code == 204, r.text
    assert r.content == b""
    call = api.storage.calls[-1]
    assert call[:3] == ("complete_multipart", uuid.UUID(vid), "mpu-1")
    assert call[3] == [CompletedPart(n, f'"etag-{n}"') for n in (1, 2, 3, 4)]


@pytest.mark.db
def test_single_put_upload_is_409(api: Api, users: Callable[[], uuid.UUID]) -> None:
    user = users()
    vid = _create(api, user, SMALL)
    r = api.client.post(_complete(vid), json=PARTS, headers=api.headers(user))
    assert r.status_code == 409
    assert "multipart" in r.json()["detail"]


@pytest.mark.db
def test_not_pending_is_409(api: Api, users: Callable[[], uuid.UUID], admin_url: str) -> None:
    user = users()
    vid = _create(api, user, BIG)
    _set_status(admin_url, vid, "PROCESSING")
    r = api.client.post(_complete(vid), json=PARTS, headers=api.headers(user))
    assert r.status_code == 409
    assert "complete_multipart" not in api.storage.names()


@pytest.mark.db
def test_owner_only(api: Api, users: Callable[[], uuid.UUID]) -> None:
    owner, other = users(), users()
    vid = _create(api, owner, BIG)
    assert (
        api.client.post(_complete(vid), json=PARTS, headers=api.headers(other)).status_code == 403
    )
    assert (
        api.client.post(
            _complete(str(uuid.uuid4())), json=PARTS, headers=api.headers(owner)
        ).status_code
        == 404
    )


@pytest.mark.db
@pytest.mark.parametrize(
    "numbers", [[2, 1, 3, 4], [1, 1, 2, 3], [1, 2, 3, 5]], ids=["order", "duplicate", "range"]
)
def test_bad_part_list_is_400_before_calling_s3(
    api: Api, users: Callable[[], uuid.UUID], numbers: list[int]
) -> None:
    user = users()
    vid = _create(api, user, BIG)
    body = {"parts": [{"partNumber": n, "eTag": '"e"'} for n in numbers]}
    r = api.client.post(_complete(vid), json=body, headers=api.headers(user))
    assert r.status_code == 400
    assert r.json()["errors"][0]["rule"] == "part-number"
    assert "complete_multipart" not in api.storage.names()


@pytest.mark.db
@pytest.mark.parametrize(
    ("code", "rule"),
    [
        ("InvalidPart", "invalid-part"),
        ("InvalidPartOrder", "part-order"),
        ("EntityTooSmall", "part-too-small"),
    ],
)
def test_s3_rejections_are_400(
    api: Api, users: Callable[[], uuid.UUID], code: str, rule: str
) -> None:
    user = users()
    vid = _create(api, user, BIG)
    api.storage.complete_error = InvalidPartsError(code, "S3 says no")
    r = api.client.post(_complete(vid), json=PARTS, headers=api.headers(user))
    assert r.status_code == 400
    body = r.json()
    assert body["errors"] == [{"rule": rule, "field": "parts"}]
    assert code in body["detail"]


@pytest.mark.db
def test_upload_gone_in_s3_is_409(api: Api, users: Callable[[], uuid.UUID]) -> None:
    user = users()
    vid = _create(api, user, BIG)
    api.storage.complete_error = UploadNotFoundError("NoSuchUpload")
    r = api.client.post(_complete(vid), json=PARTS, headers=api.headers(user))
    assert r.status_code == 409


@pytest.mark.db
def test_s3_unavailable_is_503(api: Api, users: Callable[[], uuid.UUID]) -> None:
    user = users()
    vid = _create(api, user, BIG)
    api.storage.complete_error = StorageError("complete multipart upload: InternalError")
    r = api.client.post(_complete(vid), json=PARTS, headers=api.headers(user))
    assert r.status_code == 503
    assert r.json()["type"] == "/problems/unavailable"
    assert r.headers["Retry-After"] == "5"


@pytest.mark.db
def test_completing_does_not_change_the_video(
    api: Api, users: Callable[[], uuid.UUID], admin_url: str
) -> None:
    # Upload never changes the status: Catalog moves it to PROCESSING on video.processing.
    user = users()
    vid = _create(api, user, _body(sizeBytes=300 * 1024 * 1024))
    body = {"parts": [{"partNumber": n, "eTag": '"e"'} for n in range(1, 6)]}
    assert api.client.post(_complete(vid), json=body, headers=api.headers(user)).status_code == 204
    with psycopg.connect(admin_url) as conn:
        row = conn.execute(
            "SELECT status::text FROM catalog.videos WHERE id = %s", (vid,)
        ).fetchone()
    assert row == ("PENDING_UPLOAD",)

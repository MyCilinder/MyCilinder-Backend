"""``POST /uploads``: authentication, validation, BR-LIM, and the happy path.

Requests rejected before any query run without a database (``offline_api``). The others
use the Compose Postgres as ``upload_svc`` and a fake S3 (``api``, marker ``db``).
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import psycopg
import pytest

from app.config import MIB
from tests.conftest import Api

URL = "/api/v1/uploads"
SMALL = {
    "title": "Mi primer video",
    "description": "Un recorrido por el campus del ITESO.",
    "fileName": "campus.mp4",
    "contentType": "video/mp4",
    "sizeBytes": 52428800,
    "durationSeconds": 95,
}


def _body(**changes: Any) -> dict[str, Any]:
    body = {**SMALL, **changes}
    return {k: v for k, v in body.items() if v is not None}


# -- 401 ------------------------------------------------------------------------------


def test_missing_token_is_401(offline_api: Api) -> None:
    r = offline_api.client.post(URL, json=SMALL, headers={"Idempotency-Key": "k"})
    assert r.status_code == 401
    assert r.headers["WWW-Authenticate"] == "Bearer"
    assert r.json()["type"] == "/problems/unauthenticated"


@pytest.mark.parametrize(
    "kwargs", [{"ttl": -120}, {"token_use": "id"}, {"client_id": "other-client"}]
)
def test_invalid_token_is_401(offline_api: Api, kwargs: dict[str, Any]) -> None:
    token = offline_api.issuer.token(uuid.uuid4(), **kwargs)
    r = offline_api.client.post(
        URL, json=SMALL, headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "k"}
    )
    assert r.status_code == 401
    assert r.headers["WWW-Authenticate"] == 'Bearer error="invalid_token"'


def test_authentication_comes_before_validation(offline_api: Api) -> None:
    r = offline_api.client.post(URL, json={"title": ""})
    assert r.status_code == 401


# -- 400 ------------------------------------------------------------------------------


def _rules(r: Any) -> set[tuple[str | None, str]]:
    return {(e.get("field"), e["rule"]) for e in r.json()["errors"]}


def test_idempotency_key_is_required(offline_api: Api) -> None:
    r = offline_api.client.post(URL, json=SMALL, headers=offline_api.headers(uuid.uuid4()))
    assert r.status_code == 400
    assert ("Idempotency-Key", "required") in _rules(r)


def test_idempotency_key_too_long(offline_api: Api) -> None:
    r = offline_api.client.post(
        URL, json=SMALL, headers=offline_api.headers(uuid.uuid4(), "k" * 256)
    )
    assert r.status_code == 400
    assert ("Idempotency-Key", "length") in _rules(r)


@pytest.mark.parametrize(
    ("changes", "field", "rule"),
    [
        ({"title": ""}, "title", "length"),
        ({"title": "x" * 101}, "title", "length"),
        ({"title": "   "}, "title", "length"),
        ({"description": "x" * 5001}, "description", "length"),
        ({"fileName": ""}, "fileName", "length"),
        ({"sizeBytes": 0}, "sizeBytes", "range"),
        ({"sizeBytes": "100"}, "sizeBytes", "type"),
        ({"durationSeconds": 0}, "durationSeconds", "range"),
        ({"extra": True}, "extra", "unknown-field"),
    ],
)
def test_malformed_body_is_400(
    offline_api: Api, changes: dict[str, Any], field: str, rule: str
) -> None:
    r = offline_api.client.post(
        URL, json=_body(**changes), headers=offline_api.headers(uuid.uuid4(), "k")
    )
    assert r.status_code == 400, r.text
    assert r.json()["type"] == "/problems/validation-error"
    assert (field, rule) in _rules(r)


def test_missing_required_fields(offline_api: Api) -> None:
    r = offline_api.client.post(URL, json={}, headers=offline_api.headers(uuid.uuid4(), "k"))
    assert r.status_code == 400
    found = _rules(r)
    for name in ("title", "fileName", "contentType", "sizeBytes"):
        assert (name, "required") in found


# -- 422 ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "field", "rule"),
    [
        ({"contentType": "video/x-msvideo"}, "contentType", "unsupported-format"),
        ({"sizeBytes": 1024**3 + 1}, "sizeBytes", "max-file-size"),
        ({"durationSeconds": 601}, "durationSeconds", "max-duration"),
    ],
)
def test_limits_are_422(offline_api: Api, changes: dict[str, Any], field: str, rule: str) -> None:
    r = offline_api.client.post(
        URL, json=_body(**changes), headers=offline_api.headers(uuid.uuid4(), "k")
    )
    assert r.status_code == 422, r.text
    body = r.json()
    assert body["type"] == "/problems/limit-exceeded"
    assert body["errors"][0]["rule"] == rule
    assert body["errors"][0]["field"] == field
    assert field in body["detail"]


def test_every_violated_limit_is_listed(offline_api: Api) -> None:
    r = offline_api.client.post(
        URL,
        json=_body(contentType="video/avi", sizeBytes=2 * 1024**3, durationSeconds=900),
        headers=offline_api.headers(uuid.uuid4(), "k"),
    )
    assert r.status_code == 422
    assert [e["rule"] for e in r.json()["errors"]] == [
        "unsupported-format",
        "max-file-size",
        "max-duration",
    ]


# -- 201 ------------------------------------------------------------------------------


def _video_row(admin_url: str, video_id: str) -> dict[str, Any] | None:
    with psycopg.connect(admin_url, row_factory=psycopg.rows.dict_row) as conn:
        return conn.execute(
            "SELECT owner_id, title, description, status::text AS status, content_type,"
            " size_bytes, duration_seconds FROM catalog.videos WHERE id = %s",
            (video_id,),
        ).fetchone()


@pytest.mark.db
def test_single_put_upload(api: Api, users: Callable[[], uuid.UUID], admin_url: str) -> None:
    user = users()
    before = datetime.now().astimezone()
    r = api.client.post(URL, json=SMALL, headers=api.headers(user, "key-1"))
    assert r.status_code == 201, r.text
    body = r.json()
    vid = body["videoId"]
    assert uuid.UUID(vid).version == 4
    assert body["method"] == "PUT"
    assert body["uploadUrl"] == f"https://raw.test/raw/{vid}/source?sig=put"
    assert body["requiredHeaders"] == {"Content-Type": "video/mp4", "Content-Length": "52428800"}
    assert set(body) == {"videoId", "method", "uploadUrl", "requiredHeaders", "expiresAt"}
    expires = datetime.fromisoformat(body["expiresAt"])
    assert body["expiresAt"].endswith("Z")
    assert timedelta(minutes=14) < expires - before < timedelta(minutes=16)
    assert r.headers["Location"] == f"/api/v1/videos/{vid}"
    assert r.headers["Cache-Control"] == "no-store"
    assert api.storage.names() == ["presign_put"]

    assert _video_row(admin_url, vid) == {
        "owner_id": user,
        "title": "Mi primer video",
        "description": "Un recorrido por el campus del ITESO.",
        "status": "PENDING_UPLOAD",
        "content_type": "video/mp4",
        "size_bytes": 52428800,
        "duration_seconds": 95,
    }
    with psycopg.connect(admin_url) as conn:
        req = conn.execute(
            "SELECT idempotency_key, part_count, multipart_upload_id, length(request_hash)"
            " FROM upload.upload_requests WHERE video_id = %s",
            (vid,),
        ).fetchone()
        used = conn.execute(
            "SELECT uploads FROM upload.daily_quota WHERE user_id = %s", (user,)
        ).fetchone()
    assert req == ("key-1", None, None, 64)
    assert used == (1,)


@pytest.mark.db
def test_multipart_upload(api: Api, users: Callable[[], uuid.UUID], admin_url: str) -> None:
    user = users()
    size = 1024**3  # 16 parts of 64 MiB
    r = api.client.post(
        URL,
        json=_body(sizeBytes=size, durationSeconds=None, description=None),
        headers=api.headers(user, "key-mp"),
    )
    assert r.status_code == 201, r.text
    body = r.json()
    vid = body["videoId"]
    assert body["method"] == "MULTIPART"
    assert body["partSizeBytes"] == 64 * MIB
    assert [p["partNumber"] for p in body["parts"]] == list(range(1, 17))
    assert "uploadId=mpu-1" in body["parts"][0]["url"]
    assert set(body) == {"videoId", "method", "partSizeBytes", "parts", "expiresAt"}
    assert api.storage.names() == ["create_multipart", "presign_parts"]

    row = _video_row(admin_url, vid)
    assert row is not None
    assert (row["description"], row["duration_seconds"], row["size_bytes"]) == ("", None, size)
    with psycopg.connect(admin_url) as conn:
        req = conn.execute(
            "SELECT part_count, multipart_upload_id FROM upload.upload_requests"
            " WHERE video_id = %s",
            (vid,),
        ).fetchone()
    assert req == (16, "mpu-1")


@pytest.mark.db
def test_boundary_100_mib_is_single_put(api: Api, users: Callable[[], uuid.UUID]) -> None:
    user = users()
    r1 = api.client.post(URL, json=_body(sizeBytes=100 * MIB), headers=api.headers(user, "a"))
    r2 = api.client.post(URL, json=_body(sizeBytes=100 * MIB + 1), headers=api.headers(user, "b"))
    assert (r1.json()["method"], r2.json()["method"]) == ("PUT", "MULTIPART")
    assert len(r2.json()["parts"]) == 2

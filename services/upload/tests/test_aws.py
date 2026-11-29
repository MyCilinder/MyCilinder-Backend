"""Integration tests against the AWS dev stack (raw bucket). Run on purpose:

    cd services/upload && .venv/bin/pytest -m aws

Values come from the environment, or from services/upload/.env (values already in the
environment win). Objects are written under ``upload-tests/`` instead of ``raw/``: the raw
bucket's ``ObjectCreated`` notification is filtered on ``raw/`` (Interface Design §2.1), so
these tests never put a job on the shared transcode queue. Every object and multipart
upload is removed afterwards.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.config import MIB, Settings
from app.storage.presigner import CompletedPart, InvalidPartsError, Presigner, make_client
from mycilinder.config import Loader

pytestmark = pytest.mark.aws

ENV_FILE = Path(__file__).resolve().parents[1] / ".env"
TEST_PREFIX = "upload-tests"


def _env() -> dict[str, str]:
    values: dict[str, str] = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, _, value = line.partition("=")
                values[key.strip()] = value.strip()
    values.update(os.environ)
    values["RAW_KEY_PREFIX"] = TEST_PREFIX
    values["ORIGIN_VERIFY_ENABLED"] = "false"
    return values


@pytest.fixture(scope="module")
def settings() -> Settings:
    env = _env()
    for key in ("AWS_PROFILE", "AWS_REGION"):
        if env.get(key):
            os.environ.setdefault(key, env[key])
    try:
        return Settings.load(Loader.from_mapping(env))
    except Exception as exc:
        pytest.skip(f"dev stack not configured: {exc}")


@pytest.fixture(scope="module")
def s3(settings: Settings) -> Any:
    return make_client(settings)


@pytest.fixture
def video(s3: Any, settings: Settings) -> Iterator[uuid.UUID]:
    """A random video id whose test object is removed afterwards."""
    vid = uuid.uuid4()
    yield vid
    s3.delete_object(Bucket=settings.raw_bucket, Key=f"{TEST_PREFIX}/{vid}/source")


@pytest.fixture
def opened(s3: Any, settings: Settings, video: uuid.UUID) -> Iterator[list[str]]:
    """Multipart upload ids to abort afterwards. Tracked here because the dev user may
    not list multipart uploads; aborting a completed upload is a harmless 404."""
    ids: list[str] = []
    yield ids
    for upload_id in ids:
        Presigner(s3, settings).abort_multipart(video, upload_id)


def test_presigned_put_accepts_declared_file_only(
    s3: Any, settings: Settings, video: uuid.UUID
) -> None:
    presigner = Presigner(s3, settings)
    body = os.urandom(4096)
    url = presigner.presign_put(video, "video/mp4", len(body))

    # Wrong Content-Type and wrong length are both refused by S3.
    wrong_type = httpx.put(url, content=body, headers={"Content-Type": "video/webm"})
    assert wrong_type.status_code == 403
    wrong_length = httpx.put(url, content=body[:-1], headers={"Content-Type": "video/mp4"})
    assert wrong_length.status_code == 403

    ok = httpx.put(url, content=body, headers={"Content-Type": "video/mp4"})
    assert ok.status_code == 200, ok.text
    head = s3.head_object(Bucket=settings.raw_bucket, Key=presigner.key(video))
    assert head["ContentLength"] == len(body)
    assert head["ContentType"] == "video/mp4"


def test_multipart_upload_round_trip(
    s3: Any, settings: Settings, video: uuid.UUID, opened: list[str]
) -> None:
    presigner = Presigner(s3, settings)
    first = os.urandom(5 * MIB)  # every part but the last must be at least 5 MiB
    last = os.urandom(1024)
    upload_id = presigner.create_multipart(video, "video/mp4")
    opened.append(upload_id)

    etags = []
    for number, url in presigner.presign_parts(video, upload_id, [1, 2]):
        r = httpx.put(url, content=first if number == 1 else last, timeout=60)
        assert r.status_code == 200, r.text
        etags.append(CompletedPart(number, r.headers["ETag"]))

    # A wrong ETag is the client's fault: 400, and the upload stays open.
    with pytest.raises(InvalidPartsError):
        presigner.complete_multipart(video, upload_id, [etags[0], CompletedPart(2, '"0"')])

    presigner.complete_multipart(video, upload_id, etags)
    head = s3.head_object(Bucket=settings.raw_bucket, Key=presigner.key(video))
    assert head["ContentLength"] == len(first) + len(last)
    assert head["ContentType"] == "video/mp4"


@pytest.fixture
def service_api(s3: Any, settings: Settings) -> Iterator[tuple[Any, Any, list[uuid.UUID]]]:
    """The HTTP API with the real presigner (test prefix), the Compose Postgres and a
    local token issuer. Skips when the Compose stack is not running."""
    import fakeredis
    from fastapi.testclient import TestClient

    from app.main import create_app
    from app.web.auth import CognitoVerifier
    from tests.conftest import TEST_ADMIN_DATABASE_URL, TEST_DATABASE_URL, _reachable
    from tests.fakes import Issuer

    if not _reachable(TEST_DATABASE_URL):
        pytest.skip("Compose Postgres not reachable")
    issuer = Issuer()
    app_settings = Settings.load(
        Loader.from_mapping(
            {
                **_env(),
                "DATABASE_URL": TEST_DATABASE_URL,
                "COGNITO_ISSUER": issuer.url,
                "COGNITO_CLIENT_ID": issuer.client_id,
                "RATE_UPLOADS_PER_MIN": "100",
                # Small parts so the test uploads a few MiB, not 64 MiB per part.
                "SINGLE_PUT_MAX_BYTES": str(5 * MIB),
                "PART_SIZE_BYTES": str(5 * MIB),
            }
        )
    )
    app = create_app(
        app_settings,
        storage=Presigner(s3, app_settings),
        verifier=CognitoVerifier(
            issuer=issuer.url, jwks_url=issuer.jwks_url, client_id=issuer.client_id
        ),
        redis_client=fakeredis.FakeRedis(),
    )
    users: list[uuid.UUID] = []
    with TestClient(app) as client:
        yield client, issuer, users
    issuer.close()
    import psycopg

    with psycopg.connect(TEST_ADMIN_DATABASE_URL) as conn:
        for u in users:
            rows = conn.execute(
                "SELECT video_id FROM upload.upload_requests WHERE user_id = %s", (u,)
            ).fetchall()
            for (vid,) in rows:
                s3.delete_object(Bucket=settings.raw_bucket, Key=f"{TEST_PREFIX}/{vid}/source")
            conn.execute("DELETE FROM upload.upload_requests WHERE user_id = %s", (u,))
            conn.execute("DELETE FROM upload.daily_quota WHERE user_id = %s", (u,))
            conn.execute("DELETE FROM catalog.videos WHERE owner_id = %s", (u,))


def test_http_flow_put_and_multipart(
    s3: Any, settings: Settings, service_api: tuple[Any, Any, list[uuid.UUID]]
) -> None:
    client, issuer, users = service_api
    user = uuid.uuid4()
    users.append(user)
    auth = {"Authorization": f"Bearer {issuer.token(user)}"}

    # Single PUT through the API's instructions.
    small = os.urandom(64 * 1024)
    r = client.post(
        "/api/v1/uploads",
        json={
            "title": "aws test put",
            "fileName": "a.mp4",
            "contentType": "video/mp4",
            "sizeBytes": len(small),
        },
        headers={**auth, "Idempotency-Key": "put"},
    )
    assert r.status_code == 201, r.text
    ins = r.json()
    put = httpx.put(ins["uploadUrl"], content=small, headers=ins["requiredHeaders"])
    assert put.status_code == 200, put.text

    # Multipart: 2 parts of 5 MiB + remainder, then /complete.
    size = 10 * MIB + 2048
    data = os.urandom(size)
    r = client.post(
        "/api/v1/uploads",
        json={
            "title": "aws test multipart",
            "fileName": "b.mp4",
            "contentType": "video/mp4",
            "sizeBytes": size,
        },
        headers={**auth, "Idempotency-Key": "mp"},
    )
    assert r.status_code == 201, r.text
    ins = r.json()
    assert ins["method"] == "MULTIPART" and len(ins["parts"]) == 3
    part = ins["partSizeBytes"]
    done = []
    for p in ins["parts"]:
        n = p["partNumber"]
        resp = httpx.put(p["url"], content=data[(n - 1) * part : n * part], timeout=60)
        assert resp.status_code == 200, resp.text
        done.append({"partNumber": n, "eTag": resp.headers["ETag"]})

    # A wrong ETag is rejected by S3 and reported as 400; the upload stays open.
    bad = [*done[:2], {"partNumber": 3, "eTag": '"00000000000000000000000000000000"'}]
    r = client.post(f"/api/v1/uploads/{ins['videoId']}/complete", json={"parts": bad}, headers=auth)
    assert r.status_code == 400, r.text

    r = client.post(
        f"/api/v1/uploads/{ins['videoId']}/complete", json={"parts": done}, headers=auth
    )
    assert r.status_code == 204, r.text
    head = s3.head_object(Bucket=settings.raw_bucket, Key=f"{TEST_PREFIX}/{ins['videoId']}/source")
    assert head["ContentLength"] == size

    # Retrying the same completion (for example after a lost response) succeeds again:
    # S3 answers CompleteMultipartUpload idempotently while the video is still pending.
    r = client.post(
        f"/api/v1/uploads/{ins['videoId']}/complete", json={"parts": done}, headers=auth
    )
    assert r.status_code == 204, r.text

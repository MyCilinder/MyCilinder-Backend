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

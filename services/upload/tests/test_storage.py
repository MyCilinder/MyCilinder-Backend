from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from urllib.parse import parse_qs, urlsplit

import boto3
import pytest
from botocore.config import Config
from botocore.stub import Stubber

from app.config import MIB, Settings
from app.services.plan import Method, expires_at, plan_upload
from app.storage.presigner import (
    CompletedPart,
    InvalidPartsError,
    Presigner,
    StorageError,
    UploadNotFoundError,
)
from tests.conftest import make_settings

VID = uuid.UUID("8d0c5e2a-3b4f-4a8e-9c1d-2f6b7a8e9d01")


@pytest.mark.parametrize(
    ("size", "method", "parts"),
    [
        (1, Method.PUT, None),
        (100 * MIB, Method.PUT, None),
        (100 * MIB + 1, Method.MULTIPART, 2),
        (128 * MIB, Method.MULTIPART, 2),
        (128 * MIB + 1, Method.MULTIPART, 3),
        (1024**3, Method.MULTIPART, 16),
    ],
)
def test_plan_boundaries(size: int, method: Method, parts: int | None, settings: Settings) -> None:
    p = plan_upload(size, settings)
    assert p.method is method
    assert p.part_count == parts
    assert p.part_size_bytes == (64 * MIB if parts else None)


def test_plan_follows_settings() -> None:
    s = make_settings({"SINGLE_PUT_MAX_BYTES": str(10 * MIB), "PART_SIZE_BYTES": str(8 * MIB)})
    p = plan_upload(20 * MIB, s)
    assert (p.method, p.part_size_bytes, p.part_count) == (Method.MULTIPART, 8 * MIB, 3)


def test_expires_at_is_utc_whole_seconds(settings: Settings) -> None:
    now = datetime(2026, 11, 1, 2, 0, 0, 123456, tzinfo=UTC)
    assert expires_at(now, settings) == datetime(2026, 11, 1, 2, 15, tzinfo=UTC)
    local = datetime(2026, 10, 31, 20, 0, tzinfo=timezone(timedelta(hours=-6)))
    assert expires_at(local, settings).tzinfo is UTC
    assert expires_at(local, settings).hour == 2


def _client() -> Any:
    return boto3.session.Session(
        aws_access_key_id="AKIDEXAMPLE",
        aws_secret_access_key="secret",
        region_name="us-east-1",
    ).client(
        "s3",
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "virtual", "us_east_1_regional_endpoint": "regional"},
        ),
    )


def _query(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


def test_presigned_put_signs_type_and_length(settings: Settings) -> None:
    url = Presigner(_client(), settings).presign_put(VID, "video/mp4", 52428800)
    parts = urlsplit(url)
    assert parts.scheme == "https"
    assert parts.netloc == "test-raw-bucket.s3.us-east-1.amazonaws.com"
    assert parts.path == f"/raw/{VID}/source"
    q = _query(url)
    assert q["X-Amz-Algorithm"] == "AWS4-HMAC-SHA256"
    assert q["X-Amz-Expires"] == "900"
    signed = q["X-Amz-SignedHeaders"].split(";")
    assert {"content-length", "content-type", "host"} <= set(signed)


def test_presigned_parts(settings: Settings) -> None:
    urls = Presigner(_client(), settings).presign_parts(VID, "mpu-1", [1, 3])
    assert [n for n, _ in urls] == [1, 3]
    for n, url in urls:
        q = _query(url)
        assert q["partNumber"] == str(n)
        assert q["uploadId"] == "mpu-1"
        assert urlsplit(url).path == f"/raw/{VID}/source"


def test_key_prefix_is_configurable() -> None:
    p = Presigner(_client(), make_settings({"RAW_KEY_PREFIX": "/upload-tests/"}))
    assert p.key(VID) == f"upload-tests/{VID}/source"


def test_create_and_complete_multipart(settings: Settings) -> None:
    client = _client()
    presigner = Presigner(client, settings)
    key = f"raw/{VID}/source"
    with Stubber(client) as stub:
        stub.add_response(
            "create_multipart_upload",
            {"UploadId": "mpu-1", "Bucket": "test-raw-bucket", "Key": key},
            {"Bucket": "test-raw-bucket", "Key": key, "ContentType": "video/mp4"},
        )
        stub.add_response(
            "complete_multipart_upload",
            {},
            {
                "Bucket": "test-raw-bucket",
                "Key": key,
                "UploadId": "mpu-1",
                "MultipartUpload": {
                    "Parts": [{"PartNumber": 1, "ETag": '"a"'}, {"PartNumber": 2, "ETag": '"b"'}]
                },
            },
        )
        assert presigner.create_multipart(VID, "video/mp4") == "mpu-1"
        presigner.complete_multipart(
            VID, "mpu-1", [CompletedPart(1, '"a"'), CompletedPart(2, '"b"')]
        )
        stub.assert_no_pending_responses()


@pytest.mark.parametrize(
    ("code", "status", "error"),
    [
        ("InvalidPart", 400, InvalidPartsError),
        ("InvalidPartOrder", 400, InvalidPartsError),
        ("EntityTooSmall", 400, InvalidPartsError),
        ("NoSuchUpload", 404, UploadNotFoundError),
        ("InternalError", 500, StorageError),
        ("AccessDenied", 403, StorageError),
    ],
)
def test_complete_maps_s3_errors(
    code: str, status: int, error: type[Exception], settings: Settings
) -> None:
    client = _client()
    with Stubber(client) as stub:
        stub.add_client_error(
            "complete_multipart_upload", service_error_code=code, http_status_code=status
        )
        with pytest.raises(error):
            Presigner(client, settings).complete_multipart(VID, "mpu", [CompletedPart(1, '"a"')])


def test_create_multipart_failure_is_storage_error(settings: Settings) -> None:
    client = _client()
    with Stubber(client) as stub:
        stub.add_client_error("create_multipart_upload", "SlowDown", http_status_code=503)
        with pytest.raises(StorageError):
            Presigner(client, settings).create_multipart(VID, "video/mp4")


def test_abort_is_best_effort(settings: Settings) -> None:
    client = _client()
    with Stubber(client) as stub:
        stub.add_client_error("abort_multipart_upload", "NoSuchUpload", http_status_code=404)
        Presigner(client, settings).abort_multipart(VID, "mpu")


def test_presign_without_credentials_is_storage_error(settings: Settings) -> None:
    from botocore.exceptions import NoCredentialsError

    client = _client()

    def fail(*args: Any, **kwargs: Any) -> str:
        raise NoCredentialsError()

    client.generate_presigned_url = fail
    with pytest.raises(StorageError):
        Presigner(client, settings).presign_put(VID, "video/mp4", 10)
    with pytest.raises(StorageError):
        Presigner(client, settings).presign_parts(VID, "mpu", [1])

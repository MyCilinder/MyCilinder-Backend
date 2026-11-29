"""S3 presigner for the raw bucket (Architecture §4.2, Interface Design §1.2).

- Single upload: a presigned ``PutObject`` URL for ``raw/{videoId}/source`` that signs
  ``Content-Type`` and ``Content-Length``, so the client must send exactly the declared
  values or S3 rejects the request with 403.
- Multipart: ``CreateMultipartUpload`` once, then one presigned ``UploadPart`` URL per part,
  and ``CompleteMultipartUpload`` with the part list the client reports.

Presigning is local (no network call). Calls that do reach S3 use botocore's standard
retry mode, which retries throttling, 5xx and connection errors with backoff.
Presigned URLs are credentials: never log them.
"""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.config import Settings

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client
else:
    S3Client = Any


class StorageError(Exception):
    """S3 could not be reached or failed after retries (maps to 503)."""


class InvalidPartsError(Exception):
    """S3 rejected the part list of a multipart completion (maps to 400)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class UploadNotFoundError(Exception):
    """The multipart upload no longer exists: completed, aborted, or expired (409)."""


# CompleteMultipartUpload errors caused by the client's part list.
_INVALID_PARTS = {"InvalidPart", "InvalidPartOrder", "EntityTooSmall", "MalformedXML"}


@dataclass(frozen=True)
class CompletedPart:
    part_number: int
    etag: str


def make_client(settings: Settings) -> S3Client:
    """An S3 client that signs SigV4 URLs on the regional virtual-hosted endpoint, for
    example ``https://{bucket}.s3.us-east-1.amazonaws.com/...``."""
    config = Config(
        signature_version="s3v4",
        s3={"addressing_style": "virtual", "us_east_1_regional_endpoint": "regional"},
        retries={"mode": "standard", "max_attempts": 3},
        connect_timeout=3,
        read_timeout=10,
    )
    session = boto3.session.Session(region_name=settings.aws_region)
    return session.client("s3", config=config)


class Presigner:
    def __init__(self, client: S3Client, settings: Settings) -> None:
        self._s3 = client
        self._bucket = settings.raw_bucket
        self._prefix = settings.raw_key_prefix
        self._ttl = settings.url_ttl_seconds

    def key(self, video_id: uuid.UUID) -> str:
        return f"{self._prefix}/{video_id}/source"

    def presign_put(self, video_id: uuid.UUID, content_type: str, size_bytes: int) -> str:
        return self._presign(
            "put_object",
            {
                "Bucket": self._bucket,
                "Key": self.key(video_id),
                "ContentType": content_type,
                "ContentLength": size_bytes,
            },
        )

    def presign_parts(
        self, video_id: uuid.UUID, upload_id: str, part_numbers: Iterable[int]
    ) -> list[tuple[int, str]]:
        key = self.key(video_id)
        return [
            (
                n,
                self._presign(
                    "upload_part",
                    {"Bucket": self._bucket, "Key": key, "UploadId": upload_id, "PartNumber": n},
                ),
            )
            for n in part_numbers
        ]

    def _presign(self, operation: str, params: dict[str, Any]) -> str:
        """Signing is local, but it needs credentials; without them it is a 503."""
        try:
            return self._s3.generate_presigned_url(
                operation, Params=params, ExpiresIn=self._ttl, HttpMethod="PUT"
            )
        except (ClientError, BotoCoreError) as exc:
            raise StorageError(f"presign {operation}: {_describe(exc)}") from exc

    def create_multipart(self, video_id: uuid.UUID, content_type: str) -> str:
        try:
            resp = self._s3.create_multipart_upload(
                Bucket=self._bucket, Key=self.key(video_id), ContentType=content_type
            )
        except (ClientError, BotoCoreError) as exc:
            raise StorageError(f"create multipart upload: {_describe(exc)}") from exc
        return resp["UploadId"]

    def complete_multipart(
        self, video_id: uuid.UUID, upload_id: str, parts: Sequence[CompletedPart]
    ) -> None:
        try:
            self._s3.complete_multipart_upload(
                Bucket=self._bucket,
                Key=self.key(video_id),
                UploadId=upload_id,
                MultipartUpload={
                    "Parts": [{"PartNumber": p.part_number, "ETag": p.etag} for p in parts]
                },
            )
        except ClientError as exc:
            code = _code(exc)
            if code in _INVALID_PARTS:
                raise InvalidPartsError(code, _message(exc)) from exc
            if code == "NoSuchUpload":
                raise UploadNotFoundError(_message(exc)) from exc
            raise StorageError(f"complete multipart upload: {_describe(exc)}") from exc
        except BotoCoreError as exc:
            raise StorageError(f"complete multipart upload: {_describe(exc)}") from exc

    def abort_multipart(self, video_id: uuid.UUID, upload_id: str) -> None:
        """Best effort; the bucket lifecycle rule aborts leftovers after 1 day anyway."""
        with contextlib.suppress(ClientError, BotoCoreError):
            self._s3.abort_multipart_upload(
                Bucket=self._bucket, Key=self.key(video_id), UploadId=upload_id
            )


def _code(exc: ClientError) -> str:
    return str(exc.response.get("Error", {}).get("Code", ""))


def _message(exc: ClientError) -> str:
    return str(exc.response.get("Error", {}).get("Message", "")) or _code(exc)


def _describe(exc: Exception) -> str:
    if isinstance(exc, ClientError):
        return f"{_code(exc)}: {_message(exc)}"
    return type(exc).__name__

"""Upload planner (Architecture §4.2): single PUT or multipart, and the URL expiry.

Files up to ``SINGLE_PUT_MAX_BYTES`` (100 MiB) get one presigned PUT. Larger files use a
multipart upload with ``PART_SIZE_BYTES`` (64 MiB) parts; the last part holds the
remainder, so part ``n`` covers bytes ``[(n-1) * part, n * part)`` of the file. A 1 GB file
needs 16 parts. Pure functions: no I/O.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from app.config import Settings


class Method(StrEnum):
    PUT = "PUT"
    MULTIPART = "MULTIPART"


@dataclass(frozen=True)
class UploadPlan:
    method: Method
    part_size_bytes: int | None  # multipart only
    part_count: int | None  # multipart only

    @property
    def is_multipart(self) -> bool:
        return self.method is Method.MULTIPART


def plan_upload(size_bytes: int, settings: Settings) -> UploadPlan:
    if size_bytes <= settings.single_put_max_bytes:
        return UploadPlan(Method.PUT, None, None)
    part = settings.part_size_bytes
    return UploadPlan(Method.MULTIPART, part, -(-size_bytes // part))


def expires_at(now: datetime, settings: Settings) -> datetime:
    """When URLs signed at ``now`` expire, in UTC, to the second."""
    return (now.astimezone(UTC) + timedelta(seconds=settings.url_ttl_seconds)).replace(
        microsecond=0
    )


def utcnow() -> datetime:
    return datetime.now(UTC)

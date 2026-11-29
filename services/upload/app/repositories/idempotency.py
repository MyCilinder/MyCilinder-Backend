"""``upload.upload_requests``: one row per upload, keyed by ``(user_id, idempotency_key)``
and by ``video_id`` (REL-15)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from app.db import Conn

_COLUMNS = (
    "user_id, video_id, idempotency_key, request_hash, content_type, size_bytes,"
    " part_count, multipart_upload_id, created_at"
)


@dataclass(frozen=True)
class UploadRequest:
    user_id: uuid.UUID
    video_id: uuid.UUID
    idempotency_key: str
    request_hash: str
    content_type: str
    size_bytes: int
    part_count: int | None  # None for a single PUT
    multipart_upload_id: str | None
    created_at: datetime | None = None

    @property
    def is_multipart(self) -> bool:
        return self.part_count is not None


def _row(row: dict[str, object] | None) -> UploadRequest | None:
    if row is None:
        return None
    return UploadRequest(**row)  # type: ignore[arg-type]


def find_by_key(conn: Conn, user_id: uuid.UUID, key: str) -> UploadRequest | None:
    return _row(
        conn.execute(
            f"SELECT {_COLUMNS} FROM upload.upload_requests"  # noqa: S608 - constant columns
            " WHERE user_id = %s AND idempotency_key = %s",
            (user_id, key),
        ).fetchone()
    )


def find_by_video(conn: Conn, video_id: uuid.UUID) -> UploadRequest | None:
    return _row(
        conn.execute(
            f"SELECT {_COLUMNS} FROM upload.upload_requests"  # noqa: S608 - constant columns
            " WHERE video_id = %s",
            (video_id,),
        ).fetchone()
    )


def insert(conn: Conn, req: UploadRequest) -> bool:
    """Inserts the request. Returns False when the ``(user_id, idempotency_key)`` pair
    already exists (a concurrent request with the same key won the race)."""
    cur = conn.execute(
        "INSERT INTO upload.upload_requests"
        " (user_id, video_id, idempotency_key, request_hash, content_type, size_bytes,"
        "  part_count, multipart_upload_id)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"
        " ON CONFLICT (user_id, idempotency_key) DO NOTHING",
        (
            req.user_id,
            req.video_id,
            req.idempotency_key,
            req.request_hash,
            req.content_type,
            req.size_bytes,
            req.part_count,
            req.multipart_upload_id,
        ),
    )
    return cur.rowcount == 1


def set_multipart_upload_id(conn: Conn, video_id: uuid.UUID, upload_id: str) -> None:
    conn.execute(
        "UPDATE upload.upload_requests SET multipart_upload_id = %s WHERE video_id = %s",
        (upload_id, video_id),
    )

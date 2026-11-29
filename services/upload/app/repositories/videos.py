"""``catalog.videos`` (INSERT only) and ``catalog.v_video_visibility`` (read).

Upload creates the row in ``PENDING_UPLOAD`` and nothing else; Catalog owns every later
change (Architecture §2.3). The INSERT has no ``RETURNING``, which would need ``SELECT``
on the table: the service generates the id itself.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from app.db import Conn

PENDING_UPLOAD = "PENDING_UPLOAD"


@dataclass(frozen=True)
class NewVideo:
    id: uuid.UUID
    owner_id: uuid.UUID
    title: str
    description: str
    content_type: str
    size_bytes: int
    duration_seconds: int | None


@dataclass(frozen=True)
class VideoVisibility:
    id: uuid.UUID
    owner_id: uuid.UUID
    status: str


def insert(conn: Conn, video: NewVideo) -> None:
    conn.execute(
        "INSERT INTO catalog.videos"
        " (id, owner_id, title, description, status, content_type, size_bytes,"
        "  duration_seconds)"
        " VALUES (%s, %s, %s, %s, 'PENDING_UPLOAD', %s, %s, %s)",
        (
            video.id,
            video.owner_id,
            video.title,
            video.description,
            video.content_type,
            video.size_bytes,
            video.duration_seconds,
        ),
    )


def visibility(conn: Conn, video_id: uuid.UUID) -> VideoVisibility | None:
    row = conn.execute(
        "SELECT id, owner_id, status::text AS status FROM catalog.v_video_visibility"
        " WHERE id = %s",
        (video_id,),
    ).fetchone()
    if row is None:
        return None
    return VideoVisibility(id=row["id"], owner_id=row["owner_id"], status=row["status"])

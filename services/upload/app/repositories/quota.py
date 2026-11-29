"""``upload.daily_quota``: uploads per user per UTC calendar day (BR-LIM)."""

from __future__ import annotations

import uuid
from datetime import date

from app.db import Conn


def consume(conn: Conn, user_id: uuid.UUID, day: date, limit: int) -> bool:
    """Atomically takes one unit of the day's quota. Returns False when the user already
    used ``limit`` uploads that day; nothing changes then.

    One statement, so concurrent requests for the same user serialize on the row lock and
    the count never passes ``limit``. The first upload of the day inserts the row.
    """
    row = conn.execute(
        "INSERT INTO upload.daily_quota AS q (user_id, day, uploads)"
        " VALUES (%s, %s, 1)"
        " ON CONFLICT (user_id, day) DO UPDATE SET uploads = q.uploads + 1"
        " WHERE q.uploads < %s"
        " RETURNING uploads",
        (user_id, day, limit),
    ).fetchone()
    # A new row always has uploads = 1, which only exceeds a limit below 1 (rejected by
    # the settings); still, never report success past the limit.
    return row is not None and int(row["uploads"]) <= limit


def used(conn: Conn, user_id: uuid.UUID, day: date) -> int:
    row = conn.execute(
        "SELECT uploads FROM upload.daily_quota WHERE user_id = %s AND day = %s",
        (user_id, day),
    ).fetchone()
    return int(row["uploads"]) if row else 0

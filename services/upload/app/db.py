"""PostgreSQL access through RDS Proxy (Architecture §3, §4.3).

- ``prepare_threshold=None``: no named prepared statements, which would pin the client
  to one Aurora connection in RDS Proxy. Queries stay parameterized (SEC-07).
- No session ``SET``: ``search_path``, ``statement_timeout`` and ``TimeZone`` are set on
  the ``upload_svc`` role. Queries use fully qualified names anyway.
- At most ``DB_POOL_MAX`` (5) connections per task; a connection is held only for one
  transaction. When the pool is exhausted for ``DB_POOL_TIMEOUT`` the request fails with
  503 (``PoolTimeout``, mapped in the routers).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.config import Settings

Conn = Connection[dict[str, Any]]


def create_pool(settings: Settings, *, open_: bool = True) -> ConnectionPool[Conn]:
    """A pool that opens lazily, so the service starts even if the database is briefly
    unreachable; ``/readyz`` reports it until it recovers."""
    pool: ConnectionPool[Conn] = ConnectionPool(
        settings.database_url,
        min_size=1,
        max_size=settings.db_pool_max,
        timeout=settings.db_pool_timeout,
        max_idle=300,
        reconnect_timeout=60,
        kwargs={
            "prepare_threshold": None,
            "row_factory": dict_row,
            "connect_timeout": 5,
            "application_name": "upload",
        },
        check=ConnectionPool.check_connection,
        open=False,
        name="upload",
    )
    if open_:
        pool.open(wait=False)
    return pool


class Database:
    """Hands out one connection per transaction."""

    def __init__(self, pool: ConnectionPool[Conn]) -> None:
        self.pool = pool

    @contextmanager
    def transaction(self) -> Iterator[Conn]:
        """Commits on success, rolls back on any exception, and returns the connection."""
        with self.pool.connection() as conn, conn.transaction():
            yield conn

    def ping(self) -> None:
        with self.pool.connection(timeout=2.0) as conn:
            conn.execute("SELECT 1")

    def close(self) -> None:
        self.pool.close()

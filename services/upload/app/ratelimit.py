"""Per-user fixed-window rate limits in Redis (SEC-09, Architecture §5 F3), a port of
``libs/go/middleware/ratelimit``.

Every event runs ``INCR`` + ``EXPIRE ... NX`` + ``PTTL`` in one ``MULTI`` transaction; the
first event of a window starts its expiry. Keys are ``rl:<prefix>:<user id>``, the same
layout the Go services use, so all services share one key space without collisions.

Fail open: if Redis is unreachable, the request is allowed and a warning is logged. Redis
protects against abuse; it is not a dependency the request path may block on
(Architecture §3.3, "Redis unavailable"). The daily quota in Postgres still applies.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

import redis
from redis.backoff import NoBackoff
from redis.retry import Retry

from app.config import Settings
from app.web.problem import ProblemError, ProblemType, retry_after
from mycilinder import logging as log

WINDOW_SECONDS = 60


@dataclass(frozen=True)
class Decision:
    allowed: bool
    count: int
    retry_after_seconds: float = 0.0


class Limiter:
    def __init__(
        self, client: redis.Redis, prefix: str, limit: int, window_seconds: int = WINDOW_SECONDS
    ) -> None:
        self._redis = client
        self._prefix = f"rl:{prefix}:"
        self._limit = limit
        self._window = window_seconds

    def hit(self, key: str) -> Decision:
        """Records one event and reports whether it is within the limit. Fails open."""
        name = self._prefix + key
        try:
            pipe = self._redis.pipeline(transaction=True)
            pipe.incr(name)
            pipe.expire(name, self._window, nx=True)
            pipe.pttl(name)
            count, _, ttl_ms = pipe.execute()
        except redis.RedisError as exc:
            log.get_logger("ratelimit").warning(
                "rate limiter unavailable, allowing request",
                prefix=self._prefix,
                error=type(exc).__name__,
            )
            return Decision(allowed=True, count=0)
        count = int(count)
        if count <= self._limit:
            return Decision(allowed=True, count=count)
        # PTTL is -1 (no expiry) or -2 (gone) in edge cases; the full window is safe then.
        ttl = int(ttl_ms) / 1000 if int(ttl_ms) > 0 else float(self._window)
        return Decision(allowed=False, count=count, retry_after_seconds=ttl)

    def enforce(self, user_id: uuid.UUID) -> None:
        """Raises 429 ``rate-limited`` with ``Retry-After`` when over the limit."""
        decision = self.hit(str(user_id))
        if not decision.allowed:
            raise ProblemError(
                429,
                ProblemType.RATE_LIMITED,
                "too many requests, retry later",
                headers=retry_after(decision.retry_after_seconds),
            )


@dataclass(frozen=True)
class Limiters:
    create: Limiter  # POST /uploads that create a video (not replays)
    write: Limiter  # POST /uploads/{id}/urls and /complete


def make_redis(settings: Settings) -> redis.Redis:
    """A client with short timeouts, so a Redis outage costs at most ~0.5 s per request
    before failing open. Connections are made lazily."""
    host, _, port = settings.redis_addr.rpartition(":")
    return redis.Redis(
        host=host or settings.redis_addr,
        port=int(port) if port.isdigit() else 6379,
        password=settings.redis_password or None,
        ssl=settings.redis_tls,
        socket_connect_timeout=0.5,
        socket_timeout=0.5,
        # No retries: one failed attempt is enough to fail open.
        retry=Retry(NoBackoff(), 0),
        health_check_interval=30,
    )


def make_limiters(client: redis.Redis, settings: Settings) -> Limiters:
    return Limiters(
        create=Limiter(client, "upload:create", settings.rate_uploads_per_min),
        write=Limiter(client, "upload:write", settings.rate_writes_per_min),
    )

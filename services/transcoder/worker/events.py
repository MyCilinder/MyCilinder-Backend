"""Event publisher: the envelope of Interface Design §2.1 on SNS ``video-events``.

The envelope is validated with the same rules as Catalog's consumer
(``services/catalog/internal/events/envelope.go``) before publishing, so a bug here shows
up as an error in this worker, not as a message in Catalog's DLQ.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from botocore.exceptions import BotoCoreError, ClientError
from tenacity import (
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential_jitter,
)

from worker.errors import MAX_REASON_LENGTH, TransientError

if TYPE_CHECKING:
    from mypy_boto3_sns import SNSClient
else:
    SNSClient = Any

TYPE_PROCESSING = "video.processing"
TYPE_READY = "video.ready"
TYPE_FAILED = "video.failed"
ALLOWED_RENDITIONS = ("360p", "720p")

_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_RETRYABLE_CODES = {
    "Throttling",
    "ThrottlingException",
    "ThrottledException",
    "RequestThrottled",
    "InternalError",
    "InternalFailure",
    "ServiceUnavailable",
    "KMSThrottlingException",
}


def envelope(
    event_type: str,
    video_id: str,
    data: dict[str, Any],
    *,
    event_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    occurred = (now or datetime.now(UTC)).astimezone(UTC).replace(microsecond=0)
    env = {
        "eventId": event_id or str(uuid.uuid4()),
        "type": event_type,
        "videoId": video_id,
        "occurredAt": occurred.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "data": data,
    }
    validate(env)
    return env


def ready_data(duration_seconds: float, renditions: Sequence[str]) -> dict[str, Any]:
    order = {name: i for i, name in enumerate(ALLOWED_RENDITIONS)}
    unique = sorted(set(renditions), key=lambda r: order.get(r, len(order)))
    return {"durationSeconds": max(1, round(duration_seconds)), "renditions": unique}


def failed_data(reason: str) -> dict[str, Any]:
    reason = " ".join(reason.split())[:MAX_REASON_LENGTH]
    return {"reason": reason}


def validate(env: dict[str, Any]) -> None:
    """Raises ValueError when Catalog would reject the envelope."""
    if not _UUID_RE.match(str(env.get("videoId", ""))):
        raise ValueError(f"videoId {env.get('videoId')!r} is not a lower-case UUID")
    if not env.get("eventId"):
        raise ValueError("eventId is required")
    data = env.get("data")
    if not isinstance(data, dict):
        raise ValueError("data must be an object")
    kind = env.get("type")
    if kind == TYPE_PROCESSING:
        return
    if kind == TYPE_READY:
        duration = data.get("durationSeconds")
        if not isinstance(duration, int) or duration <= 0:
            raise ValueError("durationSeconds must be a positive integer")
        renditions = data.get("renditions")
        if not isinstance(renditions, list) or not renditions:
            raise ValueError("renditions must not be empty")
        if len(set(renditions)) != len(renditions):
            raise ValueError("duplicate rendition")
        for r in renditions:
            if r not in ALLOWED_RENDITIONS:
                raise ValueError(f"unknown rendition {r!r}")
        return
    if kind == TYPE_FAILED:
        reason = data.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("reason is required")
        if len(reason) > MAX_REASON_LENGTH:
            raise ValueError("reason is too long")
        return
    raise ValueError(f"unknown type {kind!r}")


def _retryable(exc: BaseException) -> bool:
    if isinstance(exc, ClientError):
        error = exc.response.get("Error", {})
        status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0)
        return error.get("Code") in _RETRYABLE_CODES or int(status) >= 500
    return isinstance(exc, BotoCoreError)


class Publisher:
    def __init__(self, sns: SNSClient, topic_arn: str, attempts: int = 5) -> None:
        self._sns = sns
        self._topic = topic_arn
        self._publish_with_retry = retry(
            retry=retry_if_exception(_retryable),
            stop=stop_after_attempt(attempts),
            wait=wait_exponential_jitter(multiplier=0.5, max=8),
            reraise=True,
        )(self._publish_once)

    def processing(self, video_id: str) -> dict[str, Any]:
        return self.publish(envelope(TYPE_PROCESSING, video_id, {}))

    def ready(
        self, video_id: str, duration_seconds: float, renditions: Sequence[str]
    ) -> dict[str, Any]:
        return self.publish(
            envelope(TYPE_READY, video_id, ready_data(duration_seconds, renditions))
        )

    def failed(self, video_id: str, reason: str) -> dict[str, Any]:
        return self.publish(envelope(TYPE_FAILED, video_id, failed_data(reason)))

    def publish(self, env: dict[str, Any]) -> dict[str, Any]:
        validate(env)
        try:
            self._publish_with_retry(json.dumps(env, separators=(",", ":")))
        except (ClientError, BotoCoreError) as exc:
            raise TransientError(f"publish {env['type']}: {exc}") from exc
        return env

    def _publish_once(self, body: str) -> None:
        self._sns.publish(TopicArn=self._topic, Message=body)

    def preflight(self) -> tuple[str, str | None]:
        label = f"topic {self._topic}: GetTopicAttributes"
        try:
            self._sns.get_topic_attributes(TopicArn=self._topic)
        except (ClientError, BotoCoreError) as exc:
            # The worker only needs sns:Publish; GetTopicAttributes is a convenience
            # check, so a denial here is reported but is not fatal.
            return label, f"{exc} (only sns:Publish is required at runtime)"
        return label, None

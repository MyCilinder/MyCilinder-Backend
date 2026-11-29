"""Parsing of ``transcode-queue`` messages (Interface Design §2.1).

The body is a native S3 event notification for ``s3:ObjectCreated:*`` on prefix ``raw/``.
The worker derives ``videoId`` from the key ``raw/{videoId}/source`` and ignores
``s3:TestEvent``. Records for another bucket or another key shape can never succeed, so
they are reported as ignored and the message is deleted (plan decision 5).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote_plus

_KEY_RE = re.compile(r"^raw/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/source$")


@dataclass(frozen=True)
class SourceRef:
    """One transcode job: the raw object of one video."""

    video_id: str
    bucket: str
    key: str


@dataclass
class ParsedMessage:
    jobs: list[SourceRef] = field(default_factory=list)
    ignored: list[str] = field(default_factory=list)
    """Why records (or the whole body) were skipped. Logged, never published."""


def video_id_from_key(key: str) -> str | None:
    match = _KEY_RE.match(key)
    return match.group(1) if match else None


def parse_body(body: str, raw_bucket: str) -> ParsedMessage:
    """Parses an SQS message body. Never raises: anything unusable becomes ``ignored``."""
    result = ParsedMessage()
    try:
        data: Any = json.loads(body)
    except (json.JSONDecodeError, TypeError):
        result.ignored.append("body is not JSON")
        return result
    if not isinstance(data, dict):
        result.ignored.append("body is not a JSON object")
        return result

    # Sent once by S3 when the notification is configured.
    if data.get("Event") == "s3:TestEvent":
        result.ignored.append("s3:TestEvent")
        return result

    records = data.get("Records")
    if not isinstance(records, list) or not records:
        result.ignored.append("no Records in body")
        return result

    seen: set[str] = set()
    for i, record in enumerate(records):
        ref, why = _parse_record(record, raw_bucket)
        if ref is None:
            result.ignored.append(f"record {i}: {why}")
        elif ref.video_id not in seen:
            seen.add(ref.video_id)
            result.jobs.append(ref)
    return result


def _parse_record(record: Any, raw_bucket: str) -> tuple[SourceRef | None, str]:
    if not isinstance(record, dict):
        return None, "not an object"
    if record.get("eventSource") != "aws:s3":
        return None, f"eventSource is {record.get('eventSource')!r}"
    event_name = str(record.get("eventName", ""))
    if not event_name.startswith("ObjectCreated:"):
        return None, f"eventName is {event_name!r}"
    s3 = record.get("s3")
    if not isinstance(s3, dict):
        return None, "missing s3"
    bucket = (s3.get("bucket") or {}).get("name")
    raw_key = (s3.get("object") or {}).get("key")
    if not isinstance(bucket, str) or not isinstance(raw_key, str):
        return None, "missing bucket or key"
    if bucket != raw_bucket:
        return None, f"bucket {bucket!r} is not RAW_BUCKET"
    # Keys in S3 notifications are URL-encoded, with spaces as "+".
    key = unquote_plus(raw_key)
    video_id = video_id_from_key(key)
    if video_id is None:
        return None, f"key {key[:200]!r} does not match raw/{{videoId}}/source"
    return SourceRef(video_id=video_id, bucket=bucket, key=key), ""


def s3_event_body(bucket: str, key: str, size: int = 0) -> str:
    """Builds a minimal S3 ObjectCreated notification, like S3 sends. For dev tools and
    tests."""
    return json.dumps(
        {
            "Records": [
                {
                    "eventVersion": "2.1",
                    "eventSource": "aws:s3",
                    "eventName": "ObjectCreated:Put",
                    "s3": {
                        "s3SchemaVersion": "1.0",
                        "bucket": {"name": bucket, "arn": f"arn:aws:s3:::{bucket}"},
                        "object": {"key": key, "size": size},
                    },
                }
            ]
        }
    )

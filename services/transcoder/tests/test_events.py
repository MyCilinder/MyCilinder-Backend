"""Contract tests: the envelope must pass Catalog's ``events.Parse``
(services/catalog/internal/events/envelope.go) and match ``cmd/send-event``."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import boto3
import pytest
from botocore.exceptions import ClientError
from botocore.stub import Stubber

from worker.errors import TransientError
from worker.events import (
    Publisher,
    envelope,
    failed_data,
    ready_data,
    validate,
)

VID = "8d0c1e2a-3b4c-4d5e-8f60-718293a4b5c6"
TOPIC = "arn:aws:sns:us-east-1:123456789012:video-events"


def test_envelope_shape() -> None:
    env = envelope(
        "video.ready",
        VID,
        ready_data(311.6, ["720p", "360p"]),
        now=datetime(2026, 10, 31, 20, 0, 0, 123456, tzinfo=UTC),
    )
    assert set(env) == {"eventId", "type", "videoId", "occurredAt", "data"}
    assert env["occurredAt"] == "2026-10-31T20:00:00Z"
    assert env["data"] == {"durationSeconds": 312, "renditions": ["360p", "720p"]}
    assert len(env["eventId"]) == 36


def test_processing_has_empty_data() -> None:
    assert envelope("video.processing", VID, {})["data"] == {}


def test_ready_duration_is_at_least_one() -> None:
    assert ready_data(0.3, ["360p"])["durationSeconds"] == 1


def test_failed_reason_normalised_and_truncated() -> None:
    data = failed_data("  too\n long  " + "x" * 600)
    assert data["reason"].startswith("too long x")
    assert len(data["reason"]) == 500


@pytest.mark.parametrize(
    ("kind", "data"),
    [
        ("video.ready", {"durationSeconds": 0, "renditions": ["360p"]}),
        ("video.ready", {"durationSeconds": 3, "renditions": []}),
        ("video.ready", {"durationSeconds": 3, "renditions": ["1080p"]}),
        ("video.ready", {"durationSeconds": 3, "renditions": ["360p", "360p"]}),
        ("video.ready", {"durationSeconds": 3.5, "renditions": ["360p"]}),
        ("video.failed", {"reason": "  "}),
        ("video.deleted", {}),
    ],
)
def test_validate_rejects_what_catalog_rejects(kind: str, data: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        validate({"eventId": "x", "type": kind, "videoId": VID, "data": data})


def test_validate_rejects_bad_video_id() -> None:
    with pytest.raises(ValueError):
        envelope("video.processing", VID.upper(), {})


def _publisher() -> tuple[Publisher, Stubber]:
    sns = boto3.client(
        "sns",
        region_name="us-east-1",
        aws_access_key_id="x",
        aws_secret_access_key="x",  # noqa: S106
    )
    return Publisher(sns, TOPIC, attempts=3), Stubber(sns)


def test_publish_sends_raw_envelope() -> None:
    pub, stub = _publisher()
    captured: dict[str, Any] = {}

    def check(params: dict[str, Any], **_: Any) -> None:
        captured.update(params)

    stub.add_response("publish", {"MessageId": "m1"}, None)
    with stub:
        stub_client = stub.client
        stub_client.meta.events.register("provide-client-params.sns.Publish", check)
        env = pub.ready(VID, 30, ["360p", "720p"])
    assert captured["TopicArn"] == TOPIC
    assert json.loads(captured["Message"]) == env
    stub.assert_no_pending_responses()


def test_publish_retries_throttling_then_succeeds() -> None:
    pub, stub = _publisher()
    stub.add_client_error("publish", "Throttling", http_status_code=400)
    stub.add_response("publish", {"MessageId": "m1"})
    with stub:
        pub.processing(VID)
    stub.assert_no_pending_responses()


def test_publish_gives_up_as_transient() -> None:
    pub, stub = _publisher()
    for _ in range(3):
        stub.add_client_error("publish", "InternalError", http_status_code=500)
    with stub, pytest.raises(TransientError):
        pub.failed(VID, "boom")


def test_publish_does_not_retry_auth_errors() -> None:
    pub, stub = _publisher()
    stub.add_client_error("publish", "AuthorizationError", http_status_code=403)
    with stub, pytest.raises(TransientError) as exc:
        pub.processing(VID)
    assert isinstance(exc.value.__cause__, ClientError)
    stub.assert_no_pending_responses()

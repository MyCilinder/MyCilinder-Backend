"""Integration tests against the AWS dev stack. Run on purpose:

    cd services/transcoder && .venv/bin/pytest -m aws

Values come from the environment, or from services/transcoder/.env (values already in the
environment win). Every test uses a random video id and deletes the outputs it writes.

``test_end_to_end`` also needs ``E2E_VIDEO_ID``: a video in ``PENDING_UPLOAD`` (for
example a seeded one). It uploads a sample to ``raw/{id}/source`` and runs the worker in
process until that video's job finishes. With Catalog consuming ``video-status-queue``,
the video then becomes ``READY``. It competes with any other worker on the dev queue.
"""

from __future__ import annotations

import os
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from mycilinder.config import Loader
from worker.config import Settings
from worker.encode import EncodeOptions, encode_all
from worker.events import Publisher
from worker.job import JobContext, JobRunner, Outcome
from worker.ladder import plan
from worker.messages import SourceRef
from worker.poller import Poller
from worker.probe import Limits, probe
from worker.shutdown import Shutdown
from worker.storage import Storage

pytestmark = pytest.mark.aws

ENV_FILE = Path(__file__).resolve().parents[1] / ".env"


def _env() -> dict[str, str]:
    values: dict[str, str] = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, _, value = line.partition("=")
                values[key.strip()] = value.strip()
    values.update(os.environ)
    return values


@pytest.fixture(scope="module")
def settings() -> Settings:
    env = _env()
    for key in ("AWS_PROFILE", "AWS_REGION"):
        if env.get(key):
            os.environ.setdefault(key, env[key])
    try:
        return Settings.load(Loader.from_mapping(env))
    except Exception as exc:
        pytest.skip(f"dev stack not configured: {exc}")


@pytest.fixture(scope="module")
def clients(settings: Settings) -> tuple[Any, Any, Any]:
    import boto3

    session = boto3.session.Session(region_name=settings.aws_region)
    return session.client("sqs"), session.client("s3"), session.client("sns")


@pytest.fixture
def scratch_video(clients: tuple[Any, Any, Any], settings: Settings) -> Iterator[str]:
    """A random video id whose outputs are removed afterwards."""
    video_id = str(uuid.uuid4())
    yield video_id
    s3 = clients[1]
    keys = [f"thumbnails/{video_id}.jpg"]
    pages = s3.get_paginator("list_objects_v2").paginate(
        Bucket=settings.hls_output_bucket, Prefix=f"videos/{video_id}/"
    )
    for page in pages:
        keys += [o["Key"] for o in page.get("Contents", [])]
    for i in range(0, len(keys), 1000):
        s3.delete_objects(
            Bucket=settings.hls_output_bucket,
            Delete={"Objects": [{"Key": k} for k in keys[i : i + 1000]], "Quiet": True},
        )


def test_preflight(settings: Settings, clients: tuple[Any, Any, Any]) -> None:
    sqs, s3, _ = clients
    sqs.get_queue_attributes(QueueUrl=settings.transcode_queue_url, AttributeNames=["All"])
    storage = Storage(s3, settings.raw_bucket, settings.hls_output_bucket)
    assert [r for r in storage.preflight() if r[1]] == []


@pytest.mark.ffmpeg
def test_storage_round_trip(
    settings: Settings,
    clients: tuple[Any, Any, Any],
    scratch_video: str,
    make_media: Callable[..., Path],
    tmp_path: Path,
) -> None:
    s3 = clients[1]
    storage = Storage(s3, settings.raw_bucket, settings.hls_output_bucket)
    assert storage.existing_output(scratch_video) is None

    src = make_media("mp4", size="1280x720", seconds=6)
    limits = Limits(1024**3, 600, 1080, 1920)
    info = probe(src, limits)
    result = encode_all(src, info, plan(info.width, info.height), tmp_path / "o", EncodeOptions())
    count = storage.upload_outputs(scratch_video, result.out_dir, ["360p", "720p"])
    assert count > 4

    existing = storage.existing_output(scratch_video)
    assert existing is not None
    assert existing.renditions == ["360p", "720p"]
    assert existing.duration_seconds == 6
    head = s3.head_object(
        Bucket=settings.hls_output_bucket, Key=f"videos/{scratch_video}/master.m3u8"
    )
    assert head["ContentType"] == "application/vnd.apple.mpegurl"


def test_publish_processing(settings: Settings, clients: tuple[Any, Any, Any]) -> None:
    # Catalog logs an unknown video and deletes the message, so this is harmless.
    env = Publisher(clients[2], settings.video_events_topic_arn).processing(str(uuid.uuid4()))
    assert env["type"] == "video.processing"


@pytest.mark.ffmpeg
def test_end_to_end(
    settings: Settings,
    clients: tuple[Any, Any, Any],
    make_media: Callable[..., Path],
) -> None:
    video_id = os.environ.get("E2E_VIDEO_ID") or _env().get("E2E_VIDEO_ID")
    if not video_id:
        pytest.skip("set E2E_VIDEO_ID to a PENDING_UPLOAD video id")
    sqs, s3, sns = clients
    src = make_media("mp4", size="1280x720", seconds=8)
    s3.upload_file(str(src), settings.raw_bucket, f"raw/{video_id}/source")

    scratch = Path(os.environ.get("E2E_SCRATCH", "/tmp/mycilinder-e2e"))  # noqa: S108
    scratch.mkdir(parents=True, exist_ok=True)
    storage = Storage(s3, settings.raw_bucket, settings.hls_output_bucket)
    runner = JobRunner(
        storage,
        Publisher(sns, settings.video_events_topic_arn),
        scratch_dir=scratch,
        limits=Limits(
            settings.max_file_bytes,
            settings.max_duration_seconds,
            settings.max_short_side,
            settings.max_long_side,
        ),
        encode_options=EncodeOptions(),
        max_receives=settings.max_receives,
    )
    shutdown = Shutdown()
    outcomes: list[Outcome] = []

    class Watch:
        def run(self, ref: SourceRef, ctx: JobContext) -> Outcome:
            outcome = runner.run(ref, ctx)
            if ref.video_id == video_id:
                outcomes.append(outcome)
                shutdown.request("e2e done")
            return outcome

    poller = Poller(sqs, settings.transcode_queue_url, settings.raw_bucket, Watch(), shutdown)
    deadline = time.monotonic() + 180
    while not outcomes and time.monotonic() < deadline:
        poller.poll_once()
    assert outcomes and outcomes[0].status in ("ready", "duplicate")
    assert storage.existing_output(video_id) is not None

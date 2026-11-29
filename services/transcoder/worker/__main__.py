"""Entry point: ``python -m worker <command>``.

Commands:

- ``run`` (default): poll ``transcode-queue`` until SIGTERM.
- ``healthcheck``: exit 0 if the poller or heartbeat touched the liveness file recently.
  Used by the container HEALTHCHECK; there is no HTTP API.
- ``preflight``: check access to the queue, both buckets and the topic, then exit.
- ``probe FILE``: run the media probe and BR-LIM checks on a local file.
- ``encode FILE OUT_DIR``: probe, plan and encode a local file (no AWS).
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING

from mycilinder import logging as mlog
from mycilinder.config import ConfigError
from worker import ladder, tracing
from worker.config import Settings
from worker.encode import EncodeOptions, encode_all
from worker.errors import PermanentError
from worker.probe import Limits, probe

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client
    from mypy_boto3_sns import SNSClient
    from mypy_boto3_sqs import SQSClient

SERVICE = "transcoder"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="transcoder", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("run", help="poll the queue (default)")
    sub.add_parser("healthcheck", help="container health check")
    sub.add_parser("preflight", help="check access to the AWS dev resources")
    p_probe = sub.add_parser("probe", help="probe a local file")
    p_probe.add_argument("file", type=Path)
    p_encode = sub.add_parser("encode", help="encode a local file to HLS")
    p_encode.add_argument("file", type=Path)
    p_encode.add_argument("out_dir", type=Path)
    args = parser.parse_args(argv)
    command = args.command or "run"

    local = command in {"probe", "encode", "healthcheck"}
    try:
        settings = Settings.load(require_aws=not local)
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 2

    if command == "healthcheck":
        from worker.poller import is_alive

        max_age = max(90.0, settings.heartbeat_interval * 3, settings.poll_wait_seconds * 3)
        return 0 if is_alive(settings.liveness_file, max_age) else 1

    mlog.configure(SERVICE, settings.log_level)
    if command == "probe":
        return _probe(settings, args.file)
    if command == "encode":
        return _encode(settings, args.file, args.out_dir)
    if command == "preflight":
        return _preflight(settings)
    return _run(settings)


def _limits(settings: Settings) -> Limits:
    return Limits(
        max_file_bytes=settings.max_file_bytes,
        max_duration_seconds=settings.max_duration_seconds,
        max_short_side=settings.max_short_side,
        max_long_side=settings.max_long_side,
    )


def _encode_options(settings: Settings) -> EncodeOptions:
    return EncodeOptions(
        ffmpeg=settings.ffmpeg_bin,
        preset=settings.ffmpeg_preset,
        threads=settings.ffmpeg_threads,
        timeout_factor=settings.encode_timeout_factor,
        timeout_min=settings.encode_timeout_min,
    )


def _probe(settings: Settings, path: Path) -> int:
    try:
        info = probe(path, _limits(settings), settings.ffprobe_bin)
    except PermanentError as exc:
        print(json.dumps({"ok": False, "reason": exc.reason, "detail": exc.detail}))
        return 1
    plan = [f"{r.name} {r.width}x{r.height}" for r in ladder.plan(info.width, info.height)]
    print(json.dumps({"ok": True, "probe": asdict(info), "renditions": plan}, indent=2))
    return 0


def _encode(settings: Settings, path: Path, out_dir: Path) -> int:
    try:
        info = probe(path, _limits(settings), settings.ffprobe_bin)
        renditions = ladder.plan(info.width, info.height)
        result = encode_all(path, info, renditions, out_dir, _encode_options(settings))
    except PermanentError as exc:
        print(json.dumps({"ok": False, "reason": exc.reason, "detail": exc.detail}))
        return 1
    print(
        json.dumps(
            {
                "ok": True,
                "outDir": str(result.out_dir),
                "renditions": [r.name for r in result.renditions],
                "durationSeconds": round(info.duration_seconds),
            }
        )
    )
    return 0


def _clients(settings: Settings) -> tuple[SQSClient, S3Client, SNSClient]:
    import boto3
    from botocore.config import Config

    config = Config(
        region_name=settings.aws_region,
        retries={"mode": "standard", "max_attempts": 5},
        # Long polling holds the connection for up to 20 s.
        read_timeout=max(30, settings.poll_wait_seconds + 10),
        max_pool_connections=max(10, settings.upload_concurrency + 2),
    )
    session = boto3.session.Session()
    return (
        session.client("sqs", config=config),
        session.client("s3", config=config),
        session.client("sns", config=config),
    )


def _preflight(settings: Settings) -> int:
    from botocore.exceptions import BotoCoreError, ClientError

    from worker.events import Publisher
    from worker.storage import Storage

    sqs, s3, sns = _clients(settings)
    checks: list[tuple[str, str | None]] = []
    label = f"queue {settings.transcode_queue_url}: GetQueueAttributes"
    try:
        attrs = sqs.get_queue_attributes(
            QueueUrl=settings.transcode_queue_url,
            AttributeNames=["VisibilityTimeout", "RedrivePolicy"],
        )["Attributes"]
        checks.append((label, None))
        print(f"  queue VisibilityTimeout={attrs.get('VisibilityTimeout')}")
        print(f"  queue RedrivePolicy={attrs.get('RedrivePolicy', '(none: no DLQ!)')}")
    except (ClientError, BotoCoreError) as exc:
        checks.append((label, str(exc)))
    storage = Storage(s3, settings.raw_bucket, settings.hls_output_bucket)
    checks.extend(storage.preflight())
    checks.append(Publisher(sns, settings.video_events_topic_arn).preflight())
    checks.append(("ffmpeg on PATH", None if shutil.which(settings.ffmpeg_bin) else "missing"))
    checks.append(("ffprobe on PATH", None if shutil.which(settings.ffprobe_bin) else "missing"))

    failed = 0
    for name, error in checks:
        fatal = error is not None and "only sns:Publish" not in error
        failed += fatal
        status = "OK  " if error is None else ("FAIL" if fatal else "WARN")
        print(f"{status} {name}" + (f": {error}" if error else ""))
    return 1 if failed else 0


def _run(settings: Settings) -> int:
    from worker.events import Publisher
    from worker.job import JobRunner
    from worker.metrics import Metrics
    from worker.poller import Poller
    from worker.shutdown import Shutdown
    from worker.storage import Storage

    log = mlog.get_logger("main")
    settings.scratch_dir.mkdir(parents=True, exist_ok=True)
    _clean_scratch(settings.scratch_dir)
    tracing_on = tracing.setup(SERVICE)

    sqs, s3, sns = _clients(settings)
    metrics = Metrics(settings.metrics_namespace, SERVICE, settings.metrics_enabled)
    runner = JobRunner(
        Storage(s3, settings.raw_bucket, settings.hls_output_bucket, settings.upload_concurrency),
        Publisher(sns, settings.video_events_topic_arn),
        scratch_dir=settings.scratch_dir,
        limits=_limits(settings),
        encode_options=_encode_options(settings),
        ffprobe=settings.ffprobe_bin,
        max_receives=settings.max_receives,
        retry_backoff_seconds=settings.retry_backoff_seconds,
        metrics=metrics,
    )
    shutdown = Shutdown()
    shutdown.install()
    poller = Poller(
        sqs,
        settings.transcode_queue_url,
        settings.raw_bucket,
        runner,
        shutdown,
        visibility_timeout=settings.visibility_timeout,
        heartbeat_interval=settings.heartbeat_interval,
        wait_seconds=settings.poll_wait_seconds,
        liveness_file=settings.liveness_file,
        metrics=metrics,
    )
    log.info(
        "transcoder starting",
        rawBucket=settings.raw_bucket,
        outputBucket=settings.hls_output_bucket,
        maxReceives=settings.max_receives,
        tracing=tracing_on,
    )
    try:
        poller.run_forever()
    finally:
        tracing.shutdown()
    return 0


def _clean_scratch(scratch: Path) -> None:
    """Removes job directories left by a previous process in the same scratch volume."""
    for leftover in scratch.glob("job-*"):
        shutil.rmtree(leftover, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())

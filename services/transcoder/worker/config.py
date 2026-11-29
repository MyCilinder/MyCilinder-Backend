"""Worker settings from environment variables. No database credentials (Architecture §4.2).

The limits default to BR-LIM (Functional Requirements §3.3); the demo may set stricter
values to protect credits.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from mycilinder.config import Loader


@dataclass(frozen=True)
class Settings:
    aws_region: str
    transcode_queue_url: str
    raw_bucket: str
    hls_output_bucket: str
    video_events_topic_arn: str

    scratch_dir: Path
    liveness_file: Path

    max_file_bytes: int
    max_duration_seconds: int
    max_short_side: int
    max_long_side: int

    visibility_timeout: int
    heartbeat_interval: int
    max_receives: int
    retry_backoff_seconds: int
    poll_wait_seconds: int

    ffmpeg_bin: str
    ffprobe_bin: str
    ffmpeg_threads: int
    ffmpeg_preset: str
    encode_timeout_factor: float
    encode_timeout_min: int
    upload_concurrency: int

    log_level: str
    metrics_enabled: bool
    metrics_namespace: str

    @classmethod
    def load(cls, env: Loader | None = None, *, require_aws: bool = True) -> Settings:
        """Reads every setting and raises ``ConfigError`` listing all problems at once.

        ``require_aws=False`` is for the local ``probe`` and ``encode`` subcommands, which
        never call AWS.
        """
        env = env or Loader.from_env()
        aws = env.required if require_aws else env.string

        scratch = Path(env.string("SCRATCH_DIR", "/scratch"))
        visibility = env.integer("VISIBILITY_TIMEOUT", 300, minimum=30, maximum=43200)
        heartbeat = env.integer("HEARTBEAT_INTERVAL", 60, minimum=5)
        if heartbeat >= visibility:
            env.fail("HEARTBEAT_INTERVAL", "must be shorter than VISIBILITY_TIMEOUT")

        settings = cls(
            aws_region=env.string("AWS_REGION", "us-east-1"),
            transcode_queue_url=aws("TRANSCODE_QUEUE_URL"),
            raw_bucket=aws("RAW_BUCKET"),
            hls_output_bucket=aws("HLS_OUTPUT_BUCKET"),
            video_events_topic_arn=aws("VIDEO_EVENTS_TOPIC_ARN"),
            scratch_dir=scratch,
            liveness_file=Path(env.string("LIVENESS_FILE", str(scratch / ".alive"))),
            max_file_bytes=env.integer("MAX_FILE_BYTES", 1024**3, minimum=1),
            max_duration_seconds=env.integer("MAX_DURATION_SECONDS", 600, minimum=1),
            max_short_side=env.integer("MAX_SHORT_SIDE", 1080, minimum=144),
            max_long_side=env.integer("MAX_LONG_SIDE", 1920, minimum=144),
            visibility_timeout=visibility,
            heartbeat_interval=heartbeat,
            max_receives=env.integer("MAX_RECEIVES", 3, minimum=1),
            retry_backoff_seconds=env.integer("RETRY_BACKOFF_SECONDS", 30, minimum=0),
            poll_wait_seconds=env.integer("POLL_WAIT_SECONDS", 20, minimum=0, maximum=20),
            ffmpeg_bin=env.string("FFMPEG_BIN", "ffmpeg"),
            ffprobe_bin=env.string("FFPROBE_BIN", "ffprobe"),
            ffmpeg_threads=env.integer("FFMPEG_THREADS", 0, minimum=0),
            ffmpeg_preset=env.string("FFMPEG_PRESET", "veryfast"),
            encode_timeout_factor=_positive_float(env, "ENCODE_TIMEOUT_FACTOR", 3.0),
            encode_timeout_min=env.integer("ENCODE_TIMEOUT_MIN", 120, minimum=10),
            upload_concurrency=env.integer("UPLOAD_CONCURRENCY", 8, minimum=1, maximum=64),
            log_level=env.string("LOG_LEVEL", "info"),
            metrics_enabled=env.boolean("METRICS_ENABLED", True),
            metrics_namespace=env.string("METRICS_NAMESPACE", "MyCilinder/Transcoder"),
        )
        if settings.max_long_side < settings.max_short_side:
            env.fail("MAX_LONG_SIDE", "must be >= MAX_SHORT_SIDE")
        env.raise_if_errors()
        return settings


def _positive_float(env: Loader, key: str, default: float) -> float:
    raw = env.string(key, "")
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        env.fail(key, f"must be a number, got {raw!r}")
        return default
    if value <= 0:
        env.fail(key, "must be positive")
        return default
    return value

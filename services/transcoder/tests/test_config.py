from __future__ import annotations

from pathlib import Path

import pytest

from mycilinder.config import ConfigError, Loader
from worker.config import Settings

AWS = {
    "TRANSCODE_QUEUE_URL": "https://sqs.us-east-1.amazonaws.com/1/transcode-queue",
    "RAW_BUCKET": "raw",
    "HLS_OUTPUT_BUCKET": "out",
    "VIDEO_EVENTS_TOPIC_ARN": "arn:aws:sns:us-east-1:1:video-events",
}


def test_defaults_follow_br_lim_and_the_queue_design() -> None:
    s = Settings.load(Loader.from_mapping(AWS))
    assert s.max_file_bytes == 1024**3
    assert s.max_duration_seconds == 600
    assert (s.max_short_side, s.max_long_side) == (1080, 1920)
    assert (s.visibility_timeout, s.heartbeat_interval, s.max_receives) == (300, 60, 3)
    assert s.scratch_dir == Path("/scratch")
    assert s.liveness_file == Path("/scratch/.alive")
    assert s.ffmpeg_preset == "veryfast"


def test_aws_values_required_for_run() -> None:
    with pytest.raises(ConfigError) as exc:
        Settings.load(Loader.from_mapping({}))
    assert {e.split(":")[0] for e in exc.value.errors} == set(AWS)


def test_local_commands_do_not_need_aws() -> None:
    s = Settings.load(Loader.from_mapping({}), require_aws=False)
    assert s.raw_bucket == ""


def test_invalid_values_reported_together() -> None:
    env = {
        **AWS,
        "VISIBILITY_TIMEOUT": "60",
        "HEARTBEAT_INTERVAL": "60",
        "MAX_RECEIVES": "0",
        "ENCODE_TIMEOUT_FACTOR": "-1",
        "MAX_LONG_SIDE": "720",
        "POLL_WAIT_SECONDS": "30",
    }
    with pytest.raises(ConfigError) as exc:
        Settings.load(Loader.from_mapping(env))
    keys = {e.split(":")[0] for e in exc.value.errors}
    assert keys == {
        "HEARTBEAT_INTERVAL",
        "MAX_RECEIVES",
        "ENCODE_TIMEOUT_FACTOR",
        "MAX_LONG_SIDE",
        "POLL_WAIT_SECONDS",
    }

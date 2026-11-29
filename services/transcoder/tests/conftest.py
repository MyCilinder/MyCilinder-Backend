"""Shared fixtures. Media is generated with ffmpeg (test pattern + tone), once per session.
Tests that need it are marked ``ffmpeg`` and skipped when ffmpeg is not installed."""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from worker.probe import Limits

HAVE_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None

DEFAULT_LIMITS = Limits(
    max_file_bytes=1024**3, max_duration_seconds=600, max_short_side=1080, max_long_side=1920
)


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if HAVE_FFMPEG:
        return
    skip = pytest.mark.skip(reason="ffmpeg/ffprobe not on PATH")
    for item in items:
        if "ffmpeg" in item.keywords:
            item.add_marker(skip)


def ffmpeg(*args: str) -> None:
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *args],
        check=True,
        timeout=120,
    )


def _video_src(size: str, seconds: float, rate: int = 30) -> list[str]:
    return ["-f", "lavfi", "-i", f"testsrc2=size={size}:rate={rate}:duration={seconds}"]


def _audio_src(seconds: float) -> list[str]:
    return ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}"]


@pytest.fixture(scope="session")
def media_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("media")


@pytest.fixture(scope="session")
def make_media(media_dir: Path) -> Callable[..., Path]:
    """Builds (and caches) a sample file. ``kind`` picks the container and codecs."""
    cache: dict[tuple[object, ...], Path] = {}

    def build(
        kind: str = "mp4",
        size: str = "640x360",
        seconds: float = 3,
        audio: bool = True,
        rate: int = 30,
        name: str | None = None,
    ) -> Path:
        key = (kind, size, seconds, audio, rate)
        if key in cache:
            return cache[key]
        ext = {"mp4": "mp4", "mov": "mov", "webm": "webm", "mkv": "mkv", "avi": "avi"}[kind]
        out = media_dir / (name or f"{kind}-{size}-{seconds}-{int(audio)}-{rate}.{ext}")
        inputs = _video_src(size, seconds, rate) + (_audio_src(seconds) if audio else [])
        if kind in ("mp4", "mov"):
            codecs = ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
            codecs += ["-c:a", "aac"] if audio else []
        elif kind in ("webm", "mkv"):
            codecs = ["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-b:v", "1M"]
            codecs += ["-c:a", "libopus"] if audio else []
        else:
            codecs = ["-c:v", "mpeg4", "-an"]
        ffmpeg(*inputs, *codecs, "-shortest", str(out))
        cache[key] = out
        return out

    return build

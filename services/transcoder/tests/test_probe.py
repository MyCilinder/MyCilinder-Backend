from __future__ import annotations

import dataclasses
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import DEFAULT_LIMITS, ffmpeg
from worker.errors import PermanentError
from worker.probe import (
    DAMAGED,
    NO_VIDEO,
    UNSUPPORTED_FORMAT,
    check_limits,
    interpret,
    probe,
    sniff,
)

# --- sniffing (content, not names) ---------------------------------------------------


def _write(tmp_path: Path, name: str, data: bytes) -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


def test_sniff_iso_and_quicktime(tmp_path: Path) -> None:
    assert sniff(_write(tmp_path, "a", b"\x00\x00\x00\x20ftypisom" + b"\x00" * 32)) == (
        "mp4",
        "mov",
    )
    assert sniff(_write(tmp_path, "b", b"\x00\x00\x00\x08wide" + b"\x00" * 32))[0] == "mp4"


def test_sniff_webm_vs_matroska(tmp_path: Path) -> None:
    webm = b"\x1a\x45\xdf\xa3\x9f\x42\x86\x81\x01\x42\x82\x84webm" + b"\x00" * 20
    mkv = b"\x1a\x45\xdf\xa3\xa3\x42\x86\x81\x01\x42\x82\x88matroska" + b"\x00" * 20
    assert sniff(_write(tmp_path, "w", webm)) == ("webm", "matroska")
    with pytest.raises(PermanentError) as exc:
        sniff(_write(tmp_path, "m", mkv))
    assert exc.value.reason == UNSUPPORTED_FORMAT


@pytest.mark.parametrize(
    "data",
    [
        b"#EXTM3U\n#EXT-X-VERSION:3\nhttp://169.254.169.254/latest/meta-data\n",
        b"ffconcat version 1.0\nfile '/etc/passwd'\n",
        b"RIFF\x00\x00\x00\x00AVI LIST",
        b"hello, this is text",
        b"\x89PNG\r\n\x1a\n" + b"\x00" * 16,
        b"",
    ],
)
def test_sniff_rejects_everything_else(tmp_path: Path, data: bytes) -> None:
    # Named .mp4 on purpose: the name is never trusted.
    with pytest.raises(PermanentError) as exc:
        sniff(_write(tmp_path, "evil.mp4", data))
    assert exc.value.reason == UNSUPPORTED_FORMAT


# --- interpreting ffprobe output -----------------------------------------------------


def _ffprobe(**video: Any) -> dict[str, Any]:
    stream = {
        "codec_type": "video",
        "codec_name": "h264",
        "width": 1920,
        "height": 1080,
        "avg_frame_rate": "30000/1001",
        **video,
    }
    return {
        "format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "duration": "12.5"},
        "streams": [stream, {"codec_type": "audio", "codec_name": "aac"}],
    }


def test_interpret_basic() -> None:
    r = interpret(_ffprobe(), "mp4", "mov", 1000)
    assert (r.width, r.height, r.rotation) == (1920, 1080, 0)
    assert r.duration_seconds == 12.5
    assert r.frame_rate == pytest.approx(29.97, rel=1e-3)
    assert r.has_audio


@pytest.mark.parametrize(
    "rotation_data",
    [
        {"side_data_list": [{"side_data_type": "Display Matrix", "rotation": -90}]},
        {"tags": {"rotate": "90"}},
    ],
)
def test_interpret_rotation_swaps_dimensions(rotation_data: dict[str, Any]) -> None:
    r = interpret(_ffprobe(**rotation_data), "mp4", "mov", 1)
    assert (r.width, r.height) == (1080, 1920)
    assert r.rotation in (90, 270)


def test_interpret_ignores_cover_art() -> None:
    data = _ffprobe()
    cover = {"codec_type": "video", "codec_name": "mjpeg", "width": 600, "height": 600}
    cover["disposition"] = {"attached_pic": 1}
    data["streams"] = [cover, {"codec_type": "audio", "codec_name": "aac"}]
    with pytest.raises(PermanentError) as exc:
        interpret(data, "mp4", "mov", 1)
    assert exc.value.reason == NO_VIDEO


def test_interpret_rejects_unknown_duration() -> None:
    data = _ffprobe()
    data["format"].pop("duration")
    with pytest.raises(PermanentError) as exc:
        interpret(data, "mp4", "mov", 1)
    assert exc.value.reason == DAMAGED


def test_interpret_rejects_wrong_demuxer_family() -> None:
    data = _ffprobe()
    data["format"]["format_name"] = "hls"
    with pytest.raises(PermanentError):
        interpret(data, "mp4", "mov", 1)


def test_limits() -> None:
    base = interpret(_ffprobe(width=1280, height=720), "mp4", "mov", 10)
    check_limits(base, DEFAULT_LIMITS)
    with pytest.raises(PermanentError, match="10-minute"):
        check_limits(dataclasses.replace(base, duration_seconds=601), DEFAULT_LIMITS)
    check_limits(dataclasses.replace(base, duration_seconds=600.3), DEFAULT_LIMITS)
    with pytest.raises(PermanentError, match="1080p"):
        check_limits(dataclasses.replace(base, width=3840, height=2160), DEFAULT_LIMITS)
    with pytest.raises(PermanentError, match="1080p"):
        check_limits(dataclasses.replace(base, width=2560, height=1080), DEFAULT_LIMITS)
    check_limits(dataclasses.replace(base, width=1080, height=1920), DEFAULT_LIMITS)
    with pytest.raises(PermanentError, match="1 GB"):
        check_limits(dataclasses.replace(base, size_bytes=1024**3 + 1), DEFAULT_LIMITS)


# --- real files ----------------------------------------------------------------------


@pytest.mark.ffmpeg
@pytest.mark.parametrize("kind", ["mp4", "mov", "webm"])
def test_probe_accepts_supported_formats(make_media: Callable[..., Path], kind: str) -> None:
    r = probe(make_media(kind), DEFAULT_LIMITS)
    assert (r.width, r.height) == (640, 360)
    assert 2.5 < r.duration_seconds < 3.5
    assert r.has_audio


@pytest.mark.ffmpeg
def test_probe_without_audio(make_media: Callable[..., Path]) -> None:
    assert not probe(make_media("mp4", audio=False), DEFAULT_LIMITS).has_audio


@pytest.mark.ffmpeg
def test_probe_rejects_mkv_and_avi(make_media: Callable[..., Path]) -> None:
    for kind in ("mkv", "avi"):
        with pytest.raises(PermanentError) as exc:
            probe(make_media(kind), DEFAULT_LIMITS)
        assert exc.value.reason == UNSUPPORTED_FORMAT


@pytest.mark.ffmpeg
def test_probe_rejects_audio_only(media_dir: Path) -> None:
    path = media_dir / "audio-only.mp4"
    ffmpeg("-f", "lavfi", "-i", "sine=duration=2", "-c:a", "aac", str(path))
    with pytest.raises(PermanentError) as exc:
        probe(path, DEFAULT_LIMITS)
    assert exc.value.reason == NO_VIDEO


@pytest.mark.ffmpeg
def test_probe_rejects_truncated(make_media: Callable[..., Path], tmp_path: Path) -> None:
    data = make_media("mp4").read_bytes()
    cut = tmp_path / "cut.mp4"
    cut.write_bytes(data[:1024])
    with pytest.raises(PermanentError) as exc:
        probe(cut, DEFAULT_LIMITS)
    assert exc.value.reason == DAMAGED


@pytest.mark.ffmpeg
def test_probe_enforces_configured_limits(make_media: Callable[..., Path]) -> None:
    src = make_media("mp4")
    strict = dataclasses.replace(DEFAULT_LIMITS, max_duration_seconds=1)
    with pytest.raises(PermanentError, match=r"1-(minute|second)"):
        probe(src, strict)
    small = dataclasses.replace(DEFAULT_LIMITS, max_short_side=240, max_long_side=426)
    with pytest.raises(PermanentError, match="240p"):
        probe(src, small)
    tiny = dataclasses.replace(DEFAULT_LIMITS, max_file_bytes=1000)
    with pytest.raises(PermanentError, match="larger than"):
        probe(src, tiny)


@pytest.mark.ffmpeg
def test_playlist_renamed_mp4_never_reaches_ffprobe(tmp_path: Path) -> None:
    evil = tmp_path / "evil.mp4"
    evil.write_text("#EXTM3U\n#EXTINF:1,\nhttp://example.com/seg.ts\n")
    with pytest.raises(PermanentError) as exc:
        probe(evil, DEFAULT_LIMITS)
    assert exc.value.reason == UNSUPPORTED_FORMAT

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.conftest import DEFAULT_LIMITS
from worker.encode import (
    EncodeOptions,
    encode_all,
    hls_command,
    master_playlist,
    run_ffmpeg,
)
from worker.errors import JobCancelled, PermanentError, TransientError
from worker.ladder import plan
from worker.probe import ProbeResult, probe
from worker.shutdown import CancelToken


def _info(**kw: object) -> ProbeResult:
    base = dict(
        container="mp4",
        demuxer="mov",
        video_codec="h264",
        width=1280,
        height=720,
        rotation=0,
        duration_seconds=10.0,
        frame_rate=30.0,
        has_audio=True,
        size_bytes=1,
    )
    base.update(kw)
    return ProbeResult(**base)  # type: ignore[arg-type]


def test_master_playlist_matches_seed_media_format() -> None:
    text = master_playlist(plan(1280, 720), has_audio=True)
    assert text == (
        "#EXTM3U\n"
        "#EXT-X-VERSION:3\n"
        '#EXT-X-STREAM-INF:BANDWIDTH=900000,RESOLUTION=640x360,CODECS="avc1.4d401e,mp4a.40.2"\n'
        "360p/index.m3u8\n"
        '#EXT-X-STREAM-INF:BANDWIDTH=2700000,RESOLUTION=1280x720,CODECS="avc1.4d401f,mp4a.40.2"\n'
        "720p/index.m3u8\n"
    )


def test_master_without_audio_has_video_codec_only() -> None:
    text = master_playlist(plan(640, 360), has_audio=False)
    assert 'CODECS="avc1.4d401e"' in text
    assert "mp4a" not in text


def test_hls_command_is_locked_down(tmp_path: Path) -> None:
    cmd = hls_command(
        tmp_path / "src",
        _info(frame_rate=60),
        plan(1280, 720)[1],
        tmp_path,
        EncodeOptions(threads=2),
    )
    joined = " ".join(cmd)
    assert "-nostdin" in cmd
    assert cmd[cmd.index("-protocol_whitelist") + 1] == "file"
    assert cmd[cmd.index("-f") + 1] == "mov"  # Demuxer forced from the sniffed family.
    assert f"file:{tmp_path / 'src'}" in cmd
    assert "scale=1280:720" in joined and "fps=30" in joined
    assert cmd[cmd.index("-map_metadata") + 1] == "-1"
    assert cmd[cmd.index("-b:v") + 1] == "2500000"
    assert cmd[cmd.index("-hls_time") + 1] == "4"
    assert cmd[cmd.index("-threads") + 1] == "2"
    assert "expr:gte(t,n_forced*4)" in cmd


def test_no_fps_filter_at_or_below_30(tmp_path: Path) -> None:
    cmd = hls_command(
        tmp_path / "s", _info(frame_rate=29.97), plan(640, 360)[0], tmp_path, EncodeOptions()
    )
    assert "fps=" not in " ".join(cmd)


# --- process control (no ffmpeg needed) ----------------------------------------------

PY = sys.executable


def test_run_ffmpeg_success(tmp_path: Path) -> None:
    run_ffmpeg([PY, "-c", "pass"], 10, CancelToken(), tmp_path)


def test_run_ffmpeg_nonzero_exit_is_permanent(tmp_path: Path) -> None:
    script = "import sys; sys.stderr.write('Invalid data found'); sys.exit(1)"
    with pytest.raises(PermanentError) as exc:
        run_ffmpeg([PY, "-c", script], 10, CancelToken(), tmp_path)
    assert "Invalid data" in exc.value.detail
    assert "Invalid data" not in exc.value.reason


def test_run_ffmpeg_out_of_disk_is_transient(tmp_path: Path) -> None:
    script = "import sys; sys.stderr.write('No space left on device'); sys.exit(1)"
    with pytest.raises(TransientError):
        run_ffmpeg([PY, "-c", script], 10, CancelToken(), tmp_path)


def test_run_ffmpeg_timeout_is_transient(tmp_path: Path) -> None:
    with pytest.raises(TransientError, match="timed out"):
        run_ffmpeg([PY, "-c", "import time; time.sleep(30)"], 1, CancelToken(), tmp_path)


def test_run_ffmpeg_cancel_terminates_process(tmp_path: Path) -> None:
    token = CancelToken()
    threading.Timer(0.3, token.cancel, args=("shutdown (SIGTERM)",)).start()
    started = time.monotonic()
    with pytest.raises(JobCancelled):
        run_ffmpeg([PY, "-c", "import time; time.sleep(30)"], 60, token, tmp_path)
    assert time.monotonic() - started < 5


# --- real encode ---------------------------------------------------------------------


def _ffprobe_json(*args: str) -> dict[str, object]:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", *args],
        capture_output=True,
        check=True,
    )
    result: dict[str, object] = json.loads(out.stdout)
    return result


@pytest.mark.ffmpeg
def test_encode_720p_source(make_media: Callable[..., Path], tmp_path: Path) -> None:
    src = make_media("mp4", size="1280x720", seconds=10)
    info = probe(src, DEFAULT_LIMITS)
    out = tmp_path / "out"
    result = encode_all(src, info, plan(info.width, info.height), out, EncodeOptions())

    assert [r.name for r in result.renditions] == ["360p", "720p"]
    assert result.master.read_text().count("#EXT-X-STREAM-INF") == 2
    assert result.thumbnail.stat().st_size > 0
    for name, (w, h) in {"360p": (640, 360), "720p": (1280, 720)}.items():
        playlist = (out / name / "index.m3u8").read_text()
        assert "#EXT-X-PLAYLIST-TYPE:VOD" in playlist
        assert "#EXT-X-ENDLIST" in playlist
        durations = [
            float(x.split(":")[1].rstrip(","))
            for x in playlist.splitlines()
            if x.startswith("#EXTINF")
        ]
        assert len(durations) == 3  # 4 + 4 + 2 seconds: keyframes every 4 s.
        assert all(d <= 4.1 for d in durations)
        assert sum(durations) == pytest.approx(10, abs=0.2)
        seg = out / name / "seg_000.ts"
        streams = _ffprobe_json("-show_streams", str(seg))["streams"]
        assert isinstance(streams, list)
        video = next(s for s in streams if s["codec_type"] == "video")
        assert (video["width"], video["height"]) == (w, h)
        assert video["codec_name"] == "h264" and video["profile"] == "Main"
        assert any(s["codec_type"] == "audio" and s["codec_name"] == "aac" for s in streams)
    thumb = _ffprobe_json("-show_streams", str(result.thumbnail))["streams"]
    assert isinstance(thumb, list) and thumb[0]["width"] == 1280


@pytest.mark.ffmpeg
def test_encode_small_webm_without_audio(make_media: Callable[..., Path], tmp_path: Path) -> None:
    src = make_media("webm", size="320x240", seconds=2, audio=False)
    info = probe(src, DEFAULT_LIMITS)
    result = encode_all(src, info, plan(info.width, info.height), tmp_path / "o", EncodeOptions())
    assert [r.name for r in result.renditions] == ["360p"]
    assert "RESOLUTION=320x240" in result.master.read_text()
    streams = _ffprobe_json("-show_streams", str(tmp_path / "o/360p/seg_000.ts"))["streams"]
    assert isinstance(streams, list)
    assert [s["codec_type"] for s in streams] == ["video"]


@pytest.mark.ffmpeg
def test_encode_caps_frame_rate(make_media: Callable[..., Path], tmp_path: Path) -> None:
    src = make_media("mp4", size="640x360", seconds=2, rate=60)
    info = probe(src, DEFAULT_LIMITS)
    encode_all(src, info, plan(info.width, info.height), tmp_path / "o", EncodeOptions())
    streams = _ffprobe_json("-show_streams", str(tmp_path / "o/360p/seg_000.ts"))["streams"]
    assert isinstance(streams, list)
    video = next(s for s in streams if s["codec_type"] == "video")
    assert video["avg_frame_rate"] in ("30/1", "30000/1000")

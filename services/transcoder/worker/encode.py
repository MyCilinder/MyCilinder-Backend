"""Encoder: HLS variants, variant playlists, ``master.m3u8`` and the thumbnail, written to
scratch space (FR-TR-02, FR-TR-03).

The settings mirror ``services/catalog/scripts/seed-media.sh``: H.264 main profile,
``veryfast``, the ladder bitrates, AAC 96k stereo, 4-second segments and a VOD playlist.
Differences, and why:

- Keyframes are forced every 4 seconds of media time instead of ``-g 60``, which assumes
  30 fps; segments split cleanly at any frame rate (plan decision 6). The frame rate is
  capped at 30.
- ``-maxrate``/``-bufsize`` bound the peak, so the BANDWIDTH in the master is honest.
- The H.264 level is set so the CODECS string in the master matches the stream.
- Metadata (for example phone GPS tags) is stripped, and subtitle and data streams are
  dropped.

One ffmpeg process runs per rendition, with ``-nostdin``, the demuxer forced to the probed
family, only the ``file`` protocol allowed, a timeout scaled to the source duration, and
the job's cancel token (SIGTERM terminates ffmpeg).
"""

from __future__ import annotations

import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from worker.errors import JobCancelled, PermanentError, TransientError
from worker.ladder import AUDIO_BITRATE, Rendition
from worker.probe import DAMAGED, ProbeResult
from worker.shutdown import CancelToken

SEGMENT_SECONDS = 4
MAX_FPS = 30.0
THUMBNAIL_NAME = "thumbnail.jpg"
MASTER_NAME = "master.m3u8"
VARIANT_PLAYLIST = "index.m3u8"


@dataclass(frozen=True)
class EncodeOptions:
    ffmpeg: str = "ffmpeg"
    preset: str = "veryfast"
    threads: int = 0
    timeout_factor: float = 3.0
    timeout_min: int = 120


@dataclass(frozen=True)
class EncodeResult:
    out_dir: Path
    renditions: list[Rendition]
    thumbnail: Path
    master: Path


def encode_all(
    source: Path,
    info: ProbeResult,
    renditions: list[Rendition],
    out_dir: Path,
    options: EncodeOptions,
    cancel: CancelToken | None = None,
) -> EncodeResult:
    """Encodes every rendition, the thumbnail and the master playlist into ``out_dir``."""
    cancel = cancel or CancelToken()
    out_dir.mkdir(parents=True, exist_ok=True)
    timeout = max(options.timeout_min, int(info.duration_seconds * options.timeout_factor))
    for rendition in renditions:
        cancel.raise_if_cancelled()
        (out_dir / rendition.name).mkdir(exist_ok=True)
        run_ffmpeg(hls_command(source, info, rendition, out_dir, options), timeout, cancel, out_dir)
    thumbnail = out_dir / THUMBNAIL_NAME
    make_thumbnail(source, info, thumbnail, options, cancel, out_dir)
    master = out_dir / MASTER_NAME
    master.write_text(master_playlist(renditions, info.has_audio), encoding="utf-8")
    return EncodeResult(out_dir, renditions, thumbnail, master)


def hls_command(
    source: Path, info: ProbeResult, rendition: Rendition, out_dir: Path, options: EncodeOptions
) -> list[str]:
    tier = rendition.tier
    filters = [f"scale={rendition.width}:{rendition.height}:flags=bicubic"]
    if info.frame_rate > MAX_FPS + 0.5:
        filters.append(f"fps={MAX_FPS:g}")
    filters.append("format=yuv420p")
    variant_dir = out_dir / rendition.name
    cmd = [
        *_input_args(source, info, options),
        "-map",
        "0:v:0",
        "-map",
        "0:a:0?",
        "-sn",
        "-dn",
        "-map_metadata",
        "-1",
        "-map_chapters",
        "-1",
        "-vf",
        ",".join(filters),
        "-c:v",
        "libx264",
        "-profile:v",
        "main",
        "-level:v",
        tier.level,
        "-preset",
        options.preset,
        "-b:v",
        str(tier.video_bitrate),
        "-maxrate",
        str(int(tier.video_bitrate * 1.07)),
        "-bufsize",
        str(tier.video_bitrate * 2),
        "-force_key_frames",
        f"expr:gte(t,n_forced*{SEGMENT_SECONDS})",
        "-sc_threshold",
        "0",
        "-c:a",
        "aac",
        "-b:a",
        str(AUDIO_BITRATE),
        "-ac",
        "2",
        "-ar",
        "48000",
        "-f",
        "hls",
        "-hls_time",
        str(SEGMENT_SECONDS),
        "-hls_playlist_type",
        "vod",
        "-hls_segment_type",
        "mpegts",
        "-hls_segment_filename",
        str(variant_dir / "seg_%03d.ts"),
        str(variant_dir / VARIANT_PLAYLIST),
    ]
    if options.threads > 0:
        cmd[cmd.index("-c:v") : cmd.index("-c:v")] = ["-threads", str(options.threads)]
    return cmd


def thumbnail_command(
    source: Path, info: ProbeResult, target: Path, options: EncodeOptions, at: float
) -> list[str]:
    return [
        *_input_args(source, info, options, seek=at),
        "-map",
        "0:v:0",
        "-map_metadata",
        "-1",
        "-frames:v",
        "1",
        "-vf",
        "scale=w=1280:h=720:force_original_aspect_ratio=decrease:force_divisible_by=2",
        "-q:v",
        "3",
        "-update",
        "1",
        "-f",
        "image2",
        str(target),
    ]


def make_thumbnail(
    source: Path,
    info: ProbeResult,
    target: Path,
    options: EncodeOptions,
    cancel: CancelToken,
    workdir: Path,
) -> None:
    """One frame at about 10% of the duration, at most 5 s in, fitted to 1280x720."""
    at = min(5.0, info.duration_seconds * 0.1)
    timeout = max(60, options.timeout_min // 2)
    for seek in (at, 0.0) if at > 0 else (0.0,):
        target.unlink(missing_ok=True)
        run_ffmpeg(thumbnail_command(source, info, target, options, seek), timeout, cancel, workdir)
        if target.exists() and target.stat().st_size > 0:
            return
    raise PermanentError(DAMAGED, "no frame for the thumbnail")


def master_playlist(renditions: list[Rendition], has_audio: bool) -> str:
    """Same format as seed-media.sh: one EXT-X-STREAM-INF per variant, lowest first."""
    lines = ["#EXTM3U", "#EXT-X-VERSION:3"]
    for r in sorted(renditions, key=lambda x: x.tier.short_side):
        bandwidth = r.tier.bandwidth if has_audio else r.tier.bandwidth - AUDIO_BITRATE
        lines.append(
            f"#EXT-X-STREAM-INF:BANDWIDTH={bandwidth},RESOLUTION={r.width}x{r.height},"
            f'CODECS="{r.codecs(has_audio)}"'
        )
        lines.append(f"{r.name}/{VARIANT_PLAYLIST}")
    return "\n".join(lines) + "\n"


def _input_args(
    source: Path, info: ProbeResult, options: EncodeOptions, seek: float | None = None
) -> list[str]:
    args = [options.ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y"]
    if seek:
        args += ["-ss", f"{seek:.3f}"]
    args += ["-protocol_whitelist", "file", "-f", info.demuxer, "-i", f"file:{source}"]
    return args


def run_ffmpeg(cmd: list[str], timeout: float, cancel: CancelToken, workdir: Path) -> None:
    """Runs ffmpeg, polling the cancel token. Exit codes map to error classes:

    - cancelled: ``JobCancelled``;
    - killed by a signal, timed out, or out of disk: ``TransientError``;
    - any other non-zero exit: ``PermanentError`` (the input cannot be decoded).
    """
    with tempfile.TemporaryFile(dir=workdir) as stderr:
        try:
            proc = subprocess.Popen(
                cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=stderr
            )
        except OSError as exc:
            raise TransientError(f"cannot run ffmpeg: {exc}") from exc
        deadline = time.monotonic() + timeout
        try:
            while True:
                try:
                    code = proc.wait(timeout=0.5)
                    break
                except subprocess.TimeoutExpired:
                    pass
                if cancel.cancelled:
                    _stop(proc)
                    raise JobCancelled(cancel.reason)
                if time.monotonic() > deadline:
                    _stop(proc)
                    raise TransientError(f"ffmpeg timed out after {timeout:.0f}s")
        except BaseException:
            _stop(proc)
            raise
        if code == 0:
            return
        stderr.seek(0)
        tail = stderr.read()[-2000:].decode("utf-8", errors="replace").strip()
    if code < 0:
        raise TransientError(f"ffmpeg killed by signal {-code}: {tail[-300:]}")
    if "No space left on device" in tail or "Cannot allocate memory" in tail:
        raise TransientError(f"ffmpeg resource error: {tail[-300:]}")
    raise PermanentError(DAMAGED, f"ffmpeg exit {code}: {tail[-500:]}")


def _stop(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()

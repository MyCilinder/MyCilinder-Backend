"""Media probe: inspects the real file and enforces BR-LIM (FR-UP-07, SEC-08).

The file type is decided from content, never from the file name or the declared MIME
type:

1. The first bytes are sniffed: an ISO base media / QuickTime atom (MP4, MOV) or an EBML
   header with DocType ``webm``. Anything else, including HLS playlists, ffconcat files
   and Matroska (``.mkv``), is rejected before ffprobe runs.
2. ffprobe then runs with the demuxer forced to the sniffed family and only the ``file``
   protocol allowed, so a crafted file cannot make it open URLs or other files.
"""

from __future__ import annotations

import json
import math
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from worker.errors import PermanentError, TransientError

UNSUPPORTED_FORMAT = "The file is not a supported video format (MP4, MOV or WebM)."
DAMAGED = "The video file is damaged or could not be read."
NO_VIDEO = "The file has no video track."

# Top-level atoms a QuickTime or MP4 file can start with. "ftyp" is by far the most common;
# old QuickTime files may start with the others.
_ISO_ATOMS = {b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip", b"pnot"}
_EBML_MAGIC = b"\x1a\x45\xdf\xa3"

PROBE_TIMEOUT_SECONDS = 60


@dataclass(frozen=True)
class ProbeResult:
    container: str
    """``mp4`` (the MP4/MOV family) or ``webm``."""
    demuxer: str
    """ffmpeg demuxer name to force when decoding: ``mov`` or ``matroska``."""
    video_codec: str
    width: int
    """Display width, after rotation."""
    height: int
    """Display height, after rotation."""
    rotation: int
    duration_seconds: float
    frame_rate: float
    has_audio: bool
    size_bytes: int

    @property
    def short_side(self) -> int:
        return min(self.width, self.height)

    @property
    def long_side(self) -> int:
        return max(self.width, self.height)


@dataclass(frozen=True)
class Limits:
    max_file_bytes: int
    max_duration_seconds: int
    max_short_side: int
    max_long_side: int


def sniff(path: Path) -> tuple[str, str]:
    """Returns ``(container, demuxer)`` from the leading bytes, or raises PermanentError."""
    with path.open("rb") as f:
        head = f.read(4096)
    if len(head) >= 8 and head[4:8] in _ISO_ATOMS:
        return "mp4", "mov"
    if head.startswith(_EBML_MAGIC):
        doctype = _ebml_doctype(head)
        if doctype == "webm":
            return "webm", "matroska"
        raise PermanentError(UNSUPPORTED_FORMAT, f"EBML DocType {doctype!r}")
    raise PermanentError(UNSUPPORTED_FORMAT, f"unknown magic {head[:8].hex()}")


def _ebml_doctype(head: bytes) -> str | None:
    """Finds the DocType element (ID 0x4282) in the EBML header."""
    idx = head.find(b"\x42\x82", 4, 64)
    if idx < 0 or idx + 3 > len(head):
        return None
    size_byte = head[idx + 2]
    if not size_byte & 0x80:  # Only one-byte sizes are used for DocType in practice.
        return None
    size = size_byte & 0x7F
    value = head[idx + 3 : idx + 3 + size]
    return value.rstrip(b"\x00").decode("ascii", errors="replace")


def run_ffprobe(ffprobe: str, path: Path, demuxer: str) -> dict[str, Any]:
    cmd = [
        ffprobe,
        "-v",
        "error",
        "-protocol_whitelist",
        "file",
        "-f",
        demuxer,
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        "-i",
        f"file:{path}",
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            timeout=PROBE_TIMEOUT_SECONDS,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired as exc:
        raise PermanentError(DAMAGED, "ffprobe timed out") from exc
    except OSError as exc:
        raise TransientError(f"cannot run ffprobe: {exc}") from exc
    if proc.returncode < 0:
        raise TransientError(f"ffprobe killed by signal {-proc.returncode}")
    if proc.returncode != 0:
        raise PermanentError(DAMAGED, _tail(proc.stderr))
    try:
        data: dict[str, Any] = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise PermanentError(DAMAGED, "ffprobe output is not JSON") from exc
    return data


def probe(path: Path, limits: Limits, ffprobe: str = "ffprobe") -> ProbeResult:
    """Sniffs, probes and validates ``path``. Raises PermanentError on any violation."""
    size = path.stat().st_size
    if size > limits.max_file_bytes:
        raise PermanentError(file_too_large_reason(limits.max_file_bytes))
    if size == 0:
        raise PermanentError(DAMAGED, "empty file")
    container, demuxer = sniff(path)
    result = interpret(run_ffprobe(ffprobe, path, demuxer), container, demuxer, size)
    check_limits(result, limits)
    return result


def interpret(data: dict[str, Any], container: str, demuxer: str, size: int) -> ProbeResult:
    fmt = data.get("format") or {}
    format_name = str(fmt.get("format_name", ""))
    expected = "mov" if demuxer == "mov" else "matroska"
    if expected not in format_name.split(","):
        raise PermanentError(UNSUPPORTED_FORMAT, f"format_name {format_name!r}")

    streams = [s for s in data.get("streams") or [] if isinstance(s, dict)]
    video = next(
        (
            s
            for s in streams
            if s.get("codec_type") == "video"
            and not (s.get("disposition") or {}).get("attached_pic")
        ),
        None,
    )
    if video is None:
        raise PermanentError(NO_VIDEO)
    codec = str(video.get("codec_name") or "")
    width = _int(video.get("width"))
    height = _int(video.get("height"))
    if not codec or codec == "none" or width <= 0 or height <= 0:
        raise PermanentError(DAMAGED, f"video stream codec={codec!r} {width}x{height}")

    rotation = _rotation(video)
    if rotation % 180 == 90:
        width, height = height, width

    duration = _float(fmt.get("duration")) or _float(video.get("duration"))
    if not duration or duration <= 0 or not math.isfinite(duration):
        raise PermanentError(DAMAGED, "unknown duration")

    frame_rate = _rate(video.get("avg_frame_rate")) or _rate(video.get("r_frame_rate")) or 30.0
    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    return ProbeResult(
        container=container,
        demuxer=demuxer,
        video_codec=codec,
        width=width,
        height=height,
        rotation=rotation,
        duration_seconds=duration,
        frame_rate=frame_rate,
        has_audio=has_audio,
        size_bytes=size,
    )


def check_limits(result: ProbeResult, limits: Limits) -> None:
    if result.size_bytes > limits.max_file_bytes:
        raise PermanentError(file_too_large_reason(limits.max_file_bytes))
    if result.duration_seconds > limits.max_duration_seconds + 0.5:
        raise PermanentError(
            f"The video is longer than the {_minutes(limits.max_duration_seconds)} limit."
        )
    if result.short_side > limits.max_short_side or result.long_side > limits.max_long_side:
        raise PermanentError(
            f"The video resolution is above the {limits.max_short_side}p limit.",
            f"{result.width}x{result.height}",
        )


def file_too_large_reason(max_bytes: int) -> str:
    return f"The file is larger than the {_size(max_bytes)} limit."


def _size(n: int) -> str:
    for unit, factor in (("GB", 1024**3), ("MB", 1024**2), ("KB", 1024)):
        if n >= factor:
            value = n / factor
            return f"{value:g} {unit}" if value == int(value) else f"{value:.1f} {unit}"
    return f"{n} bytes"


def _minutes(seconds: int) -> str:
    if seconds % 60 == 0:
        return f"{seconds // 60}-minute"
    return f"{seconds}-second"


def _rotation(stream: dict[str, Any]) -> int:
    for side in stream.get("side_data_list") or []:
        if isinstance(side, dict) and "rotation" in side:
            return round(_float(side["rotation"]) or 0) % 360
    rotate = (stream.get("tags") or {}).get("rotate")
    return round(_float(rotate) or 0) % 360


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _float(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _rate(value: Any) -> float | None:
    if not isinstance(value, str) or "/" not in value:
        return _float(value)
    num, _, den = value.partition("/")
    n, d = _float(num), _float(den)
    if not n or not d:
        return None
    return n / d


def _tail(stderr: bytes, limit: int = 500) -> str:
    return stderr.decode("utf-8", errors="replace").strip()[-limit:]

"""Rendition planner (FR-TR-02).

The MVP ladder is 360p and 720p (C-09), with the bitrates of
``services/catalog/scripts/seed-media.sh``. Sizes are based on the shorter side of the
displayed picture, so portrait video works (plan decision 3). The planner never upscales:
a source below 720p yields only the renditions at or below its size, and a source below
360p yields one ``360p`` rendition at its native size (plan decision 2), because Catalog
requires at least one rendition.
"""

from __future__ import annotations

from dataclasses import dataclass

AUDIO_BITRATE = 96_000


@dataclass(frozen=True)
class Tier:
    name: str
    short_side: int
    long_side: int
    video_bitrate: int
    bandwidth: int
    """Peak BANDWIDTH for the master playlist, as in seed-media.sh (video + audio + mux)."""
    level: str
    """H.264 level, also encoded in the CODECS string."""
    codecs_video: str


LADDER: tuple[Tier, ...] = (
    Tier("360p", 360, 640, 800_000, 900_000, "3.0", "avc1.4d401e"),
    Tier("720p", 720, 1280, 2_500_000, 2_700_000, "3.1", "avc1.4d401f"),
)
CODECS_AUDIO = "mp4a.40.2"


@dataclass(frozen=True)
class Rendition:
    tier: Tier
    width: int
    height: int

    @property
    def name(self) -> str:
        return self.tier.name

    def codecs(self, has_audio: bool) -> str:
        if has_audio:
            return f"{self.tier.codecs_video},{CODECS_AUDIO}"
        return self.tier.codecs_video


def plan(width: int, height: int) -> list[Rendition]:
    """Renditions for a picture of ``width`` x ``height`` (display size, after rotation)."""
    if width <= 0 or height <= 0:
        raise ValueError("dimensions must be positive")
    short, long_ = min(width, height), max(width, height)
    tiers = [t for t in LADDER if t.short_side <= short] or [LADDER[0]]
    return [_fit(t, width, height, short, long_) for t in tiers]


def _fit(tier: Tier, width: int, height: int, short: int, long_: int) -> Rendition:
    scale = min(tier.short_side / short, tier.long_side / long_, 1.0)
    return Rendition(tier, _even(width * scale), _even(height * scale))


def _even(value: float) -> int:
    """H.264 4:2:0 needs even dimensions."""
    return max(2, round(value / 2) * 2)

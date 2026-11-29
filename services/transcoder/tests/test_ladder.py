from __future__ import annotations

import pytest

from worker.ladder import plan


@pytest.mark.parametrize(
    ("width", "height", "expected"),
    [
        (1920, 1080, [("360p", 640, 360), ("720p", 1280, 720)]),
        (1280, 720, [("360p", 640, 360), ("720p", 1280, 720)]),
        (854, 480, [("360p", 640, 360)]),
        (640, 360, [("360p", 640, 360)]),
        # Below 360p: one rendition named 360p, native size, never upscaled (decision 2).
        (426, 240, [("360p", 426, 240)]),
        (320, 240, [("360p", 320, 240)]),
        # Portrait: sizes follow the short side (decision 3).
        (1080, 1920, [("360p", 360, 640), ("720p", 720, 1280)]),
        (720, 1280, [("360p", 360, 640), ("720p", 720, 1280)]),
        # 4:3 keeps its aspect ratio.
        (1440, 1080, [("360p", 480, 360), ("720p", 960, 720)]),
        # Ultra-wide is bounded by the long side.
        (1920, 804, [("360p", 640, 268), ("720p", 1280, 536)]),
        # Odd sizes are rounded to even numbers.
        (1279, 721, [("360p", 638, 360), ("720p", 1278, 720)]),
    ],
)
def test_plan(width: int, height: int, expected: list[tuple[str, int, int]]) -> None:
    assert [(r.name, r.width, r.height) for r in plan(width, height)] == expected


def test_never_upscales() -> None:
    for w, h in [(200, 100), (640, 360), (700, 400), (1000, 719)]:
        for r in plan(w, h):
            assert r.width <= w + 1 and r.height <= h + 1


def test_codecs() -> None:
    low, high = plan(1280, 720)
    assert low.codecs(True) == "avc1.4d401e,mp4a.40.2"
    assert high.codecs(False) == "avc1.4d401f"


def test_rejects_bad_dimensions() -> None:
    with pytest.raises(ValueError):
        plan(0, 720)

from __future__ import annotations

import io
import threading
from pathlib import Path
from typing import Any

import pytest
from botocore.exceptions import ClientError

from worker.errors import TransientError
from worker.storage import CACHE_IMMUTABLE, Storage

VID = "8d0c1e2a-3b4c-4d5e-8f60-718293a4b5c6"


def _client_error(code: str, op: str = "Op") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, op)


class FakeS3:
    """Just enough of the S3 client for Storage. Records every call in order."""

    def __init__(self, objects: dict[tuple[str, str], bytes] | None = None) -> None:
        self.objects = dict(objects or {})
        self.puts: list[tuple[str, str, dict[str, Any]]] = []
        self.deny: set[str] = set()
        self._lock = threading.Lock()

    def head_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        if Bucket in self.deny:
            raise _client_error("403", "HeadObject")
        if (Bucket, Key) not in self.objects:
            raise _client_error("404", "HeadObject")
        return {"ContentLength": len(self.objects[(Bucket, Key)])}

    def get_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        if Bucket in self.deny:
            raise _client_error("AccessDenied", "GetObject")
        if (Bucket, Key) not in self.objects:
            raise _client_error("NoSuchKey", "GetObject")
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)])}

    def download_file(self, bucket: str, key: str, filename: str, Config: Any = None) -> None:
        if (bucket, key) not in self.objects:
            raise _client_error("404", "HeadObject")
        Path(filename).write_bytes(self.objects[(bucket, key)])

    def upload_file(
        self,
        filename: str,
        bucket: str,
        key: str,
        ExtraArgs: Any = None,
        Config: Any = None,
    ) -> None:
        with self._lock:
            self.puts.append((bucket, key, dict(ExtraArgs or {})))
            self.objects[(bucket, key)] = Path(filename).read_bytes()


def _storage(s3: FakeS3) -> Storage:
    return Storage(s3, "raw", "out", upload_concurrency=4)  # type: ignore[arg-type]


def _outputs(tmp_path: Path, renditions: dict[str, int]) -> Path:
    out = tmp_path / "out"
    out.mkdir()
    (out / "thumbnail.jpg").write_bytes(b"jpg")
    (out / "master.m3u8").write_text("#EXTM3U\n")
    for name, segments in renditions.items():
        (out / name).mkdir()
        for i in range(segments):
            (out / name / f"seg_{i:03d}.ts").write_bytes(b"ts")
        (out / name / "index.m3u8").write_text("#EXTM3U\n")
    return out


def test_upload_order_master_last_and_headers(tmp_path: Path) -> None:
    s3 = FakeS3()
    out = _outputs(tmp_path, {"360p": 12, "720p": 12})
    count = _storage(s3).upload_outputs(VID, out, ["360p", "720p"])

    keys = [k for _, k, _ in s3.puts]
    assert count == len(keys) == 1 + 13 + 13 + 1
    assert keys[0] == f"thumbnails/{VID}.jpg"
    assert keys[-1] == f"videos/{VID}/master.m3u8"
    for name in ("360p", "720p"):
        seg_idx = [i for i, k in enumerate(keys) if k.startswith(f"videos/{VID}/{name}/seg_")]
        playlist_idx = keys.index(f"videos/{VID}/{name}/index.m3u8")
        assert len(seg_idx) == 12 and max(seg_idx) < playlist_idx
    assert keys.index(f"videos/{VID}/360p/index.m3u8") < min(
        i for i, k in enumerate(keys) if "/720p/" in k
    )
    types = {k.rsplit(".", 1)[1]: extra["ContentType"] for _, k, extra in s3.puts}
    assert types == {
        "jpg": "image/jpeg",
        "ts": "video/mp2t",
        "m3u8": "application/vnd.apple.mpegurl",
    }
    assert all(extra["CacheControl"] == CACHE_IMMUTABLE for _, _, extra in s3.puts)
    assert all(bucket == "out" for bucket, _, _ in s3.puts)


def test_upload_stops_when_cancelled(tmp_path: Path) -> None:
    s3 = FakeS3()
    out = _outputs(tmp_path, {"360p": 2, "720p": 2})
    calls = {"n": 0}

    def check() -> None:
        calls["n"] += 1
        if calls["n"] == 3:
            raise RuntimeError("cancelled")

    with pytest.raises(RuntimeError):
        _storage(s3).upload_outputs(VID, out, ["360p", "720p"], check)
    assert not any(k.endswith("master.m3u8") for _, k, _ in s3.puts)


def test_upload_without_segments_fails(tmp_path: Path) -> None:
    out = _outputs(tmp_path, {"360p": 0})
    with pytest.raises(TransientError):
        _storage(FakeS3()).upload_outputs(VID, out, ["360p"])


def test_existing_output_reads_master_and_first_variant() -> None:
    master = (
        "#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-STREAM-INF:BANDWIDTH=900000\n360p/index.m3u8\n"
        "#EXT-X-STREAM-INF:BANDWIDTH=2700000\n720p/index.m3u8\n"
    )
    variant = "#EXTM3U\n#EXTINF:4.000000,\nseg_000.ts\n#EXTINF:4.0,\nseg_001.ts\n#EXTINF:2.5,\n"
    s3 = FakeS3(
        {
            ("out", f"videos/{VID}/master.m3u8"): master.encode(),
            ("out", f"videos/{VID}/360p/index.m3u8"): variant.encode(),
        }
    )
    existing = _storage(s3).existing_output(VID)
    assert existing is not None
    assert existing.renditions == ["360p", "720p"]
    assert existing.duration_seconds == 10  # round(10.5) with banker's rounding.


def test_existing_output_absent_or_broken() -> None:
    assert _storage(FakeS3()).existing_output(VID) is None
    broken = FakeS3({("out", f"videos/{VID}/master.m3u8"): b"#EXTM3U\n1080p/index.m3u8\n"})
    assert _storage(broken).existing_output(VID) is None
    no_variant = FakeS3({("out", f"videos/{VID}/master.m3u8"): b"#EXTM3U\n360p/index.m3u8\n"})
    assert _storage(no_variant).existing_output(VID) is None


def test_existing_output_access_denied_is_loud() -> None:
    s3 = FakeS3()
    s3.deny.add("out")
    with pytest.raises(TransientError, match="AccessDenied"):
        _storage(s3).existing_output(VID)


def test_source_size_and_download(tmp_path: Path) -> None:
    s3 = FakeS3({("raw", f"raw/{VID}/source"): b"12345"})
    st = _storage(s3)
    assert st.source_size(f"raw/{VID}/source") == 5
    st.download_source(f"raw/{VID}/source", tmp_path / "x" / "source")
    assert (tmp_path / "x" / "source").read_bytes() == b"12345"
    with pytest.raises(TransientError, match="not found"):
        st.source_size(f"raw/{VID}/missing")
    # The raw bucket is never written.
    assert s3.puts == []


def test_preflight_reports_missing_list_bucket() -> None:
    s3 = FakeS3()
    s3.deny.add("raw")
    results = dict(_storage(s3).preflight())
    assert results["hls-output bucket out: read + ListBucket"] is None
    raw_error = results["raw bucket raw: read + ListBucket"]
    assert raw_error is not None and "ListBucket" in raw_error

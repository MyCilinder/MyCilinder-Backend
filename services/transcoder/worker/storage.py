"""Media storage (S3): download the source, upload outputs, check the commit marker.

- The source is read from ``raw-videos`` only. The pipeline never writes to or deletes
  from that bucket (FR-TR-04).
- Outputs go to ``hls-output`` in the same order as ``seed-media.sh``: the thumbnail,
  then each rendition's segments followed by its playlist, and ``master.m3u8`` **last**.
  The master is the commit marker: if it exists, every other output exists too
  (Architecture §4.2, *Idempotency*).
- Outputs never change once written (Data Design §4: cached as long as the policy
  allows), so they carry a long, immutable ``Cache-Control``.

Missing objects are told apart from forbidden ones only when the role also has
``s3:ListBucket`` on the bucket; ``preflight`` checks this.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from boto3.s3.transfer import TransferConfig
from botocore.exceptions import BotoCoreError, ClientError

from worker.encode import MASTER_NAME, THUMBNAIL_NAME, VARIANT_PLAYLIST
from worker.errors import TransientError
from worker.ladder import LADDER

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client
else:
    S3Client = Any

CACHE_IMMUTABLE = "public, max-age=31536000, immutable"
CONTENT_TYPES = {
    ".m3u8": "application/vnd.apple.mpegurl",
    ".ts": "video/mp2t",
    ".jpg": "image/jpeg",
}
_KNOWN_RENDITIONS = {t.name for t in LADDER}
_EXTINF_RE = re.compile(r"^#EXTINF:([0-9.]+)")
_NOT_FOUND = {"404", "NoSuchKey", "NotFound"}


def master_key(video_id: str) -> str:
    return f"videos/{video_id}/{MASTER_NAME}"


def thumbnail_key(video_id: str) -> str:
    return f"thumbnails/{video_id}.jpg"


@dataclass(frozen=True)
class ExistingOutput:
    renditions: list[str]
    duration_seconds: int


class Storage:
    def __init__(
        self,
        s3: S3Client,
        raw_bucket: str,
        output_bucket: str,
        upload_concurrency: int = 8,
    ) -> None:
        self._s3 = s3
        self.raw_bucket = raw_bucket
        self.output_bucket = output_bucket
        self._concurrency = upload_concurrency
        self._transfer = TransferConfig(
            multipart_threshold=64 * 1024 * 1024,
            multipart_chunksize=64 * 1024 * 1024,
            max_concurrency=4,
        )

    # --- source -------------------------------------------------------------------

    def source_size(self, key: str) -> int:
        """HeadObject on the raw object, before downloading anything."""
        try:
            head = self._s3.head_object(Bucket=self.raw_bucket, Key=key)
        except ClientError as exc:
            if _code(exc) in _NOT_FOUND:
                raise TransientError("source object not found") from exc
            raise TransientError(f"head source: {_code(exc)}") from exc
        except BotoCoreError as exc:
            raise TransientError(f"head source: {exc}") from exc
        return int(head.get("ContentLength", 0))

    def download_source(self, key: str, target: Path) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._s3.download_file(self.raw_bucket, key, str(target), Config=self._transfer)
        except ClientError as exc:
            raise TransientError(f"download source: {_code(exc)}") from exc
        except BotoCoreError as exc:
            raise TransientError(f"download source: {exc}") from exc

    # --- commit marker ------------------------------------------------------------

    def existing_output(self, video_id: str) -> ExistingOutput | None:
        """Returns what the committed outputs contain, or None when there is no master.

        Renditions come from the master's variant URIs and the duration is the sum of
        ``#EXTINF`` in the first variant playlist (plan decision 4). A master that cannot
        be parsed counts as absent: the job encodes again and overwrites everything.
        """
        master = self._get_text(master_key(video_id))
        if master is None:
            return None
        renditions = []
        for line in master.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            name = line.split("/", 1)[0]
            if name in _KNOWN_RENDITIONS and name not in renditions:
                renditions.append(name)
        if not renditions:
            return None
        variant = self._get_text(f"videos/{video_id}/{renditions[0]}/{VARIANT_PLAYLIST}")
        if variant is None:
            return None
        total = 0.0
        for line in variant.splitlines():
            match = _EXTINF_RE.match(line.strip())
            if match:
                total += float(match.group(1))
        if total <= 0:
            return None
        return ExistingOutput(renditions=renditions, duration_seconds=max(1, round(total)))

    def _get_text(self, key: str) -> str | None:
        try:
            obj = self._s3.get_object(Bucket=self.output_bucket, Key=key)
            body: bytes = obj["Body"].read(1024 * 1024)
        except ClientError as exc:
            if _code(exc) in _NOT_FOUND:
                return None
            # AccessDenied here usually means s3:ListBucket is missing, so a missing key
            # looks forbidden. Fail loudly rather than re-encode every time.
            raise TransientError(f"read {key}: {_code(exc)}") from exc
        except BotoCoreError as exc:
            raise TransientError(f"read {key}: {exc}") from exc
        return body.decode("utf-8", errors="replace")

    # --- outputs ------------------------------------------------------------------

    def upload_outputs(
        self,
        video_id: str,
        out_dir: Path,
        renditions: list[str],
        check_cancel: Callable[[], None] | None = None,
    ) -> int:
        """Uploads in commit order and returns the number of objects written."""
        check = check_cancel or (lambda: None)
        prefix = f"videos/{video_id}"
        count = 0

        check()
        self._put(out_dir / THUMBNAIL_NAME, thumbnail_key(video_id))
        count += 1

        for name in renditions:
            variant_dir = out_dir / name
            segments = sorted(variant_dir.glob("*.ts"))
            if not segments:
                raise TransientError(f"no segments for {name}")
            check()
            with ThreadPoolExecutor(max_workers=self._concurrency) as pool:
                futures = [
                    pool.submit(self._put, seg, f"{prefix}/{name}/{seg.name}") for seg in segments
                ]
                for future in futures:
                    future.result()
            count += len(segments)
            check()
            self._put(variant_dir / VARIANT_PLAYLIST, f"{prefix}/{name}/{VARIANT_PLAYLIST}")
            count += 1

        check()
        self._put(out_dir / MASTER_NAME, master_key(video_id))
        return count + 1

    def _put(self, path: Path, key: str) -> None:
        extra = {
            "ContentType": CONTENT_TYPES.get(path.suffix, "application/octet-stream"),
            "CacheControl": CACHE_IMMUTABLE,
        }
        try:
            self._s3.upload_file(
                str(path), self.output_bucket, key, ExtraArgs=extra, Config=self._transfer
            )
        except ClientError as exc:
            raise TransientError(f"upload {key}: {_code(exc)}") from exc
        except BotoCoreError as exc:
            raise TransientError(f"upload {key}: {exc}") from exc

    # --- preflight ----------------------------------------------------------------

    def preflight(self) -> list[tuple[str, str | None]]:
        """Checks access to both buckets. Returns (check, error or None) pairs."""
        results: list[tuple[str, str | None]] = []
        probe_key = "preflight/does-not-exist"
        for label, bucket in (("raw", self.raw_bucket), ("hls-output", self.output_bucket)):
            try:
                self._s3.head_object(Bucket=bucket, Key=probe_key)
                results.append((f"{label} bucket {bucket}: read", None))
            except ClientError as exc:
                code = _code(exc)
                if code in _NOT_FOUND:
                    results.append((f"{label} bucket {bucket}: read + ListBucket", None))
                else:
                    results.append(
                        (
                            f"{label} bucket {bucket}: read + ListBucket",
                            f"{code} (needs s3:GetObject and s3:ListBucket)",
                        )
                    )
            except BotoCoreError as exc:
                results.append((f"{label} bucket {bucket}", str(exc)))
        return results


def _code(exc: ClientError) -> str:
    return str(exc.response.get("Error", {}).get("Code", "Unknown"))

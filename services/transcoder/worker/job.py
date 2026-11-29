"""Job runner: one transcode job, from the raw object to ``video.ready`` (FR-TR-01..07).

Steps:

1. **Idempotency:** if ``master.m3u8`` already exists, re-publish ``video.ready`` and
   finish. Delivery is at-least-once, and a worker may crash between publishing and
   deleting the message.
2. Publish ``video.processing`` (FR-TR-07).
3. HeadObject the source and reject files over the size limit before downloading.
4. Download to scratch space, probe and validate (FR-UP-07, SEC-08).
5. Plan the renditions, encode, upload with the master last (FR-TR-02..04).
6. Publish ``video.ready`` with the duration and renditions (FR-TR-05).

The outcome tells the poller what to do with the message (``errors`` module, plan
decision 1). The scratch directory is always removed.
"""

from __future__ import annotations

import shutil
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Protocol

from mycilinder.logging import get_logger
from worker import ladder, tracing
from worker.encode import EncodeOptions, EncodeResult, encode_all
from worker.errors import GENERIC_FAILURE_REASON, JobCancelled, PermanentError, TransientError
from worker.messages import SourceRef
from worker.metrics import Metrics
from worker.probe import Limits, ProbeResult, file_too_large_reason, probe
from worker.shutdown import CancelToken
from worker.storage import ExistingOutput

log = get_logger("job")


class Action(Enum):
    DELETE = "delete"
    """Done (success, duplicate, or permanent failure reported)."""
    RETRY = "retry"
    """Make the message visible again after ``delay_seconds``."""
    LEAVE = "leave"
    """Do not touch the message (cancelled, or last attempt reported: on to the DLQ)."""


@dataclass(frozen=True)
class Outcome:
    action: Action
    status: str
    delay_seconds: int = 0


class StoragePort(Protocol):
    def existing_output(self, video_id: str) -> ExistingOutput | None: ...
    def source_size(self, key: str) -> int: ...
    def download_source(self, key: str, target: Path) -> None: ...
    def upload_outputs(
        self,
        video_id: str,
        out_dir: Path,
        renditions: list[str],
        check_cancel: Callable[[], None] | None = None,
    ) -> int: ...


class PublisherPort(Protocol):
    def processing(self, video_id: str) -> object: ...
    def ready(self, video_id: str, duration_seconds: float, renditions: list[str]) -> object: ...
    def failed(self, video_id: str, reason: str) -> object: ...


class Prober(Protocol):
    def __call__(self, path: Path, limits: Limits, ffprobe: str) -> ProbeResult: ...


class Encoder(Protocol):
    def __call__(
        self,
        source: Path,
        info: ProbeResult,
        renditions: list[ladder.Rendition],
        out_dir: Path,
        options: EncodeOptions,
        cancel: CancelToken | None = None,
    ) -> EncodeResult: ...


@dataclass
class JobContext:
    receive_count: int
    cancel: CancelToken
    message_id: str = ""


class JobRunner:
    def __init__(
        self,
        storage: StoragePort,
        publisher: PublisherPort,
        *,
        scratch_dir: Path,
        limits: Limits,
        encode_options: EncodeOptions,
        ffprobe: str = "ffprobe",
        max_receives: int = 3,
        retry_backoff_seconds: int = 30,
        metrics: Metrics | None = None,
        prober: Prober = probe,
        encoder: Encoder = encode_all,
    ) -> None:
        self.storage = storage
        self.publisher = publisher
        self.scratch_dir = scratch_dir
        self.limits = limits
        self.encode_options = encode_options
        self.ffprobe = ffprobe
        self.max_receives = max_receives
        self.retry_backoff_seconds = retry_backoff_seconds
        self.metrics = metrics or Metrics(enabled=False)
        self._probe = prober
        self._encode = encoder

    def run(self, ref: SourceRef, ctx: JobContext) -> Outcome:
        started = time.monotonic()
        video_id = ref.video_id
        workdir = self.scratch_dir / f"job-{video_id}-{uuid.uuid4().hex[:8]}"
        try:
            with tracing.span("transcode", videoId=video_id, receiveCount=ctx.receive_count):
                outcome = self._run(ref, ctx, workdir)
        except JobCancelled as exc:
            log.warning("job cancelled; message left for another worker", reason=str(exc))
            self.metrics.emit({"JobCancelled": 1}, videoId=video_id)
            return Outcome(Action.LEAVE, "cancelled")
        except PermanentError as exc:
            log.warning("job failed permanently", reason=exc.reason, detail=exc.detail)
            return self._report_failure(video_id, exc.reason, Action.DELETE, started)
        except Exception as exc:  # Every other error is treated as transient.
            return self._transient(video_id, exc, ctx, started)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

        elapsed = time.monotonic() - started
        if outcome.status == "ready":
            self.metrics.emit({"JobSucceeded": 1, "JobDurationSeconds": elapsed}, videoId=video_id)
        return outcome

    def _run(self, ref: SourceRef, ctx: JobContext, workdir: Path) -> Outcome:
        video_id = ref.video_id
        ctx.cancel.raise_if_cancelled()

        existing = self.storage.existing_output(video_id)
        if existing is not None:
            log.info("outputs already committed; re-publishing video.ready", step="idempotency")
            self.publisher.ready(video_id, existing.duration_seconds, existing.renditions)
            self.metrics.emit({"DuplicateJob": 1}, videoId=video_id)
            return Outcome(Action.DELETE, "duplicate")

        self.publisher.processing(video_id)

        size = self.storage.source_size(ref.key)
        if size > self.limits.max_file_bytes:
            raise PermanentError(file_too_large_reason(self.limits.max_file_bytes), f"{size} B")
        ctx.cancel.raise_if_cancelled()

        source = workdir / "source"
        log.info("downloading source", step="download", sizeBytes=size)
        with tracing.span("download"):
            self.storage.download_source(ref.key, source)
        ctx.cancel.raise_if_cancelled()

        with tracing.span("probe"):
            info = self._probe(source, self.limits, self.ffprobe)
        renditions = ladder.plan(info.width, info.height)
        log.info(
            "probed source",
            step="probe",
            container=info.container,
            codec=info.video_codec,
            width=info.width,
            height=info.height,
            durationSeconds=round(info.duration_seconds, 2),
            hasAudio=info.has_audio,
            renditions=[f"{r.name}:{r.width}x{r.height}" for r in renditions],
        )

        with tracing.span("encode"):
            started = time.monotonic()
            result = self._encode(
                source, info, renditions, workdir / "out", self.encode_options, ctx.cancel
            )
            log.info("encoded", step="encode", seconds=round(time.monotonic() - started, 1))
        ctx.cancel.raise_if_cancelled()

        names = [r.name for r in result.renditions]
        with tracing.span("upload"):
            count = self.storage.upload_outputs(
                video_id, result.out_dir, names, ctx.cancel.raise_if_cancelled
            )
        log.info("uploaded outputs", step="upload", objects=count)

        self.publisher.ready(video_id, info.duration_seconds, names)
        self.metrics.emit({"SourceDurationSeconds": info.duration_seconds}, videoId=video_id)
        log.info("video ready", step="ready")
        return Outcome(Action.DELETE, "ready")

    def _transient(self, video_id: str, exc: Exception, ctx: JobContext, started: float) -> Outcome:
        kind = "transient" if isinstance(exc, TransientError) else type(exc).__name__
        if ctx.receive_count >= self.max_receives:
            log.error(
                "job failed on the last attempt; reporting and leaving for the DLQ",
                error=str(exc),
                kind=kind,
                exc_info=not isinstance(exc, TransientError),
            )
            return self._report_failure(video_id, GENERIC_FAILURE_REASON, Action.LEAVE, started)
        delay = min(self.retry_backoff_seconds * (2 ** max(0, ctx.receive_count - 1)), 12 * 60 * 60)
        log.warning(
            "job failed; will retry",
            error=str(exc),
            kind=kind,
            retryInSeconds=delay,
            exc_info=not isinstance(exc, TransientError),
        )
        self.metrics.emit({"JobRetried": 1}, videoId=video_id)
        return Outcome(Action.RETRY, "retry", delay)

    def _report_failure(
        self, video_id: str, reason: str, action: Action, started: float
    ) -> Outcome:
        try:
            self.publisher.failed(video_id, reason)
        except Exception as exc:
            # Without the event Catalog would never learn the outcome; keep the message
            # so the job runs (and reports) again.
            log.error("could not publish video.failed; message left", error=str(exc))
            return Outcome(Action.LEAVE, "report-failed")
        self.metrics.emit(
            {"JobFailed": 1, "JobDurationSeconds": time.monotonic() - started}, videoId=video_id
        )
        return Outcome(action, "failed")

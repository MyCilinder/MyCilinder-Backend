from __future__ import annotations

import io
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import DEFAULT_LIMITS
from worker.encode import EncodeOptions, EncodeResult
from worker.errors import GENERIC_FAILURE_REASON, JobCancelled, PermanentError, TransientError
from worker.job import Action, JobContext, JobRunner
from worker.ladder import Rendition
from worker.messages import SourceRef
from worker.metrics import Metrics
from worker.probe import ProbeResult
from worker.shutdown import CancelToken
from worker.storage import ExistingOutput

VID = "8d0c1e2a-3b4c-4d5e-8f60-718293a4b5c6"
REF = SourceRef(VID, "raw", f"raw/{VID}/source")


class FakeStorage:
    def __init__(self) -> None:
        self.existing: ExistingOutput | None = None
        self.size = 1000
        self.calls: list[str] = []
        self.fail_download: Exception | None = None
        self.uploaded: list[str] = []

    def existing_output(self, video_id: str) -> ExistingOutput | None:
        self.calls.append("existing")
        return self.existing

    def source_size(self, key: str) -> int:
        self.calls.append("head")
        return self.size

    def download_source(self, key: str, target: Path) -> None:
        self.calls.append("download")
        if self.fail_download:
            raise self.fail_download
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"x")

    def upload_outputs(
        self,
        video_id: str,
        out_dir: Path,
        renditions: list[str],
        check_cancel: Callable[[], None] | None = None,
    ) -> int:
        self.calls.append("upload")
        self.uploaded = renditions
        return 3


class FakePublisher:
    def __init__(self) -> None:
        self.events: list[tuple[str, Any]] = []
        self.fail_on: str | None = None

    def _record(self, kind: str, payload: Any) -> None:
        if self.fail_on == kind:
            raise TransientError("sns down")
        self.events.append((kind, payload))

    def processing(self, video_id: str) -> None:
        self._record("processing", None)

    def ready(self, video_id: str, duration_seconds: float, renditions: list[str]) -> None:
        self._record("ready", (duration_seconds, list(renditions)))

    def failed(self, video_id: str, reason: str) -> None:
        self._record("failed", reason)


INFO = ProbeResult("mp4", "mov", "h264", 1280, 720, 0, 12.4, 30.0, True, 1000)


def fake_probe(path: Path, limits: Any, ffprobe: str) -> ProbeResult:
    return INFO


def fake_encode(
    source: Path,
    info: ProbeResult,
    renditions: list[Rendition],
    out_dir: Path,
    options: EncodeOptions,
    cancel: CancelToken | None = None,
) -> EncodeResult:
    out_dir.mkdir(parents=True)
    return EncodeResult(out_dir, renditions, out_dir / "t.jpg", out_dir / "m.m3u8")


def _runner(
    tmp_path: Path,
    storage: FakeStorage,
    publisher: FakePublisher,
    probe: Any = fake_probe,
    encode: Any = fake_encode,
    metrics: Metrics | None = None,
) -> JobRunner:
    return JobRunner(
        storage,
        publisher,
        scratch_dir=tmp_path,
        limits=DEFAULT_LIMITS,
        encode_options=EncodeOptions(),
        max_receives=3,
        retry_backoff_seconds=30,
        prober=probe,
        encoder=encode,
        metrics=metrics,
    )


def _ctx(receive_count: int = 1) -> JobContext:
    return JobContext(receive_count=receive_count, cancel=CancelToken())


def test_happy_path(tmp_path: Path) -> None:
    storage, pub = FakeStorage(), FakePublisher()
    buf = io.StringIO()
    runner = _runner(tmp_path, storage, pub, metrics=Metrics(stream=buf))
    outcome = runner.run(REF, _ctx())
    assert outcome.action is Action.DELETE and outcome.status == "ready"
    assert storage.calls == ["existing", "head", "download", "upload"]
    assert pub.events == [("processing", None), ("ready", (12.4, ["360p", "720p"]))]
    assert storage.uploaded == ["360p", "720p"]
    assert list(tmp_path.iterdir()) == []  # Scratch cleaned.
    names = {k for line in buf.getvalue().splitlines() for k in json.loads(line)}
    assert {"JobSucceeded", "JobDurationSeconds", "SourceDurationSeconds"} <= names


def test_duplicate_republishes_ready_without_work(tmp_path: Path) -> None:
    storage, pub = FakeStorage(), FakePublisher()
    storage.existing = ExistingOutput(["360p"], 42)
    outcome = _runner(tmp_path, storage, pub).run(REF, _ctx(2))
    assert outcome.action is Action.DELETE and outcome.status == "duplicate"
    assert storage.calls == ["existing"]
    assert pub.events == [("ready", (42, ["360p"]))]


def test_oversize_rejected_before_download(tmp_path: Path) -> None:
    storage, pub = FakeStorage(), FakePublisher()
    storage.size = DEFAULT_LIMITS.max_file_bytes + 1
    outcome = _runner(tmp_path, storage, pub).run(REF, _ctx())
    assert outcome.action is Action.DELETE
    assert "download" not in storage.calls
    assert pub.events[-1] == ("failed", "The file is larger than the 1 GB limit.")


def test_permanent_error_fails_immediately(tmp_path: Path) -> None:
    storage, pub = FakeStorage(), FakePublisher()

    def bad_probe(*_: Any) -> ProbeResult:
        raise PermanentError("The file has no video track.", "detail for logs")

    outcome = _runner(tmp_path, storage, pub, probe=bad_probe).run(REF, _ctx(1))
    assert outcome.action is Action.DELETE and outcome.status == "failed"
    assert pub.events == [("processing", None), ("failed", "The file has no video track.")]
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("error", [TransientError("s3 down"), RuntimeError("bug")])
def test_transient_error_retries_with_backoff(tmp_path: Path, error: Exception) -> None:
    storage, pub = FakeStorage(), FakePublisher()
    storage.fail_download = error
    runner = _runner(tmp_path, storage, pub)
    first = runner.run(REF, _ctx(1))
    second = runner.run(REF, _ctx(2))
    assert (first.action, first.delay_seconds) == (Action.RETRY, 30)
    assert (second.action, second.delay_seconds) == (Action.RETRY, 60)
    assert [e for e, _ in pub.events] == ["processing", "processing"]


def test_last_receive_reports_failed_and_leaves_for_dlq(tmp_path: Path) -> None:
    storage, pub = FakeStorage(), FakePublisher()
    storage.fail_download = TransientError("s3 down")
    outcome = _runner(tmp_path, storage, pub).run(REF, _ctx(3))
    assert outcome.action is Action.LEAVE and outcome.status == "failed"
    assert pub.events[-1] == ("failed", GENERIC_FAILURE_REASON)


def test_failed_event_not_published_leaves_message(tmp_path: Path) -> None:
    storage, pub = FakeStorage(), FakePublisher()
    pub.fail_on = "failed"

    def bad_probe(*_: Any) -> ProbeResult:
        raise PermanentError("nope")

    outcome = _runner(tmp_path, storage, pub, probe=bad_probe).run(REF, _ctx())
    assert outcome.action is Action.LEAVE and outcome.status == "report-failed"


def test_cancelled_job_publishes_nothing_more(tmp_path: Path) -> None:
    storage, pub = FakeStorage(), FakePublisher()

    def cancelled_encode(*_: Any, **__: Any) -> EncodeResult:
        raise JobCancelled("shutdown (SIGTERM)")

    outcome = _runner(tmp_path, storage, pub, encode=cancelled_encode).run(REF, _ctx())
    assert outcome.action is Action.LEAVE and outcome.status == "cancelled"
    assert pub.events == [("processing", None)]
    assert "upload" not in storage.calls
    assert list(tmp_path.iterdir()) == []


def test_cancel_before_start(tmp_path: Path) -> None:
    storage, pub = FakeStorage(), FakePublisher()
    ctx = _ctx()
    ctx.cancel.cancel("shutdown")
    outcome = _runner(tmp_path, storage, pub).run(REF, ctx)
    assert outcome.action is Action.LEAVE
    assert storage.calls == [] and pub.events == []

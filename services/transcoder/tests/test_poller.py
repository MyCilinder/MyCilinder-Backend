from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

from botocore.exceptions import ClientError

from worker.heartbeat import Heartbeat
from worker.job import Action, JobContext, Outcome
from worker.messages import SourceRef, s3_event_body
from worker.metrics import Metrics
from worker.poller import Poller, is_alive
from worker.shutdown import CancelToken, Shutdown

VID = "8d0c1e2a-3b4c-4d5e-8f60-718293a4b5c6"
QUEUE = "https://sqs.us-east-1.amazonaws.com/1/transcode-queue"


class FakeSQS:
    def __init__(self, messages: list[dict[str, Any]] | None = None) -> None:
        self.messages = list(messages or [])
        self.deleted: list[str] = []
        self.visibility: list[tuple[str, int]] = []
        self.visibility_error: str | None = None
        self.receive_kwargs: dict[str, Any] = {}
        self.lock = threading.Lock()

    def receive_message(self, **kwargs: Any) -> dict[str, Any]:
        self.receive_kwargs = kwargs
        if self.messages:
            return {"Messages": [self.messages.pop(0)]}
        return {}

    def delete_message(self, QueueUrl: str, ReceiptHandle: str) -> None:
        self.deleted.append(ReceiptHandle)

    def change_message_visibility(
        self, QueueUrl: str, ReceiptHandle: str, VisibilityTimeout: int
    ) -> None:
        with self.lock:
            if self.visibility_error:
                raise ClientError(
                    {"Error": {"Code": self.visibility_error, "Message": "x"}},
                    "ChangeMessageVisibility",
                )
            self.visibility.append((ReceiptHandle, VisibilityTimeout))


def _message(body: str, receipt: str = "r1", count: int = 1) -> dict[str, Any]:
    return {
        "MessageId": "m-" + receipt,
        "ReceiptHandle": receipt,
        "Body": body,
        "Attributes": {
            "ApproximateReceiveCount": str(count),
            "SentTimestamp": str(int(time.time() * 1000) - 5000),
        },
    }


class FakeRunner:
    def __init__(self, outcome: Outcome, sleep: float = 0) -> None:
        self.outcome = outcome
        self.sleep = sleep
        self.seen: list[tuple[SourceRef, JobContext]] = []

    def run(self, ref: SourceRef, ctx: JobContext) -> Outcome:
        self.seen.append((ref, ctx))
        deadline = time.monotonic() + self.sleep
        while time.monotonic() < deadline:
            if ctx.cancel.cancelled:
                return Outcome(Action.LEAVE, "cancelled")
            time.sleep(0.01)
        return self.outcome


def _poller(
    sqs: FakeSQS, runner: FakeRunner, shutdown: Shutdown | None = None, **kw: Any
) -> Poller:
    return Poller(
        sqs,  # type: ignore[arg-type]
        QUEUE,
        "raw",
        runner,
        shutdown or Shutdown(),
        heartbeat_interval=kw.pop("heartbeat_interval", 60),
        wait_seconds=0,
        **kw,
    )


def test_success_deletes_message() -> None:
    sqs = FakeSQS([_message(s3_event_body("raw", f"raw/{VID}/source"), count=2)])
    runner = FakeRunner(Outcome(Action.DELETE, "ready"))
    _poller(sqs, runner).poll_once()
    assert sqs.deleted == ["r1"]
    ref, ctx = runner.seen[0]
    assert ref.video_id == VID and ctx.receive_count == 2
    assert sqs.receive_kwargs["MaxNumberOfMessages"] == 1
    assert sqs.receive_kwargs["WaitTimeSeconds"] == 0
    assert "ApproximateReceiveCount" in sqs.receive_kwargs["MessageSystemAttributeNames"]


def test_ignored_messages_are_deleted_without_running() -> None:
    test_event = json.dumps({"Service": "Amazon S3", "Event": "s3:TestEvent"})
    sqs = FakeSQS([_message(test_event, "a"), _message(s3_event_body("raw", "raw/x/source"), "b")])
    runner = FakeRunner(Outcome(Action.DELETE, "ready"))
    poller = _poller(sqs, runner)
    poller.poll_once()
    poller.poll_once()
    assert sqs.deleted == ["a", "b"]
    assert runner.seen == []


def test_retry_sets_visibility_and_keeps_message() -> None:
    sqs = FakeSQS([_message(s3_event_body("raw", f"raw/{VID}/source"))])
    _poller(sqs, FakeRunner(Outcome(Action.RETRY, "retry", 45))).poll_once()
    assert sqs.deleted == []
    assert sqs.visibility == [("r1", 45)]


def test_leave_touches_nothing() -> None:
    sqs = FakeSQS([_message(s3_event_body("raw", f"raw/{VID}/source"))])
    _poller(sqs, FakeRunner(Outcome(Action.LEAVE, "failed"))).poll_once()
    assert sqs.deleted == [] and sqs.visibility == []


def test_heartbeat_extends_visibility_during_long_job(tmp_path: Path) -> None:
    sqs = FakeSQS([_message(s3_event_body("raw", f"raw/{VID}/source"))])
    live = tmp_path / "alive"
    poller = _poller(
        sqs,
        FakeRunner(Outcome(Action.DELETE, "ready"), sleep=0.5),
        heartbeat_interval=0.1,
        visibility_timeout=300,
        liveness_file=live,
    )
    poller.poll_once()
    beats = [v for v in sqs.visibility if v == ("r1", 300)]
    assert len(beats) >= 3
    assert sqs.deleted == ["r1"]
    assert is_alive(live, 5)


def test_lost_receipt_cancels_job() -> None:
    token = CancelToken()
    sqs = FakeSQS()
    sqs.visibility_error = "ReceiptHandleIsInvalid"
    with Heartbeat(sqs, QUEUE, "r1", interval=0.05, visibility_timeout=300, cancel=token):  # type: ignore[arg-type]
        assert token.wait(2)
    assert "message lost" in token.reason


def test_heartbeat_survives_transient_errors() -> None:
    token = CancelToken()
    sqs = FakeSQS()
    sqs.visibility_error = "ServiceUnavailable"
    hb = Heartbeat(sqs, QUEUE, "r1", interval=0.05, visibility_timeout=300, cancel=token)  # type: ignore[arg-type]
    with hb:
        time.sleep(0.15)
        with sqs.lock:
            sqs.visibility_error = None
        time.sleep(0.2)
    assert not token.cancelled
    assert hb.beats >= 1


def test_shutdown_cancels_running_job_and_leaves_message() -> None:
    shutdown = Shutdown()
    sqs = FakeSQS([_message(s3_event_body("raw", f"raw/{VID}/source"))])
    runner = FakeRunner(Outcome(Action.DELETE, "ready"), sleep=10)
    poller = _poller(sqs, runner, shutdown)
    threading.Timer(0.2, shutdown.request, args=("SIGTERM",)).start()
    started = time.monotonic()
    poller.run_forever()
    assert time.monotonic() - started < 3
    assert sqs.deleted == [] and sqs.visibility == []
    assert runner.seen[0][1].cancel.reason == "shutdown (SIGTERM)"


def test_shutdown_before_job_leaves_message() -> None:
    shutdown = Shutdown()
    shutdown.request("SIGTERM")
    sqs = FakeSQS([_message(s3_event_body("raw", f"raw/{VID}/source"))])
    runner = FakeRunner(Outcome(Action.DELETE, "ready"))
    _poller(sqs, runner, shutdown).handle(sqs.messages.pop())  # type: ignore[arg-type]
    assert runner.seen == [] and sqs.deleted == []


def test_receive_errors_back_off_and_continue() -> None:
    shutdown = Shutdown()

    class Flaky(FakeSQS):
        calls = 0

        def receive_message(self, **kwargs: Any) -> dict[str, Any]:
            self.calls += 1
            if self.calls == 1:
                raise ClientError({"Error": {"Code": "ServiceUnavailable"}}, "ReceiveMessage")
            return super().receive_message(**kwargs)

    sqs = Flaky([_message(s3_event_body("raw", f"raw/{VID}/source"))])
    poller = _poller(sqs, FakeRunner(Outcome(Action.DELETE, "ready")), shutdown)
    poller.run_forever(max_messages=1)
    assert sqs.deleted == ["r1"]


def test_queue_age_metric(capsys: Any) -> None:
    import io

    buf = io.StringIO()
    sqs = FakeSQS([_message(s3_event_body("raw", f"raw/{VID}/source"))])
    _poller(
        sqs, FakeRunner(Outcome(Action.DELETE, "ready")), metrics=Metrics(stream=buf)
    ).poll_once()
    line = json.loads(buf.getvalue().splitlines()[0])
    assert line["QueueAgeSeconds"] >= 4
    assert line["videoId"] == VID
    assert line["_aws"]["CloudWatchMetrics"][0]["Namespace"] == "MyCilinder/Transcoder"


def test_is_alive(tmp_path: Path) -> None:
    f = tmp_path / "alive"
    assert not is_alive(f, 60)
    f.touch()
    assert is_alive(f, 60)

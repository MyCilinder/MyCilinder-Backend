"""Queue poller: long-polls ``transcode-queue`` one message at a time (Architecture §4.2).

For each message it parses the S3 event, runs one job per video with the visibility
heartbeat, and then applies the job's outcome: delete, retry later (visibility set to the
backoff), or leave untouched. On shutdown it stops between messages; the running job is
cancelled by the shutdown handler and its message is left alone.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from botocore.exceptions import BotoCoreError, ClientError

from mycilinder import logging as mlog
from worker.heartbeat import Heartbeat
from worker.job import Action, JobContext, Outcome
from worker.messages import SourceRef, parse_body
from worker.metrics import Metrics
from worker.shutdown import CancelToken, Shutdown

if TYPE_CHECKING:
    from mypy_boto3_sqs import SQSClient
    from mypy_boto3_sqs.type_defs import MessageTypeDef
else:
    SQSClient = Any
    MessageTypeDef = dict

log = mlog.get_logger("poller")


class Runner(Protocol):
    def run(self, ref: SourceRef, ctx: JobContext) -> Outcome: ...


class Poller:
    def __init__(
        self,
        sqs: SQSClient,
        queue_url: str,
        raw_bucket: str,
        runner: Runner,
        shutdown: Shutdown,
        *,
        visibility_timeout: int = 300,
        heartbeat_interval: float = 60,
        wait_seconds: int = 20,
        liveness_file: Path | None = None,
        metrics: Metrics | None = None,
    ) -> None:
        self._sqs = sqs
        self._queue = queue_url
        self._raw_bucket = raw_bucket
        self._runner = runner
        self._shutdown = shutdown
        self._visibility = visibility_timeout
        self._heartbeat_interval = heartbeat_interval
        self._wait = wait_seconds
        self._liveness = liveness_file
        self._metrics = metrics or Metrics(enabled=False)
        self.processed = 0

    def run_forever(self, max_messages: int | None = None) -> None:
        """Polls until shutdown (or until ``max_messages`` were handled, for tests)."""
        errors = 0
        log.info("polling", queue=self._queue)
        while not self._shutdown.stopping.cancelled:
            self.touch()
            try:
                handled = self.poll_once()
                errors = 0
            except (ClientError, BotoCoreError) as exc:
                errors += 1
                delay = min(60.0, 2.0**errors)
                log.error("receive failed", error=str(exc), retryInSeconds=delay)
                self._shutdown.stopping.wait(delay)
                continue
            self.processed += handled
            if max_messages is not None and self.processed >= max_messages:
                break
        log.info("poller stopped", reason=self._shutdown.stopping.reason or "done")

    def poll_once(self) -> int:
        resp = self._sqs.receive_message(
            QueueUrl=self._queue,
            MaxNumberOfMessages=1,
            WaitTimeSeconds=self._wait,
            VisibilityTimeout=self._visibility,
            MessageSystemAttributeNames=["ApproximateReceiveCount", "SentTimestamp"],
        )
        messages = resp.get("Messages", [])
        for message in messages:
            self.handle(message)
        return len(messages)

    def handle(self, message: MessageTypeDef) -> None:
        attrs = message.get("Attributes", {})
        message_id = message.get("MessageId", "")
        receipt = message.get("ReceiptHandle", "")
        receive_count = int(attrs.get("ApproximateReceiveCount", "1"))
        sent_ms = int(attrs.get("SentTimestamp", "0") or 0)

        with mlog.bound(messageId=message_id, receiveCount=receive_count):
            parsed = parse_body(message.get("Body", ""), self._raw_bucket)
            for why in parsed.ignored:
                log.info("ignored record", reason=why)
            if not parsed.jobs:
                self._delete(receipt)
                return
            if self._shutdown.stopping.cancelled:
                log.info("shutting down; message left")
                return

            outcomes: list[Outcome] = []
            for ref in parsed.jobs:
                with mlog.bound(videoId=ref.video_id):
                    if sent_ms:
                        age = max(0.0, time.time() - sent_ms / 1000)
                        self._metrics.emit({"QueueAgeSeconds": age}, videoId=ref.video_id)
                    log.info("job started", key=ref.key)
                    outcome = self._run_job(ref, receipt, receive_count, message_id)
                    log.info("job finished", status=outcome.status, action=outcome.action.value)
                outcomes.append(outcome)
                if outcome.action is not Action.DELETE:
                    break  # Later records run again with the message.

            self._apply(receipt, outcomes)

    def _run_job(
        self, ref: SourceRef, receipt: str, receive_count: int, message_id: str
    ) -> Outcome:
        token = CancelToken()
        self._shutdown.track(token)
        try:
            with Heartbeat(
                self._sqs,
                self._queue,
                receipt,
                interval=self._heartbeat_interval,
                visibility_timeout=self._visibility,
                cancel=token,
                on_beat=self.touch,
            ):
                return self._runner.run(
                    ref,
                    JobContext(receive_count=receive_count, cancel=token, message_id=message_id),
                )
        finally:
            self._shutdown.track(None)

    def _apply(self, receipt: str, outcomes: list[Outcome]) -> None:
        last = outcomes[-1]
        if all(o.action is Action.DELETE for o in outcomes):
            self._delete(receipt)
        elif last.action is Action.RETRY:
            try:
                self._sqs.change_message_visibility(
                    QueueUrl=self._queue,
                    ReceiptHandle=receipt,
                    VisibilityTimeout=last.delay_seconds,
                )
            except (ClientError, BotoCoreError) as exc:
                # The message still reappears when the current timeout ends.
                log.warning("could not set retry backoff", error=str(exc))

    def _delete(self, receipt: str) -> None:
        try:
            self._sqs.delete_message(QueueUrl=self._queue, ReceiptHandle=receipt)
        except (ClientError, BotoCoreError) as exc:
            # Redelivery is safe: the master playlist makes the job idempotent.
            log.warning("delete failed; message will be redelivered", error=str(exc))

    def touch(self) -> None:
        if self._liveness is None:
            return
        try:
            self._liveness.touch()
        except OSError as exc:
            log.warning("cannot write liveness file", error=str(exc))


def is_alive(liveness_file: Path, max_age_seconds: float) -> bool:
    """For the container health check: the poller or heartbeat touched the file recently."""
    try:
        age = time.time() - liveness_file.stat().st_mtime
    except OSError:
        return False
    return age <= max_age_seconds

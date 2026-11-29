"""Visibility heartbeat (Architecture §4.2, *Polling*).

While a job runs, a thread extends the message's visibility every ``interval`` seconds,
so the message stays hidden however long the encode takes. If the worker crashes, the
heartbeat stops with it and the message reappears within one visibility timeout.

If SQS reports that the receipt handle is no longer valid, another worker may already
have the message. The heartbeat then cancels the job, so the work is not done twice and a
stale result is not published.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from botocore.exceptions import BotoCoreError, ClientError

from mycilinder.logging import get_logger
from worker.shutdown import CancelToken

if TYPE_CHECKING:
    from mypy_boto3_sqs import SQSClient
else:
    SQSClient = Any

log = get_logger("heartbeat")

_LOST_CODES = {
    "ReceiptHandleIsInvalid",
    "AWS.SimpleQueueService.ReceiptHandleIsInvalid",
    "InvalidParameterValue",
    "MessageNotInflight",
    "AWS.SimpleQueueService.MessageNotInflight",
}


class Heartbeat:
    def __init__(
        self,
        sqs: SQSClient,
        queue_url: str,
        receipt_handle: str,
        *,
        interval: float,
        visibility_timeout: int,
        cancel: CancelToken,
        on_beat: Callable[[], None] | None = None,
    ) -> None:
        self._sqs = sqs
        self._queue = queue_url
        self._receipt = receipt_handle
        self._interval = interval
        self._timeout = visibility_timeout
        self._cancel = cancel
        self._on_beat = on_beat or (lambda: None)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="heartbeat", daemon=True)
        self.beats = 0

    def __enter__(self) -> Heartbeat:
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.stop()

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=10)

    def _run(self) -> None:
        wait = self._interval
        while not self._stop.wait(wait):
            wait = self._interval
            self._on_beat()
            try:
                self._sqs.change_message_visibility(
                    QueueUrl=self._queue,
                    ReceiptHandle=self._receipt,
                    VisibilityTimeout=self._timeout,
                )
                self.beats += 1
            except ClientError as exc:
                code = str(exc.response.get("Error", {}).get("Code", ""))
                if code in _LOST_CODES:
                    log.warning("message lost; cancelling job", code=code)
                    self._cancel.cancel(f"message lost ({code})")
                    return
                log.warning("heartbeat failed; retrying", code=code)
                wait = min(10.0, self._interval)
            except BotoCoreError as exc:
                log.warning("heartbeat failed; retrying", error=str(exc))
                wait = min(10.0, self._interval)

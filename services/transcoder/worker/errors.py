"""Error classes that decide what happens to a queue message.

- :class:`PermanentError`: retrying cannot help (BR-LIM violation, unsupported format,
  damaged file). The job publishes ``video.failed`` with ``reason`` and deletes the
  message (plan decision 1).
- :class:`TransientError`, and any unexpected exception: the message is retried with
  backoff. On the last allowed receive the job publishes ``video.failed`` and leaves the
  message, so it moves to the DLQ (FR-TR-06).
- :class:`JobCancelled`: shutdown (Spot interruption) or a lost receipt handle. Nothing is
  published and the message is left untouched, so it becomes visible again.

``reason`` is shown to the creator (FR-CR-02): short English text with no paths, stack
traces or ffmpeg output (plan decision 7).
"""

from __future__ import annotations

MAX_REASON_LENGTH = 500
"""Catalog truncates longer reasons (services/catalog/internal/events/envelope.go)."""

GENERIC_FAILURE_REASON = (
    "Processing failed after several attempts. Please try uploading the video again."
)


class PermanentError(Exception):
    """The source can never be processed. ``reason`` is user-facing."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(reason)
        self.reason = reason[:MAX_REASON_LENGTH]
        self.detail = detail
        """Operator-facing detail for the logs only. Never published."""


class TransientError(Exception):
    """A failure that may succeed on a later attempt (network, S3, SNS, ffmpeg killed)."""


class JobCancelled(Exception):
    """The job stopped because of shutdown or a lost message. Leave the message alone."""

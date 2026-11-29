"""Shutdown handler and cancellation (Architecture §4.2, *Spot*).

On ``SIGTERM`` (Spot interruption, scale-in, deployment) or ``SIGINT`` the worker stops
polling, cancels the running job (which terminates ffmpeg) and leaves the message
untouched, so it becomes visible again after the visibility timeout and another worker
picks it up. The ECS ``stopTimeout`` is 120 seconds; cancelling takes a few seconds.
"""

from __future__ import annotations

import signal
import threading
from types import FrameType

from worker.errors import JobCancelled


class CancelToken:
    """Set once; the first reason wins. Shared by the job, ffmpeg runner and heartbeat."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self.reason = ""

    def cancel(self, reason: str) -> None:
        with self._lock:
            if not self._event.is_set():
                self.reason = reason
                self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def wait(self, timeout: float) -> bool:
        """Sleeps up to ``timeout`` seconds; returns True as soon as it is cancelled."""
        return self._event.wait(timeout)

    def raise_if_cancelled(self) -> None:
        if self._event.is_set():
            raise JobCancelled(self.reason)


class Shutdown:
    """Tracks the stop request and cancels the current job when it arrives."""

    def __init__(self) -> None:
        self.stopping = CancelToken()
        self._lock = threading.Lock()
        self._current: CancelToken | None = None

    def install(self) -> None:
        """Registers the signal handlers. Call from the main thread."""
        signal.signal(signal.SIGTERM, self._on_signal)
        signal.signal(signal.SIGINT, self._on_signal)

    def _on_signal(self, signum: int, _frame: FrameType | None) -> None:
        self.request(signal.Signals(signum).name)

    def request(self, reason: str) -> None:
        self.stopping.cancel(reason)
        with self._lock:
            if self._current is not None:
                self._current.cancel(f"shutdown ({reason})")

    def track(self, token: CancelToken | None) -> None:
        """Sets the token of the running job (or None between jobs)."""
        with self._lock:
            self._current = token
            if token is not None and self.stopping.cancelled:
                token.cancel(f"shutdown ({self.stopping.reason})")

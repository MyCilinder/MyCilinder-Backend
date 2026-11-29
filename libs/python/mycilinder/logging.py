"""Structured JSON logging (structlog), one object per line on stdout.

Every line has ``time`` (RFC 3339, UTC), ``level``, ``msg`` and ``service``, plus any
context bound with :func:`bind` (for example ``correlationId`` or ``videoId``). Context is
held in context variables, so it follows the current thread or task (MAINT-05). Never log
tokens, passwords or email addresses (SEC-12).
"""

from __future__ import annotations

import logging
import sys
from typing import Any, TextIO

import structlog

__all__ = ["bind", "bound", "clear", "configure", "get_logger"]


def configure(service: str, level: str = "info", stream: TextIO | None = None) -> None:
    """Configures structlog and the standard library root logger.

    Standard-library loggers (boto3, urllib3) go through the same JSON renderer at
    WARNING and above, so their output stays machine-readable.
    """
    numeric = logging.getLevelNamesMapping().get(level.upper(), logging.INFO)
    out = stream or sys.stdout

    shared: list[structlog.typing.Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True, key="time"),
        _add_service(service),
        structlog.processors.EventRenamer("msg"),
    ]
    structlog.configure(
        processors=[
            *shared,
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(sort_keys=False),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(numeric),
        logger_factory=structlog.PrintLoggerFactory(out),
        cache_logger_on_first_use=False,
    )

    handler = logging.StreamHandler(out)
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            foreign_pre_chain=shared,
            processors=[
                structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                structlog.processors.JSONRenderer(sort_keys=False),
            ],
        )
    )
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(max(numeric, logging.WARNING))


def _add_service(service: str) -> structlog.typing.Processor:
    def processor(_: Any, __: str, event: structlog.typing.EventDict) -> structlog.typing.EventDict:
        event.setdefault("service", service)
        return event

    return processor


def get_logger(name: str | None = None) -> Any:
    """A bound logger. ``name`` is added as ``logger`` when given."""
    log = structlog.get_logger()
    return log.bind(logger=name) if name else log


def bind(**values: Any) -> None:
    """Adds values to the context of every following log line in this thread or task."""
    structlog.contextvars.bind_contextvars(**values)


def bound(**values: Any) -> Any:
    """Context manager that binds values and restores the previous context on exit."""
    return structlog.contextvars.bound_contextvars(**values)


def clear() -> None:
    structlog.contextvars.clear_contextvars()

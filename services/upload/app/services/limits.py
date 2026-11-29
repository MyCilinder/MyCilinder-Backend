"""BR-LIM checks on the declared metadata (Functional Requirements §3.3, FR-UP-02).

Violations return 422 ``/problems/limit-exceeded`` with one ``errors`` entry per rule,
using the contract's rule ids (``unsupported-format``, ``max-file-size``,
``max-duration``). Malformed values (wrong type, empty title, size below 1) are 400s from
the request model instead. The declared values are not trusted: the Transcoder checks the
real file again (FR-UP-07, SEC-08).
"""

from __future__ import annotations

from app.config import Settings
from app.web.problem import FieldError, ProblemError, ProblemType


def _human_size(n: int) -> str:
    for unit, size in (("GB", 1024**3), ("MB", 1024**2), ("KB", 1024)):
        if n >= size and n % size == 0:
            return f"{n // size} {unit}"
    return f"{n} bytes"


def check(
    *, content_type: str, size_bytes: int, duration_seconds: int | None, settings: Settings
) -> None:
    errors: list[FieldError] = []
    if content_type not in settings.allowed_content_types:
        errors.append(
            FieldError(
                rule="unsupported-format",
                field="contentType",
                message="accepted types: " + ", ".join(settings.allowed_content_types),
            )
        )
    if size_bytes > settings.max_file_bytes:
        errors.append(
            FieldError(
                rule="max-file-size",
                field="sizeBytes",
                message=f"maximum is {_human_size(settings.max_file_bytes)}",
            )
        )
    if duration_seconds is not None and duration_seconds > settings.max_duration_seconds:
        errors.append(
            FieldError(
                rule="max-duration",
                field="durationSeconds",
                message=f"maximum is {settings.max_duration_seconds} seconds",
            )
        )
    if errors:
        first = errors[0]
        raise ProblemError(
            422,
            ProblemType.LIMIT_EXCEEDED,
            f"{first.field}: {first.message}",
            errors=errors,
        )

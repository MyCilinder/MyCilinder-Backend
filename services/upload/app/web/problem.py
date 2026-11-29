"""RFC 9457 Problem Details (Interface Design §1.1), mirroring ``libs/go/problem``.

Code raises :class:`ProblemError`; the handlers registered by :func:`install` turn it, and
FastAPI's own validation and routing errors, into ``application/problem+json`` responses
that carry the request's correlation id.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

CONTENT_TYPE = "application/problem+json"

# Set by the correlation middleware for the current request.
correlation_id: ContextVar[str] = ContextVar("correlation_id", default="")


class ProblemType(StrEnum):
    VALIDATION_ERROR = "/problems/validation-error"
    UNAUTHENTICATED = "/problems/unauthenticated"
    FORBIDDEN = "/problems/forbidden"
    NOT_FOUND = "/problems/not-found"
    CONFLICT = "/problems/conflict"
    LIMIT_EXCEEDED = "/problems/limit-exceeded"
    RATE_LIMITED = "/problems/rate-limited"
    QUOTA_EXCEEDED = "/problems/quota-exceeded"
    UNAVAILABLE = "/problems/unavailable"
    # Not in the public contract: unexpected failures and unsupported methods.
    INTERNAL = "/problems/internal"
    METHOD_NOT_ALLOWED = "/problems/method-not-allowed"


TITLES: dict[ProblemType, str] = {
    ProblemType.VALIDATION_ERROR: "Request validation failed",
    ProblemType.UNAUTHENTICATED: "Authentication required",
    ProblemType.FORBIDDEN: "Forbidden",
    ProblemType.NOT_FOUND: "Resource not found",
    ProblemType.CONFLICT: "Conflict",
    ProblemType.LIMIT_EXCEEDED: "Limit exceeded",
    ProblemType.RATE_LIMITED: "Too many requests",
    ProblemType.QUOTA_EXCEEDED: "Daily upload quota exceeded",
    ProblemType.UNAVAILABLE: "Service unavailable",
    ProblemType.INTERNAL: "Internal error",
    ProblemType.METHOD_NOT_ALLOWED: "Method not allowed",
}


@dataclass(frozen=True)
class FieldError:
    rule: str
    field: str | None = None
    message: str | None = None

    def to_json(self) -> dict[str, str]:
        out = {"rule": self.rule}
        if self.field is not None:
            out["field"] = self.field
        if self.message is not None:
            out["message"] = self.message
        return out


class ProblemError(Exception):
    """An error that maps to one problem response."""

    def __init__(
        self,
        status: int,
        type_: ProblemType,
        detail: str = "",
        *,
        errors: Sequence[FieldError] = (),
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(detail or type_.value)
        self.status = status
        self.type = type_
        self.detail = detail
        self.errors = list(errors)
        self.headers = dict(headers or {})


def retry_after(seconds: float) -> dict[str, str]:
    """A ``Retry-After`` header in whole seconds, at least 1."""
    return {"Retry-After": str(max(1, math.ceil(seconds)))}


def problem_response(
    path: str,
    status: int,
    type_: ProblemType,
    detail: str = "",
    *,
    errors: Sequence[FieldError] = (),
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    body: dict[str, Any] = {
        "type": type_.value,
        "title": TITLES.get(type_, "Error"),
        "status": status,
    }
    if detail:
        body["detail"] = detail
    body["instance"] = path
    body["correlationId"] = correlation_id.get()
    if errors:
        body["errors"] = [e.to_json() for e in errors]
    return JSONResponse(
        body,
        status_code=status,
        media_type=CONTENT_TYPE,
        headers={"Cache-Control": "no-store", **(headers or {})},
    )


# Pydantic error types to the contract's rule ids (FieldError.rule).
_RULES = {
    "missing": "required",
    "string_too_short": "length",
    "string_too_long": "length",
    "too_short": "length",
    "too_long": "length",
    "extra_forbidden": "unknown-field",
    "json_invalid": "json",
    "uuid_parsing": "format",
    "uuid_type": "format",
    "greater_than": "range",
    "greater_than_equal": "range",
    "less_than": "range",
    "less_than_equal": "range",
    "literal_error": "enum",
    "enum": "enum",
}


def _field_errors(exc: RequestValidationError) -> list[FieldError]:
    out: list[FieldError] = []
    for err in exc.errors():
        loc = [str(p) for p in err.get("loc", ())]
        where = loc[0] if loc else ""
        rest = loc[1:]
        field: str | None
        if where == "header" and rest:
            # FastAPI reports header names in lower case with underscores turned into dashes.
            field = "-".join(part.capitalize() for part in rest[0].split("-"))
        elif where in ("body", "path", "query") and rest:
            field = ".".join(rest)
        else:
            field = None
        if err.get("type") == "json_invalid":
            field = None
        etype = str(err.get("type", "invalid"))
        rule = _RULES.get(etype) or ("type" if etype.endswith(("_type", "_parsing")) else etype)
        out.append(FieldError(rule=rule, field=field, message=str(err.get("msg", ""))))
    return out


def install(app: FastAPI) -> None:
    """Registers the problem handlers. Unhandled exceptions are turned into a 500 problem
    by the correlation middleware, which sits inside Starlette's error middleware."""

    @app.exception_handler(ProblemError)
    async def _problem(request: Request, exc: ProblemError) -> JSONResponse:
        return problem_response(
            request.url.path,
            exc.status,
            exc.type,
            exc.detail,
            errors=exc.errors,
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = _field_errors(exc)
        first = errors[0] if errors else None
        detail = (
            f"{first.field}: {first.message}" if first and first.field else "invalid request body"
        )
        return problem_response(
            request.url.path, 400, ProblemType.VALIDATION_ERROR, detail, errors=errors
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        if exc.status_code == 404:
            return problem_response(request.url.path, 404, ProblemType.NOT_FOUND)
        if exc.status_code == 405:
            return problem_response(
                request.url.path,
                405,
                ProblemType.METHOD_NOT_ALLOWED,
                headers=dict(exc.headers or {}),
            )
        return problem_response(
            request.url.path, exc.status_code, ProblemType.INTERNAL, str(exc.detail)
        )

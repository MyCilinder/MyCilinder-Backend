"""``/healthz`` (liveness) and ``/readyz`` (readiness), as in ``libs/go/health``.

Liveness never touches dependencies, so a database outage does not restart the task.
Readiness runs every check with a timeout and returns 503 if any fails; only ``ok`` or
``fail`` per check is exposed. Redis is not a readiness check: the rate limiter fails open.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

router = APIRouter()

_NO_STORE = {"Cache-Control": "no-store"}
_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="readyz")


@dataclass(frozen=True)
class Check:
    name: str
    fn: Callable[[], None]


@router.get("/healthz", include_in_schema=False)
def healthz() -> JSONResponse:
    return JSONResponse({"status": "ok"}, headers=_NO_STORE)


@router.get("/readyz", include_in_schema=False)
def readyz(request: Request) -> JSONResponse:
    checks: list[Check] = request.app.state.readiness_checks
    timeout: float = request.app.state.readiness_timeout
    futures = {c.name: _executor.submit(c.fn) for c in checks}
    results: dict[str, str] = {}
    for name, future in futures.items():
        try:
            future.result(timeout=timeout)
            results[name] = "ok"
        except FutureTimeout:
            results[name] = "fail"
        except Exception:
            results[name] = "fail"
    ok = all(v == "ok" for v in results.values())
    return JSONResponse(
        {"status": "ok" if ok else "fail", "checks": results},
        status_code=200 if ok else 503,
        headers=_NO_STORE,
    )

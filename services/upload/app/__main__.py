"""Entry point: ``python -m app``. Loads settings (fail fast), configures JSON logging, and
serves the app with uvicorn. uvicorn's own access log is off; the correlation middleware
writes one JSON line per request instead."""

from __future__ import annotations

import sys

import uvicorn

from app.config import Settings
from app.main import create_app
from mycilinder import logging as log
from mycilinder.config import ConfigError


def main() -> int:
    log.configure("upload")
    try:
        settings = Settings.load()
    except ConfigError as exc:
        log.get_logger().error("invalid configuration", errors=exc.errors)
        return 2
    log.configure("upload", settings.log_level)
    uvicorn.run(
        create_app(settings),
        host="0.0.0.0",  # noqa: S104 - inside the container, behind the ALB
        port=settings.port,
        access_log=False,
        log_config=None,
        proxy_headers=True,
        forwarded_allow_ips="*",
        timeout_graceful_shutdown=20,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Optional tracing: OpenTelemetry for FastAPI, botocore and psycopg, exported over OTLP
to the collector sidecar, which forwards to X-Ray (Architecture §3). Mirrors
``services/transcoder/worker/tracing.py``.

Tracing turns on only when ``OTEL_EXPORTER_OTLP_ENDPOINT`` is set, so local runs and tests
have no exporter. Trace ids use the X-Ray format. Health checks are not traced, and URLs
are recorded without query strings, so presigned signatures never reach a span.
"""

from __future__ import annotations

import os
from typing import Any

from fastapi import FastAPI

_enabled = False


def setup(service_name: str = "upload") -> bool:
    """Configures the tracer provider and instruments botocore and psycopg. Call before
    any connection or client is created. Returns whether tracing is enabled."""
    global _enabled
    if _enabled or not os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return _enabled
    from opentelemetry import trace
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.instrumentation.botocore import BotocoreInstrumentor
    from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor
    from opentelemetry.sdk.extension.aws.trace import AwsXRayIdGenerator
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    provider = TracerProvider(
        resource=Resource.create({"service.name": service_name}),
        id_generator=AwsXRayIdGenerator(),
    )
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)
    BotocoreInstrumentor().instrument()  # type: ignore[no-untyped-call]
    # No SQL commenter: it would change statement text, and bound values are never
    # recorded either way.
    PsycopgInstrumentor().instrument(enable_commenter=False)
    _enabled = True
    return True


def instrument_app(app: FastAPI) -> None:
    """Adds request spans to ``app`` when tracing is enabled."""
    if not _enabled:
        return
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    FastAPIInstrumentor.instrument_app(
        app, excluded_urls="healthz,readyz", server_request_hook=_strip_query
    )


def _strip_query(span: Any, scope: dict[str, Any]) -> None:
    """Records the request target without its query string (old and new semconv keys)."""
    if span is None or not span.is_recording():
        return
    path = str(scope.get("path", ""))
    span.set_attribute("http.target", path)
    span.set_attribute("url.path", path)
    span.set_attribute("url.query", "")
    attrs = getattr(span, "attributes", None) or {}
    url = attrs.get("http.url") or attrs.get("url.full")
    if isinstance(url, str) and "?" in url:
        bare = url.split("?", 1)[0]
        span.set_attribute("http.url", bare)
        span.set_attribute("url.full", bare)


def annotate(**attributes: str) -> None:
    """Adds attributes (for example the correlation id) to the current span, if any."""
    if not _enabled:
        return
    from opentelemetry import trace

    span: Any = trace.get_current_span()
    if span.is_recording():
        for key, value in attributes.items():
            span.set_attribute(key, value)


def shutdown() -> None:
    """Flushes pending spans."""
    if not _enabled:
        return
    from opentelemetry import trace

    flush = getattr(trace.get_tracer_provider(), "shutdown", None)
    if callable(flush):
        flush()

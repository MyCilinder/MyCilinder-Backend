"""Optional tracing: OpenTelemetry with botocore instrumentation, exported over OTLP to the
collector sidecar, which forwards to X-Ray (Architecture §3).

Tracing turns on only when ``OTEL_EXPORTER_OTLP_ENDPOINT`` is set (plan decision 9), so
local runs and tests have no exporter. Trace ids use the X-Ray format.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

_tracer: Any = None


def setup(service_name: str = "transcoder") -> bool:
    """Configures tracing if an OTLP endpoint is set. Returns whether it is enabled."""
    global _tracer
    if not os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return False
    from opentelemetry import trace
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.instrumentation.botocore import BotocoreInstrumentor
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
    _tracer = trace.get_tracer("mycilinder.transcoder")
    return True


@contextmanager
def span(name: str, **attributes: str | int | float) -> Iterator[None]:
    """A span when tracing is enabled, otherwise nothing."""
    if _tracer is None:
        yield
        return
    with _tracer.start_as_current_span(name, attributes=attributes):
        yield


def shutdown() -> None:
    if _tracer is None:
        return
    from opentelemetry import trace

    provider = trace.get_tracer_provider()
    flush = getattr(provider, "shutdown", None)
    if callable(flush):
        flush()

from __future__ import annotations

import io
import json

from worker import tracing
from worker.metrics import Metrics


def test_emf_line_schema() -> None:
    buf = io.StringIO()
    Metrics("NS", "transcoder", stream=buf).emit(
        {"JobSucceeded": 1, "JobDurationSeconds": 12.5}, videoId="v"
    )
    line = json.loads(buf.getvalue())
    directive = line["_aws"]["CloudWatchMetrics"][0]
    assert directive["Namespace"] == "NS"
    assert directive["Dimensions"] == [["Service"]]
    assert directive["Metrics"] == [
        {"Name": "JobSucceeded", "Unit": "Count"},
        {"Name": "JobDurationSeconds", "Unit": "Seconds"},
    ]
    assert isinstance(line["_aws"]["Timestamp"], int)
    assert line["Service"] == "transcoder"
    assert line["JobSucceeded"] == 1 and line["JobDurationSeconds"] == 12.5
    assert line["videoId"] == "v"


def test_disabled_metrics_write_nothing() -> None:
    buf = io.StringIO()
    Metrics(enabled=False, stream=buf).emit({"JobFailed": 1})
    assert buf.getvalue() == ""


def test_tracing_is_noop_without_endpoint(monkeypatch: object) -> None:
    import os

    os.environ.pop("OTEL_EXPORTER_OTLP_ENDPOINT", None)
    assert tracing.setup() is False
    with tracing.span("x", a=1):
        pass
    tracing.shutdown()

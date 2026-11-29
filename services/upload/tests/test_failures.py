"""Dependency failures (503), tracing, and what reaches the logs."""

from __future__ import annotations

import io
import json
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
import psycopg_pool
import pytest

from app import tracing
from app.db import Database
from app.storage.presigner import StorageError
from mycilinder import logging as log
from tests.conftest import Api, make_api
from tests.fakes import Issuer
from tests.test_create import SMALL, URL
from tests.test_refresh import BIG, _create


class _BrokenDB(Database):
    """Raises ``error`` when a transaction starts, like a pool or connection failure."""

    def __init__(self, error: Exception) -> None:
        self.error = error

    @contextmanager
    def transaction(self) -> Iterator[Any]:
        raise self.error
        yield

    def ping(self) -> None:
        raise self.error

    def close(self) -> None:
        pass


@pytest.mark.parametrize(
    "error",
    [
        psycopg_pool.PoolTimeout("couldn't get a connection after 5.00 sec"),
        psycopg.OperationalError("connection refused"),
        psycopg.errors.QueryCanceled("canceling statement due to statement timeout"),
        psycopg.errors.AdminShutdown("terminating connection due to administrator command"),
        psycopg.InterfaceError("the connection is closed"),
    ],
    ids=["pool-timeout", "refused", "statement-timeout", "admin-shutdown", "closed"],
)
@pytest.mark.parametrize(
    ("path", "body"),
    [
        (URL, SMALL),
        (f"{URL}/{uuid.uuid4()}/urls", None),
        (f"{URL}/{uuid.uuid4()}/complete", {"parts": [{"partNumber": 1, "eTag": '"e"'}]}),
    ],
    ids=["create", "urls", "complete"],
)
def test_database_failures_are_503(issuer: Issuer, error: Exception, path: str, body: Any) -> None:
    for api in make_api(issuer, _BrokenDB(error)):
        r = api.client.post(
            path, json=body, headers=api.headers(uuid.uuid4(), "k", **{"X-Correlation-Id": "c-db"})
        )
        assert r.status_code == 503, r.text
        problem = r.json()
        assert problem["type"] == "/problems/unavailable"
        assert problem["correlationId"] == "c-db"
        assert r.headers["Retry-After"] == "5"
        assert r.headers["Content-Type"] == "application/problem+json"
        # Liveness does not depend on the database.
        assert api.client.get("/healthz").status_code == 200
        assert api.client.get("/readyz").status_code == 503


def test_database_error_details_are_not_exposed(issuer: Issuer) -> None:
    for api in make_api(issuer, _BrokenDB(psycopg.OperationalError("host=10.0.3.7 secret"))):
        r = api.client.post(URL, json=SMALL, headers=api.headers(uuid.uuid4(), "k"))
        assert r.status_code == 503
        assert "10.0.3.7" not in r.text


@pytest.mark.db
def test_storage_failure_on_create_is_503_and_writes_nothing(
    issuer: Issuer, database: Database, users: Callable[[], uuid.UUID], admin_url: str
) -> None:
    user = users()
    for api in make_api(issuer, database):
        api.storage.create_error = StorageError("create multipart upload: SlowDown")
        r = api.client.post(URL, json=BIG, headers=api.headers(user, "k"))
        assert r.status_code == 503
        assert r.json()["type"] == "/problems/unavailable"
    with psycopg.connect(admin_url) as conn:
        row = conn.execute(
            "SELECT (SELECT count(*) FROM catalog.videos WHERE owner_id = %s),"
            " (SELECT count(*) FROM upload.daily_quota WHERE user_id = %s)",
            (user, user),
        ).fetchone()
    assert row == (0, 0)


# -- logs ------------------------------------------------------------------------------


@pytest.fixture
def captured_logs() -> Iterator[io.StringIO]:
    stream = io.StringIO()
    log.configure("upload", "debug", stream=stream)
    yield stream
    log.configure("upload")


@pytest.mark.db
def test_logs_never_contain_tokens_or_signed_urls(
    api: Api, users: Callable[[], uuid.UUID], captured_logs: io.StringIO
) -> None:
    user = users()
    headers = api.headers(user, "k-log")
    token = headers["Authorization"].removeprefix("Bearer ")
    vid = _create(api, user, BIG, key="k-big")
    api.client.post(URL, json=SMALL, headers=headers)
    api.client.post(f"{URL}/{vid}/urls", json={"partNumbers": [1]}, headers=api.headers(user))
    api.storage.complete_error = StorageError("complete multipart upload: InternalError")
    api.client.post(
        f"{URL}/{vid}/complete",
        json={"parts": [{"partNumber": 1, "eTag": '"e"'}]},
        headers=api.headers(user),
    )

    text = captured_logs.getvalue()
    lines = [json.loads(line) for line in text.splitlines()]
    assert [x["status"] for x in lines if x.get("msg") == "request"] == [201, 201, 200, 503]
    for secret in (token, "sig=put", "uploadId=", "partNumber=", "X-Amz-"):
        assert secret not in text
    # Every line is JSON with the request's correlation id.
    assert all(x.get("correlationId") for x in lines if x.get("msg") == "request")


# -- tracing ---------------------------------------------------------------------------


def test_tracing_is_off_without_an_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    monkeypatch.setattr(tracing, "_enabled", False)
    assert tracing.setup() is False
    tracing.annotate(x="y")  # no-op
    tracing.shutdown()  # no-op


def test_request_spans_carry_route_and_correlation_id_but_no_query(
    issuer: Issuer, monkeypatch: pytest.MonkeyPatch
) -> None:
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(tracing, "_enabled", True)
    monkeypatch.setattr(
        FastAPIInstrumentor,
        "instrument_app",
        _with_provider(FastAPIInstrumentor.instrument_app, provider),
    )
    for api in make_api(issuer, _BrokenDB(psycopg.OperationalError("down"))):
        api.client.get("/healthz")
        api.client.post(
            f"{URL}?x=secret",
            json=SMALL,
            headers=api.headers(uuid.uuid4(), "k", **{"X-Correlation-Id": "c-trace"}),
        )
    spans = exporter.get_finished_spans()
    servers = [s for s in spans if s.kind.name == "SERVER"]
    assert len(servers) == 1, [s.name for s in spans]  # /healthz is excluded
    span = servers[0]
    attrs = dict(span.attributes or {})
    assert attrs.get("correlation_id") == "c-trace"
    assert attrs.get("http.route") == "/api/v1/uploads"
    assert "secret" not in json.dumps({k: str(v) for k, v in attrs.items()})


def _with_provider(original: Any, provider: Any) -> Any:
    def instrument(app: Any, **kwargs: Any) -> None:
        original(app, tracer_provider=provider, **kwargs)

    return instrument


def test_setup_with_an_endpoint_instruments_and_shuts_down() -> None:
    """In a subprocess: setup() replaces global state (tracer provider, botocore and
    psycopg patches) that must not leak into the other tests."""
    import os
    import subprocess
    import sys

    code = (
        "from app import tracing\n"
        "assert tracing.setup() is True\n"
        "assert tracing.setup() is True\n"  # idempotent
        "import psycopg\n"
        "from opentelemetry import trace\n"
        "assert type(trace.get_tracer_provider()).__name__ == 'TracerProvider'\n"
        "tracing.shutdown()\n"
        "print('ok')\n"
    )
    env = {**os.environ, "OTEL_EXPORTER_OTLP_ENDPOINT": "http://127.0.0.1:9"}
    out = subprocess.run(  # noqa: S603 - fixed interpreter and code
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "ok"

from __future__ import annotations

import io
import json

from fastapi import FastAPI, Header
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict, Field

from app.main import create_app
from app.web.problem import FieldError, ProblemError, ProblemType
from mycilinder import logging as log
from tests.conftest import make_settings


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=100)


def _app(**env: str) -> FastAPI:
    app = create_app(make_settings(env))

    @app.post("/api/v1/echo")
    def echo(
        body: _Body, key: str = Header(alias="Idempotency-Key", min_length=1)
    ) -> dict[str, str]:
        return {"title": body.title}

    @app.get("/api/v1/conflict")
    def conflict() -> None:
        raise ProblemError(
            409,
            ProblemType.CONFLICT,
            "Video is not in PENDING_UPLOAD.",
            errors=[FieldError(rule="status")],
            headers={"Retry-After": "3"},
        )

    @app.get("/api/v1/boom")
    def boom() -> None:
        raise RuntimeError("kaboom")

    return app


def test_healthz() -> None:
    r = TestClient(_app()).get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}
    assert r.headers["Cache-Control"] == "no-store"
    assert r.headers["X-Correlation-Id"]


def test_correlation_id_echoed_or_generated() -> None:
    client = TestClient(_app())
    assert (
        client.get("/healthz", headers={"X-Correlation-Id": "abc-123"}).headers["X-Correlation-Id"]
        == "abc-123"
    )
    generated = client.get("/healthz", headers={"X-Correlation-Id": "bad id\n"}).headers[
        "X-Correlation-Id"
    ]
    assert generated != "bad id\n"
    assert len(generated) == 36


def test_unknown_route_is_problem_404() -> None:
    r = TestClient(_app()).get("/api/v1/nope", headers={"X-Correlation-Id": "c1"})
    assert r.status_code == 404
    assert r.headers["Content-Type"] == "application/problem+json"
    body = r.json()
    assert body["type"] == "/problems/not-found"
    assert body["instance"] == "/api/v1/nope"
    assert body["correlationId"] == "c1"


def test_problem_error_maps_status_errors_and_headers() -> None:
    r = TestClient(_app()).get("/api/v1/conflict")
    assert r.status_code == 409
    assert r.headers["Retry-After"] == "3"
    body = r.json()
    assert body["title"] == "Conflict"
    assert body["detail"] == "Video is not in PENDING_UPLOAD."
    assert body["errors"] == [{"rule": "status"}]
    assert body["correlationId"] == r.headers["X-Correlation-Id"]


def test_validation_errors_list_each_field() -> None:
    client = TestClient(_app())
    r = client.post("/api/v1/echo", json={"title": "", "extra": 1})
    assert r.status_code == 400
    body = r.json()
    assert body["type"] == "/problems/validation-error"
    found = {(e.get("field"), e["rule"]) for e in body["errors"]}
    assert ("title", "length") in found
    assert ("extra", "unknown-field") in found
    assert ("Idempotency-Key", "required") in found


def test_malformed_json_is_400() -> None:
    r = TestClient(_app()).post(
        "/api/v1/echo",
        content=b"{not json",
        headers={"Content-Type": "application/json", "Idempotency-Key": "k"},
    )
    assert r.status_code == 400
    assert r.json()["errors"][0]["rule"] == "json"


def test_unhandled_error_is_problem_500_with_correlation_id() -> None:
    stream = io.StringIO()
    log.configure("upload", stream=stream)
    r = TestClient(_app(), raise_server_exceptions=False).get(
        "/api/v1/boom", headers={"X-Correlation-Id": "c-500"}
    )
    assert r.status_code == 500
    assert r.json()["type"] == "/problems/internal"
    assert r.headers["X-Correlation-Id"] == "c-500"
    lines = [json.loads(line) for line in stream.getvalue().splitlines()]
    errors = [x for x in lines if x["msg"] == "unhandled error"]
    assert errors and errors[0]["correlationId"] == "c-500"
    requests = [x for x in lines if x["msg"] == "request"]
    assert requests[-1]["status"] == 500


def test_origin_check() -> None:
    client = TestClient(_app(ORIGIN_VERIFY_ENABLED="true", ORIGIN_VERIFY_SECRET="s3cret"))
    assert client.get("/api/v1/nope").status_code == 403
    assert client.get("/api/v1/nope", headers={"X-Origin-Verify": "wrong"}).status_code == 403
    assert client.get("/api/v1/nope", headers={"X-Origin-Verify": "s3cret"}).status_code == 404
    # Health checks come from the ALB, not CloudFront.
    assert client.get("/healthz").status_code == 200


def test_readyz_reports_failed_check() -> None:
    from app.api.health import Check

    app = _app()

    def broken() -> None:
        raise ConnectionError("db down")

    app.state.readiness_checks = [Check("db", broken), Check("other", lambda: None)]
    r = TestClient(app).get("/readyz")
    assert r.status_code == 503
    assert r.json() == {"status": "fail", "checks": {"db": "fail", "other": "ok"}}

import io
import json
import logging

from mycilinder import logging as mlog


def _lines(buf: io.StringIO) -> list[dict[str, object]]:
    return [json.loads(line) for line in buf.getvalue().splitlines() if line.strip()]


def test_json_line_with_bound_context() -> None:
    buf = io.StringIO()
    mlog.configure("svc", "info", stream=buf)
    mlog.clear()
    log = mlog.get_logger("test")
    with mlog.bound(videoId="v1"):
        log.info("hello", step="probe")
    log.debug("hidden")
    log.info("after")

    lines = _lines(buf)
    assert len(lines) == 2
    first = lines[0]
    assert first["msg"] == "hello"
    assert first["level"] == "info"
    assert first["service"] == "svc"
    assert first["videoId"] == "v1"
    assert first["step"] == "probe"
    assert str(first["time"]).endswith("Z")
    assert "videoId" not in lines[1]


def test_stdlib_warnings_are_json() -> None:
    buf = io.StringIO()
    mlog.configure("svc", "info", stream=buf)
    logging.getLogger("botocore").warning("careful %s", "now")
    logging.getLogger("botocore").info("too chatty")
    lines = _lines(buf)
    assert len(lines) == 1
    assert lines[0]["msg"] == "careful now"
    assert lines[0]["service"] == "svc"

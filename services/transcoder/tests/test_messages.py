from __future__ import annotations

import json
from urllib.parse import quote_plus

import pytest

from worker.messages import parse_body, s3_event_body, video_id_from_key

BUCKET = "raw-videos-dev"
VID = "8d0c1e2a-3b4c-4d5e-8f60-718293a4b5c6"


def test_valid_event() -> None:
    parsed = parse_body(s3_event_body(BUCKET, f"raw/{VID}/source"), BUCKET)
    assert [j.video_id for j in parsed.jobs] == [VID]
    assert parsed.jobs[0].key == f"raw/{VID}/source"
    assert parsed.ignored == []


def test_test_event_is_ignored() -> None:
    body = json.dumps({"Service": "Amazon S3", "Event": "s3:TestEvent", "Bucket": BUCKET})
    parsed = parse_body(body, BUCKET)
    assert parsed.jobs == []
    assert parsed.ignored == ["s3:TestEvent"]


def test_url_encoded_key() -> None:
    body = s3_event_body(BUCKET, quote_plus(f"raw/{VID}/source", safe="/"))
    assert parse_body(body, BUCKET).jobs[0].video_id == VID
    # A key that only matches after decoding must not be trusted before it.
    odd = s3_event_body(BUCKET, f"raw/{VID}/source+extra")
    assert parse_body(odd, BUCKET).jobs == []


@pytest.mark.parametrize(
    "key",
    [
        f"raw/{VID}/source.mp4",
        f"raw/{VID.upper()}/source",
        f"raw/{VID}/",
        "raw/not-a-uuid/source",
        f"videos/{VID}/source",
        f"raw/{VID}/source/x",
        f"raw/../{VID}/source",
    ],
)
def test_bad_keys_are_ignored(key: str) -> None:
    parsed = parse_body(s3_event_body(BUCKET, key), BUCKET)
    assert parsed.jobs == []
    assert len(parsed.ignored) == 1


def test_other_bucket_is_ignored() -> None:
    parsed = parse_body(s3_event_body("someone-else", f"raw/{VID}/source"), BUCKET)
    assert parsed.jobs == []
    assert "not RAW_BUCKET" in parsed.ignored[0]


@pytest.mark.parametrize(
    "body", ["", "not json", "[]", "{}", '{"Records": []}', '{"Records": [1]}', "null"]
)
def test_garbage_never_raises(body: str) -> None:
    parsed = parse_body(body, BUCKET)
    assert parsed.jobs == []
    assert parsed.ignored


def test_non_create_events_are_ignored() -> None:
    data = json.loads(s3_event_body(BUCKET, f"raw/{VID}/source"))
    data["Records"][0]["eventName"] = "ObjectRemoved:Delete"
    assert parse_body(json.dumps(data), BUCKET).jobs == []


def test_multiple_records_deduplicated() -> None:
    other = "11111111-2222-4333-8444-555555555555"
    data = json.loads(s3_event_body(BUCKET, f"raw/{VID}/source"))
    rec = data["Records"][0]
    rec2 = json.loads(json.dumps(rec))
    rec2["s3"]["object"]["key"] = f"raw/{other}/source"
    data["Records"] = [rec, rec2, rec]
    parsed = parse_body(json.dumps(data), BUCKET)
    assert [j.video_id for j in parsed.jobs] == [VID, other]


def test_video_id_from_key() -> None:
    assert video_id_from_key(f"raw/{VID}/source") == VID
    assert video_id_from_key("raw/x/source") is None

from __future__ import annotations

import pytest

from app.config import MIB
from mycilinder.config import ConfigError
from tests.conftest import make_settings


def test_defaults_follow_br_lim() -> None:
    s = make_settings()
    assert s.max_file_bytes == 1024**3
    assert s.max_duration_seconds == 600
    assert s.allowed_content_types == ("video/mp4", "video/quicktime", "video/webm")
    assert s.daily_upload_quota == 5
    assert s.single_put_max_bytes == 100 * MIB
    assert s.part_size_bytes == 64 * MIB
    assert s.url_ttl_seconds == 900
    assert s.raw_key_prefix == "raw"
    assert s.db_pool_max == 5
    assert s.issuer == "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_TEST"
    assert s.jwks_url.endswith("/us-east-1_TEST/.well-known/jwks.json")


def test_reports_every_problem_at_once() -> None:
    with pytest.raises(ConfigError) as info:
        make_settings(
            {
                "DATABASE_URL": "",
                "RAW_BUCKET": "",
                "ORIGIN_VERIFY_ENABLED": "true",
                "PART_SIZE_BYTES": "1024",
                "UPLOAD_URL_TTL": "10s",
            }
        )
    joined = "\n".join(info.value.errors)
    for key in (
        "DATABASE_URL",
        "RAW_BUCKET",
        "ORIGIN_VERIFY_SECRET",
        "PART_SIZE_BYTES",
        "UPLOAD_URL_TTL",
    ):
        assert key in joined


def test_issuer_override_makes_pool_id_optional() -> None:
    s = make_settings({"COGNITO_USER_POOL_ID": "", "COGNITO_ISSUER": "http://issuer.test"})
    assert s.issuer == "http://issuer.test"
    assert s.jwks_url == "http://issuer.test/.well-known/jwks.json"


def test_part_size_must_fit_s3_part_limit() -> None:
    with pytest.raises(ConfigError):
        make_settings({"MAX_FILE_BYTES": str(100 * 1024**3), "PART_SIZE_BYTES": str(5 * MIB)})

"""Service settings from environment variables.

Limits default to BR-LIM (Functional Requirements §3.3); the demo may set stricter values.
Title and description lengths are not here: they are part of the API contract (400), and
the ``catalog.videos`` CHECK constraints enforce the same bounds.
Database credentials arrive as ``DATABASE_URL``: on ECS the task definition injects it from
Secrets Manager, so the service never calls Secrets Manager itself.
"""

from __future__ import annotations

from dataclasses import dataclass

from mycilinder.config import Loader

MIB = 1024 * 1024
# S3 multipart rules: parts of at least 5 MiB (except the last) and at most 10,000 parts.
S3_MIN_PART_BYTES = 5 * MIB
S3_MAX_PARTS = 10_000

DEFAULT_CONTENT_TYPES = ["video/mp4", "video/quicktime", "video/webm"]


@dataclass(frozen=True)
class Settings:
    port: int
    log_level: str

    origin_verify_enabled: bool
    origin_verify_secret: str

    database_url: str
    db_pool_max: int
    db_pool_timeout: float

    redis_addr: str
    redis_password: str
    redis_tls: bool
    rate_uploads_per_min: int
    rate_writes_per_min: int

    cognito_region: str
    cognito_user_pool_id: str
    cognito_client_id: str
    # Overrides for tests; empty in deployments.
    cognito_issuer: str
    cognito_jwks_url: str

    aws_region: str
    raw_bucket: str
    # Prefix of the raw object key. raw/{videoId}/source in every environment except the
    # aws tests, which write outside raw/ so they do not trigger the transcode queue.
    raw_key_prefix: str

    max_file_bytes: int
    max_duration_seconds: int
    allowed_content_types: tuple[str, ...]
    daily_upload_quota: int
    single_put_max_bytes: int
    part_size_bytes: int
    url_ttl_seconds: int

    @property
    def issuer(self) -> str:
        return (
            self.cognito_issuer
            or f"https://cognito-idp.{self.cognito_region}.amazonaws.com/{self.cognito_user_pool_id}"
        )

    @property
    def jwks_url(self) -> str:
        return self.cognito_jwks_url or self.issuer + "/.well-known/jwks.json"

    @classmethod
    def load(cls, env: Loader | None = None) -> Settings:
        """Reads every setting and raises ``ConfigError`` listing all problems at once."""
        env = env or Loader.from_env()

        origin_enabled = env.boolean("ORIGIN_VERIFY_ENABLED", True)
        origin_secret = env.string("ORIGIN_VERIFY_SECRET")
        if origin_enabled and not origin_secret:
            env.fail("ORIGIN_VERIFY_SECRET", "is required when ORIGIN_VERIFY_ENABLED is true")

        issuer = env.string("COGNITO_ISSUER")
        pool_id = (
            env.string("COGNITO_USER_POOL_ID") if issuer else env.required("COGNITO_USER_POOL_ID")
        )

        part_size = env.integer("PART_SIZE_BYTES", 64 * MIB, minimum=S3_MIN_PART_BYTES)
        max_file = env.integer("MAX_FILE_BYTES", 1024**3, minimum=1)
        if part_size and max_file and -(-max_file // part_size) > S3_MAX_PARTS:
            env.fail("PART_SIZE_BYTES", "too small: MAX_FILE_BYTES would need over 10000 parts")

        prefix = env.string("RAW_KEY_PREFIX", "raw").strip("/")
        if not prefix:
            env.fail("RAW_KEY_PREFIX", "must not be empty")

        settings = cls(
            port=env.integer("PORT", 8000, minimum=1, maximum=65535),
            log_level=env.string("LOG_LEVEL", "info"),
            origin_verify_enabled=origin_enabled,
            origin_verify_secret=origin_secret,
            database_url=env.required("DATABASE_URL"),
            db_pool_max=env.integer("DB_POOL_MAX", 5, minimum=1, maximum=50),
            db_pool_timeout=env.duration("DB_POOL_TIMEOUT", 5.0),
            redis_addr=env.string("REDIS_ADDR", "127.0.0.1:6379"),
            redis_password=env.string("REDIS_PASSWORD"),
            redis_tls=env.boolean("REDIS_TLS", False),
            rate_uploads_per_min=env.integer("RATE_UPLOADS_PER_MIN", 1, minimum=1),
            rate_writes_per_min=env.integer("RATE_WRITES_PER_MIN", 20, minimum=1),
            cognito_region=env.string("COGNITO_REGION", "us-east-1"),
            cognito_user_pool_id=pool_id,
            cognito_client_id=env.required("COGNITO_CLIENT_ID"),
            cognito_issuer=issuer,
            cognito_jwks_url=env.string("COGNITO_JWKS_URL"),
            aws_region=env.string("AWS_REGION", "us-east-1"),
            raw_bucket=env.required("RAW_BUCKET"),
            raw_key_prefix=prefix,
            max_file_bytes=max_file,
            max_duration_seconds=env.integer("MAX_DURATION_SECONDS", 600, minimum=1),
            allowed_content_types=tuple(
                env.string_list("ALLOWED_CONTENT_TYPES", DEFAULT_CONTENT_TYPES)
            ),
            daily_upload_quota=env.integer("DAILY_UPLOAD_QUOTA", 5, minimum=1),
            single_put_max_bytes=env.integer("SINGLE_PUT_MAX_BYTES", 100 * MIB, minimum=1),
            part_size_bytes=part_size,
            url_ttl_seconds=int(env.duration("UPLOAD_URL_TTL", 900.0)),
        )
        if not 60 <= settings.url_ttl_seconds <= 7 * 24 * 3600:
            env.fail("UPLOAD_URL_TTL", "must be between 1m and 168h (S3 presign limit)")
        env.raise_if_errors()
        return settings

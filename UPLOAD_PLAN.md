# Implementation Plan: Upload / Ingest service

Branch: `feat/uploads`. Service: `services/upload` (Python, FastAPI).

## Problem statement

`services/upload` holds only a placeholder Dockerfile. The service has to be built as the
docs specify (`docs/openapi.yaml` `/uploads*`, Architecture §2–4, `c4-level3-upload.puml`,
FR-UP, BR-LIM). It must run locally through Compose and on ECS from the image that the
existing `publish-images.yml` workflow already builds.

## Requirements

- Work on the branch `feat/uploads`. This plan is the first commit.
- Endpoints, exactly as in `openapi.yaml`:
  - `POST /api/v1/uploads` returns 201. Requires an `Idempotency-Key` header.
  - `POST /api/v1/uploads/{videoId}/urls` returns 200. Owner only.
  - `POST /api/v1/uploads/{videoId}/complete` returns 204. Owner only.
- The HTTP pieces (JWT validation, `X-Origin-Verify` check, correlation id, Problem Details,
  `/healthz` and `/readyz`) live inside `services/upload/app`. The service reuses the
  `libs/python` config loader and JSON logging. The image is built from the repository root,
  like the transcoder's, so the image pushed to ECR is self-contained.
- Per-user rate limit in Redis: a port of the Go fixed-window limiter
  (`libs/go/middleware/ratelimit`) that fails open when Redis is unreachable. Limits:
  1 upload/min for `POST /uploads`, 20 writes/min for `/urls` and `/complete`.
- Tests: offline unit tests; integration tests against the Compose Postgres and Redis
  (marker `db`); tests against the AWS dev stack through `AWS_PROFILE` (marker `aws`,
  skipped by default), as in the transcoder.
- No new GitHub Actions workflow. `upload` is already in the publish matrix.

## Decisions

1. **New columns on `upload.upload_requests`** (migration `upload/000002`): `request_hash`,
   `content_type`, `size_bytes`, `part_count`. The idempotency body check needs the hash, and
   re-signing URLs needs the content type and size. `upload_svc` cannot read
   `catalog.videos`, so these values are kept in the Upload schema.
2. **Upload reads `catalog.v_video_visibility`** (migration `catalog/000002` grants `SELECT`
   to `upload_svc`). `/urls` and `/complete` must return 409 when the video is no longer
   `PENDING_UPLOAD`, and only Catalog changes the status. This follows the existing rule
   that the schema that owns a view grants it to its readers. Architecture §4.1 and the Data
   Design are updated from "Upload reads: none".
3. **Database credentials arrive as `DATABASE_URL`.** On ECS the task definition injects the
   value from Secrets Manager, as for Catalog. The service makes no Secrets Manager call.
4. **`aws` tests write under a test-only key prefix outside `raw/`**, so they do not fire
   `ObjectCreated` and do not put jobs on the shared transcode queue. They delete their
   objects afterwards.

## Background

- `upload_svc` has `INSERT` on `catalog.videos` without `RETURNING` (no `SELECT`), so the
  service generates the `videoId` (uuid4). It has `SELECT`, `INSERT`, `UPDATE` on `upload.*`.
- RDS Proxy rules (Architecture §3): `psycopg` 3 with `psycopg_pool`,
  `prepare_threshold=None`, at most 5 connections, no session `SET`.
- The local gateway already routes `^/api/v1/uploads(/|$)` to `upload:8000`. The `upload_svc`
  role is bootstrapped with `search_path=upload`; queries use fully qualified names.
- Errors (Interface Design §1.1):
  - 400 `validation-error`: malformed body, wrong type or length.
  - 422 `limit-exceeded`: format, size, declared duration. Rules `unsupported-format`,
    `max-file-size`, `max-duration`. These live in `limits.py`, not in the Pydantic model,
    so they return 422 and not 400.
  - 429 `quota-exceeded` with `Retry-After` set to the next UTC midnight, or
    429 `rate-limited`.
  - 409 `conflict`, 503 `unavailable`.
- Upload plan: up to 100 MiB, one presigned PUT that signs `Content-Type` and
  `Content-Length`. Larger files use multipart with 64 MiB parts (1 GB gives 16 parts). URLs
  expire after 15 minutes. All limits are configuration.
- To verify in the `aws` tests: a SigV4 presigned PUT rejects a mismatched
  `Content-Length`. The S3 client uses `signature_version=s3v4` and the regional
  virtual-hosted endpoint.

## Proposed solution

```mermaid
sequenceDiagram
  participant C as Client
  participant U as Upload API
  participant R as Redis
  participant DB as Postgres / RDS Proxy
  participant S3 as S3 raw-videos
  C->>U: POST /uploads (JWT, Idempotency-Key)
  U->>U: origin check, JWT, body (400), limits (422)
  U->>DB: lookup (user, key)
  alt key exists
    U->>U: hash differs, so 409
    U->>S3: re-sign URLs (no quota, no rate-limit hit)
  else new key
    U->>R: rate-limit hit (fail open), 429 if over
    U->>DB: BEGIN, insert upload_requests, quota upsert (429 if full), insert catalog.videos
    U->>S3: CreateMultipartUpload (if > 100 MiB), store upload id
    U->>DB: COMMIT
    U->>S3: presign PUT or parts
  end
  U-->>C: 201 + Location + no-store
```

Module layout under `services/upload/app/`:

| Module | Responsibility |
|--------|----------------|
| `main.py` | App factory, lifespan (pool, Redis, S3 client) |
| `config.py` | Settings through `mycilinder.config.Loader` |
| `api/uploads.py`, `api/health.py` | Routers and request/response models |
| `http/` | Problem Details, correlation id, origin check, JWT auth |
| `services/uploads.py`, `limits.py`, `plan.py` | Orchestration, BR-LIM checks, PUT or multipart |
| `repositories/` | Idempotency, quota, video writer, video status |
| `storage/presigner.py` | boto3 S3 presigning and multipart |
| `ratelimit.py` | Redis fixed-window limiter |
| `tracing.py` | OpenTelemetry, only when an OTLP endpoint is set |

Handlers are synchronous (`def`), so FastAPI runs them in its thread pool, which suits the
synchronous psycopg pool, redis-py and boto3.

## Tasks

### Task 1: Branch and plan
Create `feat/uploads` from an up-to-date `main` (stop if the tree is dirty), write this file,
commit. **Demo:** `git log` on `feat/uploads` shows the plan commit.

### Task 2: Service skeleton, middleware, liveness
- `pyproject.toml` like the transcoder's (ruff, black, mypy strict, markers `aws` and `db`,
  `-m 'not aws'`). Dependencies: fastapi, uvicorn, pydantic, psycopg[binary] +
  psycopg_pool, redis, boto3, PyJWT[crypto], tenacity, mycilinder-libs.
- `config.py` reports every error at once.
- Correlation id middleware (read or generate `X-Correlation-Id`, echo it, bind it to logs).
  Origin check (`ORIGIN_VERIFY_ENABLED`, `ORIGIN_VERIFY_SECRET`, `hmac.compare_digest`, 403).
- Problem Details handlers: validation (400 with `errors[]`), unknown route (404),
  unhandled error (500, logged). `GET /healthz`.
- **Tests:** correlation id generated and echoed; origin header missing, wrong, right;
  validation body shape; `instance` and `correlationId` set.
- **Demo:** `uvicorn app.main:app`, `curl /healthz`, unknown path returns a problem+json 404.

### Task 3: Container, Compose, readiness
- Multi-stage Dockerfile from the repository root (copies `libs/python` and
  `services/upload`), non-root, uvicorn on 8000, works with a read-only root filesystem,
  `HEALTHCHECK` on `/healthz`.
- `ConnectionPool(max_size=5, prepare_threshold=None)` opened at startup, closed at shutdown.
  `/readyz` pings the database, 503 on failure.
- Compose service `upload`: `env_file` `services/upload/.env`, `DATABASE_URL` for
  `upload_svc`, `REDIS_ADDR=redis:6379`, `~/.aws` mount and host UID like Catalog, port
  `${UPLOAD_PORT:-8002}:8000`, depends on `migrate-upload`, `migrate-catalog`, `redis`.
  Gateway depends on `upload`. Add `.env.example`.
- **Tests:** `/readyz` with a failing fake pool; a `db` test against Compose Postgres.
- **Demo:** `docker compose up -d upload`, `/readyz` is 200; stop postgres, it turns 503.

### Task 4: Migrations and repositories
- `upload/000002`: `request_hash text NOT NULL`, `content_type`, `size_bytes`,
  `part_count`, with a down migration.
- `catalog/000002`: `GRANT SELECT ON catalog.v_video_visibility TO upload_svc`, with a down
  migration.
- Repositories: idempotency (`find`, `insert ... ON CONFLICT DO NOTHING`,
  `set_multipart_id`, `get_by_video`), quota (the atomic upsert, limit as a parameter, no
  row means full), video writer (`INSERT` without `RETURNING`), video status reader. All
  parameterized; each takes a connection so one transaction spans them.
- **Tests (`db`):** quota stops at N, also under concurrency; key conflict detected; video
  insert works under `upload_svc` grants; status read works and `UPDATE` is denied.

### Task 5: Upload planner and S3 presigner
- `plan.py`: PUT up to `SINGLE_PUT_MAX_BYTES`, otherwise multipart, `ceil(size/part)` parts,
  `expiresAt` = now + 15 min with an injectable clock.
- `presigner.py`: `presign_put`, `create_multipart`, `presign_parts`, `complete_multipart`;
  s3v4, regional endpoint, key `raw/{videoId}/source`; tenacity retries on throttling and
  5xx.
- **Tests:** plan boundaries (100 MiB, 100 MiB + 1, 1 GB = 16 parts); signed headers in the
  URL; multipart calls with botocore `Stubber`. `aws`: correct PUT succeeds, wrong
  `Content-Length` fails, two-part multipart completes, objects cleaned up.

### Task 6: `POST /uploads` happy path
- JWT: PyJWT `PyJWKClient` against the Cognito JWKS; checks `iss`, `token_use=access`,
  `client_id`, `exp`; `sub` must be a UUID. 401 with
  `WWW-Authenticate: Bearer error="invalid_token"`.
- Pydantic models with `extra="forbid"` and camelCase aliases. `limits.py` returns 422 with
  rule names. `Idempotency-Key` 1–255 characters, else 400.
- One transaction: request row, quota, video row; for multipart, `CreateMultipartUpload` and
  store the id; commit; presign. 201 with `Location: /api/v1/videos/{id}` and
  `Cache-Control: no-store`.
- **Tests:** fakes plus a test RSA issuer: 401 cases (missing, expired, ID token, wrong
  client), 400 and 422 cases, PUT and MULTIPART shapes; `db` test of the rows written.

### Task 7: Idempotent replay, key conflict, daily quota
- SHA-256 of the canonical JSON of the validated body. Same key and hash: 201 with the
  original `videoId` and fresh URLs, no quota. Different hash: 409. A race on the same key
  falls back to replay.
- Quota full: roll back, 429 `quota-exceeded`, `Retry-After` = seconds to UTC midnight.
- **Tests:** replay keeps the id and quota; different body is 409; 6th upload is 429 with
  the right `Retry-After`; concurrent identical requests create one video (`db`).

### Task 8: Per-user rate limiting (Redis)
- Port of the Go `Limiter`: `INCR`, `EXPIRE NX`, `PTTL` in a `MULTI` pipeline, keys
  `rl:<prefix>:<sub>`, fail open with a warning. Config `REDIS_ADDR`, `REDIS_PASSWORD`,
  `REDIS_TLS`, `RATE_UPLOADS_PER_MIN=1`, `RATE_WRITES_PER_MIN=20`.
- Applied to `POST /uploads` after the replay check, and to `/urls` and `/complete`.
  429 `rate-limited` with `Retry-After`.
- **Tests:** fakeredis (allow, reject, `Retry-After`, fail open), `db`-marked test against
  Compose Redis.

### Task 9: `POST /uploads/{videoId}/urls`
- Unknown video 404, another owner 403, status not `PENDING_UPLOAD` 409, `partNumbers` on a
  PUT upload or beyond `part_count` 400. No quota. `Cache-Control: no-store`.

### Task 10: `POST /uploads/{videoId}/complete`
- Same owner and status checks. Not multipart: 409. Parts ascending and within
  `part_count`, else 400. S3 `InvalidPart`, `InvalidPartOrder`, `EntityTooSmall` map to 400;
  `NoSuchUpload` to 409. 204 on success.

### Task 11: Dependency failures, tracing, hardening
- Pool timeout and `OperationalError` give 503 `unavailable`; S3 errors after retries
  give 503.
- OpenTelemetry (FastAPI, botocore, psycopg) only when `OTEL_EXPORTER_OTLP_ENDPOINT` is set,
  like `worker/tracing.py`.
- Logs never contain tokens or URL signatures. ruff, black, mypy clean.

### Task 12: README, documentation sync, end-to-end check
- `services/upload/README.md`: setup, environment, tests, curl walkthrough.
- Update Architecture §4.1, the Data Design, and `c4-level3-upload.puml` (rate limiter,
  status reader); re-render the PNG if `plantuml` is available.
- Notes for `MyCilinder-Infra` (not done here): raw-bucket CORS must expose `ETag`; the task
  role needs `s3:PutObject` (which also covers creating, uploading parts of, and completing
  a multipart upload) and `s3:AbortMultipartUpload` on `raw/*`.
- **Demo:** register, log in, `POST /uploads`, PUT, transcoder, `READY` in `GET /me/videos`.

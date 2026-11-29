# Upload / Ingest API

Python (FastAPI) service that starts uploads (FR-UP). It validates the declared metadata
against BR-LIM, consumes the caller's daily quota, creates the video in `PENDING_UPLOAD`,
and returns presigned S3 URLs, so the file goes **directly from the client to S3**. The
API never handles video bytes. When the object lands at `raw/{videoId}/source`, S3
`ObjectCreated` queues the transcode job; Catalog owns every later status change.

Design: Architecture §2.2 and §4.2, Interface Design §1.2, Data Design §1.3,
`docs/diagrams/c4-level3-upload.puml`, the contract in `docs/openapi.yaml`, and
`UPLOAD_PLAN.md` in the repo root.

## Endpoints

Paths keep the `/api/v1` prefix. All require a Cognito **access token**
(`Authorization: Bearer …`). Errors are RFC 9457 Problem Details.

| Method and path | Success | What it does |
|-----------------|---------|--------------|
| `POST /uploads` | 201 | Requires `Idempotency-Key`. Creates the video and returns upload instructions. |
| `POST /uploads/{videoId}/urls` | 200 | Owner only. Fresh URLs for a video still in `PENDING_UPLOAD`; optional `partNumbers` for multipart. No quota. |
| `POST /uploads/{videoId}/complete` | 204 | Owner only, multipart only. Sends the part numbers and ETags; the service calls S3 `CompleteMultipartUpload`. |
| `GET /healthz` | 200 | Liveness. Never touches dependencies. |
| `GET /readyz` | 200 / 503 | Readiness: database ping. |

**Upload plan.** Up to 100 MiB: one presigned `PUT`. The client must send exactly the
returned `requiredHeaders` (`Content-Type`, `Content-Length`), because both are signed;
S3 answers 403 otherwise. Above 100 MiB: a multipart upload with 64 MiB parts (1 GB is 16
parts); part `n` covers bytes `[(n-1) * partSizeBytes, n * partSizeBytes)`. URLs expire
after 15 minutes.

| Status | When |
|--------|------|
| 400 `validation-error` | Malformed body or header, title or description length, bad part list (`rule: part-number`), S3 rejected the parts on complete (`invalid-part`, `part-order`, `part-too-small`) |
| 401 `unauthenticated` | Missing, expired or invalid token, an ID token, or a token for another app client |
| 403 `forbidden` | Not the owner, or a missing or wrong `X-Origin-Verify` header (when enabled) |
| 404 `not-found` | Unknown video |
| 409 `conflict` | `Idempotency-Key` reused with a different body; video not in `PENDING_UPLOAD`; `/complete` on a single-PUT upload; S3 no longer knows the multipart upload |
| 422 `limit-exceeded` | BR-LIM: `unsupported-format`, `max-file-size`, `max-duration`. Every violated rule is listed in `errors`. |
| 429 `quota-exceeded` | 5 uploads per UTC day; `Retry-After` is the time to the next UTC midnight |
| 429 `rate-limited` | Per-user rate limit; `Retry-After` is the time left in the window |
| 503 `unavailable` | Database unreachable or pool exhausted, S3 failure after retries, or Cognito keys unavailable; `Retry-After: 5` |

## Behavior notes (decisions where the docs were silent)

1. **One transaction per new upload.** The `upload_requests` row, the quota increment and
   the `videos` row commit together. For multipart, `CreateMultipartUpload` runs before
   the transaction (no database connection is held during the S3 call) and is aborted if
   the transaction does not commit, for example when the quota is full.
2. **Idempotency.** The key is scoped to the caller. The body is compared by the SHA-256
   of its canonical JSON, with defaults filled in, so an omitted `description` and
   `"description": ""` are the same request. A replay returns the original `videoId`
   with freshly signed URLs and uses no quota. Concurrent requests with one key create one
   video.
3. **No replay after the upload moved on.** If the video is no longer `PENDING_UPLOAD`,
   a repeated key returns 409 instead of fresh URLs, so a client cannot overwrite a file
   that is already in the pipeline (BR-05).
4. **Rate limits count only real work.** `POST /uploads` counts against 1/min only when it
   would create a video: replays and requests rejected with 400 or 422 do not. `/urls`
   and `/complete` share 20/min. Redis down means the limit is skipped (fail open); the
   daily quota in Postgres still applies.
5. **Upload never changes a video's status.** `/complete` leaves it `PENDING_UPLOAD`;
   Catalog moves it to `PROCESSING` on `video.processing` (`UPLOADED` is transient).
6. **Repeating `/complete`** with the same parts after it succeeded returns 204 again:
   S3 answers a repeated `CompleteMultipartUpload` for a completed upload successfully.
7. **Reads through a view.** Upload cannot read `catalog.videos` (its grant is
   `INSERT` only). It reads owner and status from `catalog.v_video_visibility`, granted by
   migration `catalog/000002`. The declared type, size and part count it needs later are
   stored in `upload.upload_requests` (migration `upload/000002`).
8. **Nothing secret in logs or traces.** One JSON line per request (method, path,
   status, duration, correlation id), never the query string, token or presigned URL.
   Trace spans record the path without its query string.

## Configuration

Copy `.env.example` to `.env`; every variable is documented there. Startup fails and
lists every missing or invalid variable at once.

| Variable | Default | Notes |
|----------|---------|-------|
| `DATABASE_URL` | required | `upload_svc` role. RDS Proxy read/write endpoint with `sslmode=require` in AWS, injected from Secrets Manager. |
| `DB_POOL_MAX`, `DB_POOL_TIMEOUT` | `5`, `5s` | Pool per task (Architecture §4.3); a request waiting longer gets 503. |
| `REDIS_ADDR`, `REDIS_PASSWORD`, `REDIS_TLS` | `127.0.0.1:6379`, empty, `false` | ElastiCache primary endpoint in AWS. |
| `RATE_UPLOADS_PER_MIN`, `RATE_WRITES_PER_MIN` | `1`, `20` | |
| `COGNITO_REGION`, `COGNITO_USER_POOL_ID`, `COGNITO_CLIENT_ID` | `us-east-1`, required, required | Same pool and app client as the auth facade. |
| `ORIGIN_VERIFY_ENABLED`, `ORIGIN_VERIFY_SECRET` | **`true`**, empty | Unlike the Go services, the check is **on** unless disabled, so a deployment that forgets the variable is not exposed. `.env.example` turns it off for local use. Only `/api/*` is checked. |
| `AWS_REGION`, `RAW_BUCKET` | `us-east-1`, required | Bucket name, not an ARN. |
| `RAW_KEY_PREFIX` | `raw` | Object key `{prefix}/{videoId}/source`. Only the `aws` tests change it. |
| `MAX_FILE_BYTES`, `MAX_DURATION_SECONDS`, `ALLOWED_CONTENT_TYPES`, `DAILY_UPLOAD_QUOTA` | 1 GiB, `600`, MP4/MOV/WebM, `5` | BR-LIM; the demo may set stricter values. |
| `SINGLE_PUT_MAX_BYTES`, `PART_SIZE_BYTES`, `UPLOAD_URL_TTL` | 100 MiB, 64 MiB, `15m` | `PART_SIZE_BYTES` must be at least 5 MiB and keep `MAX_FILE_BYTES` within 10,000 parts. |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | unset | Tracing (FastAPI, botocore, psycopg; X-Ray ids) is on only when set. |
| `PORT`, `LOG_LEVEL` | `8000`, `info` | |

Title (1–100) and description (0–5,000) lengths are part of the API contract and are
not configurable; the `catalog.videos` CHECK constraints enforce the same bounds.

## Run locally

The Compose stack (`deploy/local`) provides Postgres with the `upload_svc` role and every
migration, Redis, and the gateway on `:8000` that routes `/api/v1/uploads*` here. The
container mounts `~/.aws` read-only and uses `AWS_PROFILE` from `.env` to sign URLs for the
dev raw bucket.

```bash
cp services/upload/.env.example services/upload/.env   # fill in Cognito, AWS_PROFILE, RAW_BUCKET
docker compose -f deploy/local/docker-compose.yml up -d --build upload
curl -s localhost:8002/readyz          # {"status":"ok","checks":{"database":"ok"}}
```

Walkthrough with a real account (log in through the auth facade first):

```bash
TOKEN=$(curl -s localhost:8000/api/v1/auth/login -H 'Content-Type: application/json' \
  -d '{"email":"you@example.com","password":"…"}' | jq -r .accessToken)
services/transcoder/scripts/make-sample.sh /tmp/sample.mp4 20
SIZE=$(stat -c %s /tmp/sample.mp4)

curl -s localhost:8000/api/v1/uploads -H "Authorization: Bearer $TOKEN" \
  -H "Idempotency-Key: $(uuidgen)" -H 'Content-Type: application/json' \
  -d "{\"title\":\"Mi video\",\"fileName\":\"sample.mp4\",\"contentType\":\"video/mp4\",\"sizeBytes\":$SIZE}" \
  | tee /tmp/upload.json | jq '{videoId, method, expiresAt}'

# Single PUT: send exactly the signed headers.
curl -s -o /dev/null -w '%{http_code}\n' -X PUT -T /tmp/sample.mp4 \
  -H 'Content-Type: video/mp4' "$(jq -r .uploadUrl /tmp/upload.json)"     # 200

# With the transcoder running and Catalog consuming video-status-queue:
curl -s localhost:8000/api/v1/me/videos -H "Authorization: Bearer $TOKEN" | jq '.items[0].status'
```

Above 100 MiB the response has `method: "MULTIPART"`: `PUT` each byte range to its part
URL, keep each response's `ETag` header, then
`POST /api/v1/uploads/{videoId}/complete` with
`{"parts":[{"partNumber":1,"eTag":"\"…\""}, …]}`. Expired URLs:
`POST /api/v1/uploads/{videoId}/urls`, optionally with `{"partNumbers":[3,4]}`.

## Development and tests

```bash
cd services/upload
uv venv -p 3.12 .venv && uv pip install -p .venv -e ../../libs/python -e '.[dev]'
.venv/bin/ruff check . && .venv/bin/black --check . && .venv/bin/mypy app tests
.venv/bin/pytest -q                  # unit + db tests (aws tests deselected)
.venv/bin/pytest -q -m 'not db and not aws'   # offline only: no Compose stack needed
.venv/bin/pytest -m aws              # against the AWS dev stack (raw bucket)
```

| Marker | Needs | Covers |
|--------|-------|--------|
| (none) | nothing | Config, Problem Details, middleware, JWT validation (a local RSA issuer serves a JWKS), BR-LIM, planner, presigner (botocore `Stubber`), rate limiter (`fakeredis`), 503 mapping, log redaction, tracing |
| `db` | Compose Postgres and Redis | Repositories under the `upload_svc` grants, every endpoint end to end with a fake S3, idempotency and quota under concurrency. Skipped when Postgres is unreachable. |
| `aws` | `.env` with `AWS_PROFILE` and `RAW_BUCKET`, plus Compose Postgres for the HTTP test | Signed PUT rejects a wrong type or length; multipart round trip; the full HTTP flow with real S3. |

Database tests connect as `upload_svc` (`TEST_DATABASE_URL`) and clean up through the
superuser (`TEST_ADMIN_DATABASE_URL`); both default to the Compose values. Every test uses
random ids and leaves no rows behind.

The `aws` tests write under `upload-tests/` instead of `raw/`. The raw bucket's
`ObjectCreated` notification is filtered on `raw/` (Interface Design §2.1), so they never
put a job on the shared transcode queue, and they delete their objects afterwards.

## IAM and infrastructure (MyCilinder-Infra)

Task role (least privilege, SEC-06):

| Resource | Actions |
|----------|---------|
| `raw-videos` | `s3:PutObject` on `raw/*` (also authorizes `CreateMultipartUpload`, `UploadPart` through the presigned URLs, and `CompleteMultipartUpload`), `s3:AbortMultipartUpload` on `raw/*` |
| Secrets Manager | The service's database secret, read by the ECS agent to inject `DATABASE_URL` (execution role), and the Redis AUTH token if used |

Presigned URLs carry the task role's permissions, so the role must not have more than the
above. With temporary task-role credentials a presigned URL also stops working when the
credentials expire, which can be earlier than the 15-minute `expiresAt`; clients recover
with `/urls`.

The dev tools and `aws` tests additionally need `s3:PutObject`, `s3:GetObject` and
`s3:DeleteObject` on `upload-tests/*`. The current `local-dev` user cannot list multipart
uploads or read the bucket's notification or CORS settings; the tests do not need to.

Infra must also provide:
- **CORS on `raw-videos`** allowing `PUT` from the web origins, the `Content-Type` header,
  and **exposing `ETag`**, so browser clients can complete multipart uploads (Interface
  Design §1.2). Not verifiable with the `local-dev` user.
- The lifecycle rule that aborts incomplete multipart uploads after 1 day (FR-UP-08).
- The `ObjectCreated` notification on prefix `raw/` to `transcode-queue`.
- An ECS task with 0.5 vCPU / 1 GB, port 8000, ALB health check on `/healthz`,
  `readonlyRootFilesystem=true` with a writable `/tmp` volume, and these environment
  variables: `DATABASE_URL` (secret), `REDIS_ADDR`, `REDIS_TLS=true`, `REDIS_PASSWORD`
  (secret, if AUTH is on), `COGNITO_*`, `RAW_BUCKET`, `ORIGIN_VERIFY_SECRET` (secret), and
  `OTEL_EXPORTER_OTLP_ENDPOINT` for the collector sidecar.
- Migrations `upload/000002` and `catalog/000002` applied before the new image runs.
  `upload/000002` adds `NOT NULL` columns without defaults, which works because no earlier
  release wrote `upload.upload_requests`.

## Known gaps

- The full end-to-end loop (real Cognito login → upload → transcoder → `READY`) has not
  been run against the dev stack from this service yet; each part has been tested
  separately.
- No circuit breaker around S3 or the database: failures are bounded by botocore's 3
  attempts and the pool timeout, then 503.

# Interactions API

Go service for engagement and moderation: video counters, comments, likes, views, user
reports, the operator report queue, and comment hiding
([`docs/openapi.yaml`](../../docs/openapi.yaml)). Counters live in Redis and are flushed
to `interactions.video_stats` in batches; Catalog reads them through
`interactions.v_video_stats`.

Design references: Architecture §2–4, Data Design §2 and §3 (§3.2 for counters and the
Redis outage), FR-IN, FR-PB-04, FR-MOD-01..04, BR-04, BR-07, BR-VIEW, BR-LIM, SEC-09, and
the component diagram [`c4-level3-interactions`](../../docs/diagrams/c4-level3-interactions.puml).

## Endpoints

All under `/api/v1`.

| Route | Auth | Success | Notes |
|-------|------|---------|-------|
| `GET /videos/{videoId}/stats` | Optional | 200 | `likedByMe` only when a token is sent |
| `GET /videos/{videoId}/comments` | Public | 200 | Visible comments, newest first |
| `POST /videos/{videoId}/comments` | JWT | 201 | `body` 1–1,000 characters after trimming |
| `PUT /videos/{videoId}/like` | JWT | 200 | Idempotent, returns `{liked, likeCount}` |
| `DELETE /videos/{videoId}/like` | JWT | 200 | Idempotent, `liked:false` also when there was no like |
| `POST /videos/{videoId}/views` | Optional | 202 | Guests send `X-Session-Id` (UUID); no body |
| `POST /reports` | JWT | 201 | 409 for a second `OPEN` report on the same target |
| `GET /ops/reports?status=` | Operator | 200 | Default `OPEN`, oldest first |
| `PATCH /ops/reports/{reportId}` | Operator | 200 | `RESOLVED` or `DISMISSED`; 409 unless `OPEN`; audited |
| `POST /ops/comments/{commentId}/hide` | Operator | 204 | Also 204 when already hidden; audited once |
| `GET /healthz`, `GET /readyz` | none | 200 / 503 | `/readyz` checks the database only |

Lists take `cursor` (at most 512 characters) and `limit` (1–50, default 20) and return
`{items, nextCursor}` with `nextCursor: null` on the last page. Cursors are keyset
positions from [`libs/go/cursor`](../../libs/go/cursor), scoped to the video (comments)
or the status filter (reports); no query uses `OFFSET`.

### Behavior worth knowing

- **Only `READY` videos exist here.** Stats, comments, likes, views, and video reports
  check `catalog.v_video_visibility`; any other status, an unknown id, and a malformed id
  are 404. A comment report needs the comment visible (`hidden_at IS NULL`) on a `READY`
  video. Operator routes skip the check.
- **Counters are eventually consistent (BR-07).** A like, comment, or view updates
  `stats:{id}` (if cached), adds to `stats:delta:{id}`, and marks the video in
  `stats:dirty`, in one Lua script. Reads serve `stats:{id}` and rebuild it on a miss
  from `video_stats` plus the pending delta (1 h TTL, renewed on write).
- **Counters move only when a row changes.** Likes use `INSERT … ON CONFLICT DO NOTHING`
  and `DELETE`; the counter changes only when a row was inserted or deleted, so retries
  and concurrent duplicates count once (BR-04). Hiding a comment decrements once.
- **Views.** The viewer is the token's `sub`, otherwise the `X-Session-Id` UUID (ignored
  when a token is sent). `SET view:{videoId}:{viewerId} NX EX 1800` deduplicates repeats
  within 30 minutes (BR-VIEW). Every accepted call is 202.
- **Read your own writes.** Likes, `likedByMe`, and the duplicate-report check run on the
  writer. Lists and fallback reads use the reader and retry once on the writer when the
  reader cannot be reached.
- **Rate limits (SEC-09).** Per user, after authentication: reads 100/min (stats, the
  comment list when a valid token is sent, views, `GET /ops/reports`) and writes 20/min
  (comments, likes, reports, the operator `PATCH` and hide), in
  `rl:interactions:{read|write}:{sub}`. Guests are left to the WAF per-IP rule. Over the
  limit: 429 with `Retry-After`. The public comment list never answers 401: a valid token
  only identifies the caller for the limit; an invalid one is ignored.
- **Audit.** Resolving or dismissing a report and hiding a comment write an
  `audit.audit_log` row in the same transaction as the change (`report.resolved`,
  `report.dismissed`, `comment.hidden`). Details carry ids, the target type, and the
  reason, never the reporter's free text or a comment body.
- **No tokens or bodies in logs.** Request logs carry method, path, status, and timing;
  error logs carry the error only. A test enforces this.

### Background jobs

Every task runs them when `JOBS_ENABLED=true`. Each unit of work is a transaction that
holds `pg_try_advisory_xact_lock` (transaction-scoped, so it works through RDS Proxy); if
another task holds it, the work is skipped.

| Job | Interval | Lock | Work |
|-----|----------|------|------|
| flush | `FLUSH_INTERVAL` (5 s) | `0x1A7E_0001` | Drain this task's in-memory buffer into `video_stats`, then pop up to 500 dirty videos and their deltas (Lua, atomic) and apply them with one batched upsert clamped at 0. Up to 20 batches per run. On a DB error the deltas go back to Redis. |
| reconcile | `RECONCILE_INTERVAL` (1 h) | `0x1A7E_0002` | Walk `video_stats` in batches of 500 by `video_id`. Per batch: apply its pending deltas, recount likes and visible comments (`view_count` untouched), commit, then drop the batch's `stats:{id}` keys. |

A crash between the pop and the commit loses at most one flush batch, which Data Design
§3.2 accepts. A like that lands between a batch's flush and its recount can be counted
twice until the next reconcile (BR-07).

### Redis outage (Data Design §3.2)

- Stats are served from `video_stats` plus this task's buffered deltas.
- Increments go to a bounded in-memory buffer (10,000 videos). Updates for new videos
  beyond the cap are dropped and logged; reconcile restores likes and comments from
  their rows. The flush job drains the buffer straight into `video_stats`, also while
  Redis is down, and drops stale `stats:{id}` keys once Redis answers.
- Views are counted without deduplication.
- The per-user rate limit fails open.
- A circuit breaker on the Redis client (`internal/redisguard`) skips Redis for 5 s
  after a connection failure, so requests fall back in under a millisecond instead of
  waiting for a dial timeout on each Redis call.

Likes, comments, reports, and moderation keep working through Postgres.

## Layout

```
cmd/interactions/      service entry point (also `interactions healthcheck` for container probes)
internal/config/       environment configuration
internal/http/         router, handlers, request decoding, problem mapping, response bodies
internal/domain/       ids, errors, limits, shared types
internal/visibility/   video guard (catalog.v_video_visibility)
internal/stats/        GET /stats and likedByMe
internal/likes/        idempotent like and unlike
internal/comments/     comment list and post
internal/views/        view recording with BR-VIEW dedup
internal/reports/      reports, the operator queue, comment hiding
internal/counters/     Redis counters, dirty set, view dedup, in-memory outage buffer
internal/redisguard/   go-redis circuit breaker
internal/jobs/         flush and reconcile with advisory locks
internal/store/        pgx repositories and the audit writer
internal/testdb/       integration test fixtures
```

The shared pieces (config loading, Problem Details, middleware, JWT validation, rate
limiting, cursors, database and Redis clients, health handlers) are in
[`libs/go`](../../libs/go).

## Running locally

From the repository root. Copy `.env.example` to `.env` and fill in the Cognito values
first (the same pool and client as the auth facade).

```sh
# Everything in containers. Clients use the gateway on port 8000; interactions is also
# published directly on port 8003.
docker compose -f deploy/local/docker-compose.yml up -d --build

# or: only the dependencies, then run the service from source
docker compose -f deploy/local/docker-compose.yml up -d postgres redis seed
set -a; . services/interactions/.env; set +a
go run ./services/interactions/cmd/interactions
```

### Walkthrough with curl

The seed data has counters, likes, and comments for videos 01 and 02; video 15 is
`HIDDEN`. `TOKEN` is an access token from `POST /api/v1/auth/login`.

```sh
API=http://localhost:8000/api/v1
V=5eed1000-0000-4000-8000-000000000001

curl -s $API/videos/$V/stats                                  # views, likes, comments
curl -s "$API/videos/$V/comments?limit=1"                     # first page + nextCursor
curl -s -o /dev/null -w '%{http_code}\n' $API/videos/5eed1000-0000-4000-8000-000000000015/stats   # 404

# Views: the second call within 30 min is not counted
S=$(uuidgen)
curl -s -X POST -H "X-Session-Id: $S" -w '%{http_code}\n' $API/videos/$V/views

# With a token
curl -s -X PUT    -H "Authorization: Bearer $TOKEN" $API/videos/$V/like
curl -s           -H "Authorization: Bearer $TOKEN" $API/videos/$V/stats     # likedByMe:true
curl -s -X POST   -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
     -d '{"body":"¡Excelente video!"}' $API/videos/$V/comments
curl -s -X POST   -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
     -d '{"targetType":"VIDEO","targetId":"'$V'","reason":"SPAM"}' $API/reports  # again: 409

# Operator (token of a user in the operators group)
curl -s -H "Authorization: Bearer $OPS_TOKEN" "$API/ops/reports?status=OPEN"
curl -s -X PATCH -H "Authorization: Bearer $OPS_TOKEN" -H 'Content-Type: application/json' \
     -d '{"status":"RESOLVED"}' $API/ops/reports/$REPORT_ID
curl -s -X POST -H "Authorization: Bearer $OPS_TOKEN" -w '%{http_code}\n' \
     $API/ops/comments/$COMMENT_ID/hide                         # 204
```

Within 5 s the flush job writes the new counts to `video_stats`, and Catalog's
`GET /feed?sort=most_viewed` reflects them. To see reconcile, set `like_count` to 999 as
`postgres` and run with `RECONCILE_INTERVAL=10s`.

## Tests

```sh
# unit tests (no dependencies), including the openapi.yaml contract sweep
go test -race ./services/interactions/...

# integration tests: Postgres and Redis from Compose. Fixtures use random ids and are
# deleted afterwards; Redis tests use logical database 15, so dev data is not touched.
TEST_DATABASE_URL='postgres://interactions_svc:interactions_svc_local@127.0.0.1:5432/mycilinder?sslmode=disable' \
TEST_ADMIN_DATABASE_URL='postgres://postgres:postgres@127.0.0.1:5432/mycilinder?sslmode=disable' \
TEST_REDIS_ADDR=127.0.0.1:6379 \
  go test -race -p 1 -tags integration ./services/interactions/...

# grant checks for every service role
docker compose -f deploy/local/docker-compose.yml exec -T postgres \
  psql -v ON_ERROR_STOP=1 -U postgres -d mycilinder < deploy/local/checks/grants.sql
```

The integration tests connect as `interactions_svc`, so they also exercise its grants
(for example, the audit insert without `RETURNING`). `-p 1` keeps packages from flushing
each other's Redis dirty set.

The contract sweep (`internal/http/contract_test.go`) reads `docs/openapi.yaml` and
drives every operation through its documented statuses. Each status must be listed for
the operation, 429 must carry `Retry-After`, and response bodies must have every required
field and no field the schema does not define.

## Configuration

All settings are environment variables; see [`.env.example`](.env.example). Startup fails
and lists every missing or invalid variable at once.

| Variable | Default | Notes |
|----------|---------|-------|
| `PORT` | `8000` | `nginx.conf` routes to `interactions:8000` |
| `LOG_LEVEL` | `info` | `debug`, `info`, `warn`, `error` |
| `DATABASE_URL` | required | RDS Proxy read/write endpoint in AWS, `sslmode=require` |
| `DATABASE_READER_URL` | `DATABASE_URL` | RDS Proxy read-only endpoint |
| `REDIS_ADDR`, `REDIS_PASSWORD`, `REDIS_TLS` | `127.0.0.1:6379`, empty, `false` | |
| `COGNITO_REGION`, `COGNITO_USER_POOL_ID`, `COGNITO_CLIENT_ID` | `us-east-1`, required, required | No client secret |
| `OPERATORS_GROUP` | `operators` | `cognito:groups` value for `/ops` |
| `ORIGIN_VERIFY_ENABLED`, `ORIGIN_VERIFY_SECRET` | `false` | Secret required when enabled |
| `RATE_LIMIT_READ`, `RATE_LIMIT_WRITE`, `RATE_LIMIT_WINDOW` | `100`, `20`, `1m` | Per user |
| `JOBS_ENABLED` | `true` | Flush and reconcile |
| `FLUSH_INTERVAL`, `RECONCILE_INTERVAL` | `5s`, `1h` | At least `1s` |
| `SHUTDOWN_TIMEOUT` | `20s` | |

There is no `TRUSTED_PROXY_HOPS`: the service has no per-IP limit.

## Known differences from the frozen docs

- **Database credentials.** `c4-level3-interactions.puml` says the DB credentials come
  from Secrets Manager at startup. The service reads an injected `DATABASE_URL` (and
  `DATABASE_READER_URL`), like Catalog and Upload; on ECS the task definition can inject
  it from Secrets Manager. The service has no AWS SDK and needs no IAM permissions.
- **Redis circuit breaker.** Not in the design. It only changes how fast the documented
  fallbacks kick in during an outage.

## Known gaps

- **No tracing.** OpenTelemetry and X-Ray are not wired yet; logs carry the correlation
  id.
- **Reconcile walks `video_stats` only.** A video whose every counter update was lost
  before its first flush has no row and is not recounted until it gets a new update.
- **The in-memory buffer is per task.** Deltas buffered during an outage are lost if the
  task dies before draining them (at most `FLUSH_INTERVAL` of updates at a time, as the
  flush drains every run).
- **No ECS or Terraform wiring** (it belongs to `MyCilinder-Infra`).

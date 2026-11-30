# Implementation Plan: Interactions service

Branch: `feat/interactions`. Service: `services/interactions` (Go, chi, pgx, go-redis).

## Problem statement

`services/interactions` holds only a placeholder Dockerfile. The service has to be built as the
frozen design specifies:

- `docs/openapi.yaml`: `/videos/{id}/stats|comments|like|views`, `/reports`, `/ops/reports*`,
  `/ops/comments/{id}/hide`.
- Architecture §2–4, Data Design §2–3, and `c4-level3-interactions.puml`.
- FR-IN, FR-PB-04, FR-MOD-01..04, BR-04, BR-07, BR-VIEW and BR-LIM.

It must run through Compose locally and on ECS from the image that `publish-images.yml` already
builds.

## Requirements

- **Frozen documents.**
  - Nothing under `docs/` changes, and `openapi.yaml` least of all. Status codes, field names,
    required fields, `Retry-After`, `Cache-Control` and error types follow it exactly.
  - Existing migrations are not edited. The grants in `interactions/000001` already cover
    everything the service needs.
  - If the implementation diverges from a doc, the divergence is recorded in the service README
    and not "fixed" in the doc. One is already known: `c4-level3-interactions.puml` says DB
    credentials come from Secrets Manager at startup. The service reads an injected
    `DATABASE_URL`, like Catalog and Upload.
- **Endpoints, exactly as in `openapi.yaml`** (access follows the `security` entry on each
  operation):

| Route | Access | Success |
|---|---|---|
| `GET /videos/{videoId}/stats` | Optional | 200 |
| `GET /videos/{videoId}/comments` | Public | 200 |
| `POST /videos/{videoId}/comments` | JWT | 201 |
| `PUT /videos/{videoId}/like` | JWT | 200 |
| `DELETE /videos/{videoId}/like` | JWT | 200 |
| `POST /videos/{videoId}/views` | Optional | 202 |
| `POST /reports` | JWT | 201 |
| `GET /ops/reports?status=` | Operator | 200 |
| `PATCH /ops/reports/{reportId}` | Operator | 200 |
| `POST /ops/comments/{commentId}/hide` | Operator | 204 |

- **Redis outage.** Degradation follows Data Design §3.2 in full:
  - Stats are served from `video_stats`.
  - Deltas go to a bounded in-memory buffer that flushes straight to Aurora.
  - Views are counted without dedup.
  - The per-user rate limit fails open.
- **Rate limits (SEC-09).**
  - Authenticated users get 100 reads and 20 writes per minute.
  - Comments share the generic 20/min write limit.
  - Guests are covered only by the WAF per-IP rule.
- **Cursor promotion.** Catalog's `internal/cursor` moves to `libs/go/cursor`, with no behavior
  change and Catalog's tests staying green (decision 1).
- **Tests.**
  - Offline unit tests with fakes, like Catalog's `fakes_test.go`.
  - `integration`-tagged tests against the Compose Postgres and Redis (`TEST_DATABASE_URL`,
    `TEST_ADMIN_DATABASE_URL`).
  - A contract test per operation, asserting status, headers, and the required and unknown fields
    from `openapi.yaml`.
- **Existing wiring.** No new GitHub Actions workflow, because `interactions` is already in the
  publish matrix.

## Decisions

1. **Promote the cursor to `libs/go/cursor`.**
   - The package is self-contained (stdlib only) and already generic. `browse.DecodeCursor` and
     the `video.ValidationError` mapping stay in Catalog.
   - The move is a `git mv` of `cursor.go` and `cursor_test.go`. The package name stays
     `cursor`, and `libs/go/go.mod` needs no change.
   - Catalog changes by import path only, in four files: `browse/browse.go`,
     `browse/browse_test.go`, `store/videos.go` and `studio/studio.go`.
   - The existing tests move unchanged: `TestRoundTrip`, `TestFloatExact`, `TestTampered`,
     `TestWrongListRejected`.
   - Success criterion: before and after the move, the pass/fail results of `go test ./...` match
     in `libs/go`, `services/catalog` and `services/auth`. They also match with
     `-tags integration` when Compose is up, and `docker build -f services/catalog/Dockerfile .`
     still succeeds. The move is its own commit.
   - The new sort constants Interactions needs (`Comments`, `Reports`, both timestamp keys) are
     added later, in the tasks that use them, with their own tests.
2. **Per-user limiter in libs.** Add `ratelimit.PerUser(l, keyFn)` next to `PerIP` in
   `libs/go/middleware/ratelimit`. The change is additive. It is introduced in the task that
   wires it.
3. **Visibility.**
   - Stats, comments (list and post), likes, views and `POST /reports` on a video all require the
     video to be `READY`, checked through `catalog.v_video_visibility`.
   - Any other status, an unknown id, or a malformed id returns 404.
   - A report on a comment requires the comment to be visible (`hidden_at IS NULL` and its video
     `READY`).
   - Operator routes skip the guard.
4. **Views count as reads (100/min)**, because the client fires one per playback start. Likes,
   comments, reports and operator writes count as writes (20/min).
5. **No AWS SDK and no new IAM permissions.** Architecture §4.4 gives the Interactions task role
   only its secrets.
6. **No OpenTelemetry in this plan.** Catalog and Auth have none yet. Logs carry the correlation
   id through the shared middleware.
7. **Container port 8000.** `nginx.conf` already routes to `interactions:8000`. The host port is
   `${INTERACTIONS_PORT:-8003}`, next to Auth 8010, Catalog 8001 and Upload 8002.
8. **Ids** are validated and lower-cased like Catalog's `video.ValidID`, and malformed ids return
   404.

## Background

- **Grants for `interactions_svc`:**

| Object | Grants |
|---|---|
| `comments` | SELECT, INSERT, UPDATE |
| `likes` | SELECT, INSERT, DELETE |
| `video_stats` | SELECT, INSERT, UPDATE |
| `reports` | SELECT, INSERT, UPDATE |
| `catalog.v_video_visibility`, `auth.v_user_public` | SELECT |
| `audit.audit_log` | INSERT (no `RETURNING`) |

  It has no grant on `catalog.videos`.
- **RDS Proxy rules** (Architecture §3):
  - `db.NewPool` with `QueryExecModeExec`, at most 10 connections.
  - No session `SET`.
  - Job locks use `pg_try_advisory_xact_lock`, with their own constants (`0x1A7E_0001` for flush
    and `0x1A7E_0002` for reconcile).
  - The role's `statement_timeout` is 5 s, so every batch must be small.
- **Reads vs writes.**
  - `DATABASE_READER_URL` serves list and fallback reads, with a retry on the writer.
  - Likes, report duplicate checks and `likedByMe` read the writer, so they see the caller's own
    write.
- **Redis keys** (Data Design §3.2):

| Key | Content |
|---|---|
| `stats:{id}` | Hash of `views`, `likes`, `comments`. TTL 1 h, renewed on write. |
| `stats:delta:{id}` | Pending increments. No TTL. |
| `stats:dirty` | Set of video ids with pending deltas. |
| `view:{videoId}:{viewerId}` | `SET NX EX 1800`. |
| `rl:interactions:{read\|write}:{userId}` | Per-user rate-limit counters. |

- **Errors** use `libs/go/problem` (RFC 9457). `problem.NotImplemented` serves the stub handlers
  in the skeleton task.
- **Seed data** already has stats, likes and comments for videos 01, 02 and 15, so demos work
  with no new fixtures.

## Proposed solution

```mermaid
sequenceDiagram
  participant C as Client
  participant I as Interactions
  participant R as Redis
  participant DB as Postgres / RDS Proxy
  C->>I: PUT /videos/{id}/like (JWT)
  I->>I: origin check, JWT, per-user limit (fail open)
  I->>DB: SELECT status FROM catalog.v_video_visibility (404 unless READY)
  I->>DB: INSERT likes ON CONFLICT DO NOTHING
  alt row inserted
    I->>R: Lua: HINCRBY stats:{id}, HINCRBY delta, SADD dirty
  end
  I->>R: HGETALL stats:{id} (miss: video_stats + pending delta)
  I-->>C: 200 { liked: true, likeCount }
  Note over I,DB: every 5 s, under advisory lock: pop deltas, batched upsert into video_stats
  Note over I,DB: hourly: flush, recount likes and comments from rows, drop stats:{id}
```

Layout under `services/interactions/`:

| Path | Responsibility |
|---|---|
| `cmd/interactions/main.go` | Wiring, graceful shutdown, `interactions healthcheck` |
| `internal/config` | Env settings through `libs/go/config`, all errors reported at once |
| `internal/http` | chi router, handlers, `decode.go`, error mapping, response bodies |
| `internal/domain` | Id validation, error types, limits (comment 1–1000 characters, page size 20/50) |
| `internal/visibility` | Video guard (`v_video_visibility`) |
| `internal/stats`, `likes`, `comments`, `views`, `reports` | Use cases from the c4 diagram |
| `internal/counters` | Redis counters, dirty set, view dedup, in-memory fallback buffer |
| `internal/jobs` | Flush and reconcile runner with advisory locks |
| `internal/store` | pgx repositories (comments, likes, stats, reports, visibility, users) and the audit writer |
| `internal/testdb` | Integration fixtures |

The shared pieces come from `libs/go`: config, db, redisclient, health, problem, middleware,
jwtauth, ratelimit and the promoted cursor.

## Tasks

### Task 1: Branch and plan
- Create `feat/interactions` from an up-to-date `main` (stop if the tree is dirty). Commit this
  plan as `INTERACTIONS_PLAN.md` at the repo root.
- **Demo:** `git log` on `feat/interactions` shows the plan commit.

### Task 2: Promote the cursor to `libs/go/cursor` (refactor only)
- **First** record the baseline: `go test ./...` in `libs/go`, `services/catalog` and
  `services/auth`, plus `-tags integration` for Catalog if Compose is up. Note the failures, if
  any.
- `git mv services/catalog/internal/cursor/{cursor.go,cursor_test.go} libs/go/cursor/`. Update
  the four Catalog import paths. Make no other change.
- Re-run the same commands. The results must match the baseline, and `TestRoundTrip`,
  `TestFloatExact`, `TestTampered` and `TestWrongListRejected` must pass from their new location.
  Run `go vet` and `gofmt -l` clean, and run `docker build -f services/catalog/Dockerfile .` to
  confirm the image still builds.
- **Demo:** Catalog's `GET /feed?sort=most_viewed&limit=1` returns the same `nextCursor` format
  as before, and the second page works through the gateway.

### Task 3: Skeleton, container, Compose, readiness
- Add `services/interactions/go.mod` (same layout and `replace` as Catalog), and add
  `./services/interactions` to `go.work`.
- `internal/config` has the full variable set with fail-fast validation: `PORT=8000`, origin
  verify, DB URLs, Redis, Cognito, `OPERATORS_GROUP`, `TRUSTED_PROXY_HOPS`, the rate limits,
  `JOBS_ENABLED`, and the flush and reconcile intervals.
- `cmd/interactions/main.go` follows Catalog's `main.go`: pools, Redis (a failed ping is logged,
  not fatal), the Cognito verifier, the server timeouts, and `healthcheck`.
- The router registers all ten routes in their auth groups (`Optional`, `Require`, `Require` plus
  `RequireGroup`). Stub handlers return `problem.NotImplemented` (501). The public route
  (`GET /comments`) has no auth middleware. `/readyz` checks the database only.
- Replace the placeholder Dockerfile with Catalog's pattern (distroless, non-root, `HEALTHCHECK`,
  `EXPOSE 8000`), and add `.env.example`.
- Compose gets an `interactions` service with `env_file`, DB and Redis overrides, and
  `depends_on` on `migrate-interactions`, `migrate-catalog`, `migrate-auth`, `migrate-audit` and
  `redis`. The `gateway` service gets a `depends_on` entry for it.
- **Tests:** config (missing and invalid values reported together), router (origin check, 404 and
  405 as problem JSON, `/healthz`, `/readyz` with a failing check), and auth group behavior (401
  without a token, 401 for an invalid token on an Optional route, 403 for a non-operator on
  `/ops`).
- **Demo:** `docker compose up -d interactions`. Through the gateway on :8000,
  `POST /api/v1/reports` without a token returns 401. `POST /videos/{id}/views` returns a 501
  problem. `/readyz` is 200, and turns 503 when Postgres is stopped.

### Task 4: Video guard and `GET /videos/{videoId}/stats`
- `store/visibility.go` and `internal/visibility` implement the guard: not `READY` or unknown
  returns `ErrNotFound`.
- `internal/counters` gets `Get(videoID)`: read `stats:{id}`, and on a miss load the
  `video_stats` row (zero if absent) plus the pending delta, and populate the key with a 1 h TTL.
  When Redis errors, fall back to `video_stats`.
- `likedByMe` appears only when claims are present, read from `likes` on the writer.
- The response is `VideoStats` exactly (`videoId`, `viewCount`, `likeCount`, `commentCount`,
  optional `likedByMe`).
- **Tests:** guard cases (READY, HIDDEN, DELETED, unknown, malformed); counters (hit, miss
  rebuild, Redis down); handler contract (fields, `likedByMe` absent for guests, 401 for an
  invalid token, 404). Integration: Redis key and TTL behavior.
- **Demo:** the seeded video 01 returns 15230 / 3 / 2. With a token, `likedByMe` is present. A
  HIDDEN video returns 404.

### Task 5: Likes (`PUT` and `DELETE /videos/{videoId}/like`)
- `store/likes.go`: `INSERT … ON CONFLICT DO NOTHING` and `DELETE … RETURNING`, both reporting
  whether a row changed. The service calls `counters.Incr(likes, ±1)` only when a row changed. If
  Redis fails after the commit, log it and continue, because the hourly reconcile corrects the
  drift (BR-07).
- Counter increments are one Lua script: `HINCRBY stats:{id}` if it exists (renewing the TTL),
  `HINCRBY stats:delta:{id}`, and `SADD stats:dirty`.
- Both methods return `LikeState {liked, likeCount}`. `DELETE` of a missing like returns 200 with
  `liked:false`. Both return 404 for a video that is not `READY`.
- **Tests:** a repeated PUT leaves the count unchanged (BR-04, FR-IN-05), DELETE is idempotent,
  404 cases, 401, the exact response body. Integration: concurrent PUTs from one user insert one
  row and add one to the counter.
- **Demo:** PUT twice returns the same `likeCount`. `GET /stats` shows `likedByMe:true`. DELETE
  returns `liked:false`.

### Task 6: Comments (`GET` and `POST /videos/{videoId}/comments`)
- Add the `Comments` sort (timestamp key) to `libs/go/cursor`, with tests.
- `GET` is public: keyset on `(created_at, id)` descending, served from the partial index
  (`hidden_at IS NULL`). `limit` is 1–50 (default 20) and `cursor` is at most 512 characters. A
  bad cursor or limit returns 400. The cursor is scoped to the video id. Author names come from
  `auth.v_user_public`, with the placeholder `Usuario` when the profile is missing, as in
  Catalog.
- `POST` trims the body, counts characters (not bytes), and requires 1–1000. Unknown JSON fields
  return 400 and the body is capped at 64 KB. It returns `201 Comment`, then calls
  `counters.Incr(comments, +1)`.
- **Tests:** length boundaries (0, 1, 1000, 1001, whitespace only, multibyte text), unknown
  fields, pagination (no repeated or skipped rows across pages), hidden comments excluded, 404
  for a non-READY video, the contract body. The cursor tests in `libs/go/cursor` cover the new
  sort.
- **Demo:** POST a comment, then `GET` shows it first. `GET /stats` shows `commentCount` rising
  once the counter is read from Redis.

### Task 7: Views (`POST /videos/{videoId}/views`)
- The viewer is the token's `sub`, otherwise the `X-Session-Id` UUID. A guest without a valid
  `X-Session-Id` returns 400, and the header is ignored when a token is sent.
- Dedup is `SET view:{videoId}:{viewerId} NX EX 1800` (BR-VIEW). The first call increments
  `views`, and repeats within 30 minutes are ignored. Both return 202. A non-READY video returns
  404.
- **Tests:** guest without a session returns 400, a bad UUID returns 400, a token plus a session
  header ignores the header, dedup (second call changes nothing), 202 with an empty body.
  Integration: the real `SET NX` with the TTL near 1800 s.
- **Demo:** two POSTs 1 s apart raise `viewCount` by exactly 1. A different session id raises it
  again.

### Task 8: Counter flush job
- `internal/jobs` follows Catalog's `Runner` and `RunOnce`: a loop with jitter, an advisory-lock
  transaction, and logging.
- The flush job runs every `FLUSH_INTERVAL` (5 s default). Under
  `pg_try_advisory_xact_lock(0x1A7E_0001)`, one Lua script pops up to 500 ids from `stats:dirty`
  and atomically reads and deletes their deltas. A single batched
  `INSERT … ON CONFLICT (video_id) DO UPDATE` adds the deltas, clamped at 0 to respect the
  `CHECK (>= 0)`.
- On a DB error, the deltas are added back to Redis. A crash between the pop and the commit loses
  at most one batch, which is the loss Data Design §3.2 accepts.
- Wired in `main.go` behind `JOBS_ENABLED`, and stopped on SIGTERM before the pools close.
- **Tests:** lock skipped when held, a batch applies the right deltas, negative deltas clamp at
  0, errors restore the deltas, batch size is bounded. Integration: two runners start in
  parallel and only one does the work.
- **Demo:** like and comment, wait 5 s, and `video_stats` in Postgres shows the new counts.
  Catalog's `GET /feed?sort=most_viewed` reflects a view bump (it reads `v_video_stats`).

### Task 9: Reconcile job
- Runs every `RECONCILE_INTERVAL` (1 h default, short values for demos), in batches of 500 videos
  by keyset on `video_id`. Each batch is its own short transaction under
  `pg_try_advisory_xact_lock(0x1A7E_0002)`. The batch first flushes pending deltas for those ids.
  It then recounts `likes` and visible `comments` and updates `video_stats`, leaving `view_count`
  alone. Finally it deletes the matching `stats:{id}` keys so they rebuild.
- A like that lands between the flush and the recount can be double counted until the next run.
  This is accepted, since BR-07 allows drift that the next pass corrects.
- **Tests:** a drifted `like_count` and `comment_count` are corrected, views are untouched,
  hidden comments are excluded, the batching boundary works. Integration: the run is idempotent.
- **Demo:** set `like_count` to 999 as admin, and with `RECONCILE_INTERVAL=10s` the value returns
  to the real count.

### Task 10: `POST /reports`
- Body: `targetType` (`VIDEO` or `COMMENT`), `targetId`, `reason` (enum), and `details` (0–1000
  characters). Unknown fields return 400. For a `VIDEO` target the video must be `READY`, and for
  a `COMMENT` target the comment must be visible, otherwise 404.
- A duplicate open report maps the unique-index violation (`23505` on
  `reports_open_unique_idx`) to 409. It returns `201 Report`, with `details`, `resolvedAt` and
  `resolvedBy` as `null` where unset.
- **Tests:** each reason, details length boundaries, a bad enum returns 400, the second report
  returns 409, a report on a HIDDEN video or a hidden comment returns 404, 401. Integration: the
  same user and target can report again after the first report is resolved.
- **Demo:** POST a report, and POST it again to get 409.

### Task 11: Operator report queue (`GET /ops/reports`, `PATCH /ops/reports/{reportId}`)
- Add the `Reports` sort to `libs/go/cursor` (timestamp key, scope = status), with tests.
- `GET` takes `status` (default `OPEN`; a bad value returns 400), lists oldest first by
  `(created_at, id)` using `reports_queue_idx`, and paginates with the shared cursor.
- `PATCH` accepts `RESOLVED` or `DISMISSED` only (another status returns 400). Only an `OPEN`
  report can be updated, otherwise 409, and an unknown id returns 404. In one transaction it sets
  `status`, `resolved_at`, `resolved_by` and writes an `audit_log` row (`report.resolved` or
  `report.dismissed`, `details` with no personal data).
- **Tests:** non-operators get 403, 401 without a token, pagination, 409 on a repeat PATCH, and
  the audit row is written in the same transaction (a forced failure rolls both back).
  Integration: the `interactions_svc` role can insert audit rows without `RETURNING`.
- **Demo:** with an operator token, list the `OPEN` queue, resolve a report, and see it under
  `RESOLVED` with `resolvedBy`.

### Task 12: `POST /ops/comments/{commentId}/hide`
- Sets `hidden_at = now()` only where it is null. When a row was actually changed it also calls
  `counters.Incr(comments, -1)` and writes an `audit_log` row (`comment.hidden`) in the same
  transaction. A repeat returns 204 and changes nothing. An unknown id returns 404.
- **Tests:** a repeat call does not decrement twice, the comment disappears from
  `GET /comments`, the audit row appears once, 403 for a non-operator.
- **Demo:** hide a comment. `GET /comments` no longer shows it, and `commentCount` drops by one.

### Task 13: Per-user rate limiting
- Add `ratelimit.PerUser` to `libs/go/middleware/ratelimit`, with unit tests (allow, reject,
  `Retry-After`, fail open when Redis errors) and an integration test next to the existing ones.
- Wire it in Interactions after authentication. Reads use class `read` (100/min: stats, comments
  list when a token is present, views, `GET /ops/reports`). Writes use class `write` (20/min:
  comments, likes, reports, the operator PATCH and hide). Guests are skipped. Excess requests
  return 429 with `Retry-After` (`problem.RateLimited`).
- **Tests:** the 21st write returns 429, reads stay allowed, a Redis error fails open, and a
  token is required for the limit to apply.
- **Demo:** 21 quick PUT/DELETE likes return 429 with `Retry-After`. Stopping Redis lets requests
  through again.

### Task 14: Redis-outage degradation (Data Design §3.2)
- `counters.Store` detects Redis errors and switches to a bounded in-memory buffer (for example,
  10k distinct videos). Updates beyond the cap are dropped and logged. A flusher drains the
  buffer straight into `video_stats` with the same upsert. When Redis returns, the buffer drains
  first.
- Stats come from `video_stats` while Redis is down. Views are counted without dedup, which Data
  Design §3.2 accepts. Likes and comments keep working through Aurora.
- **Tests:** Redis down (a fake store that errors) for each operation, buffer cap, drain order
  after recovery, and no panics or data races (`go test -race`). Integration: stop and start the
  Compose Redis.
- **Demo:** `docker compose stop redis`, then like, comment and view all succeed, and
  `GET /stats` serves from Postgres. After `start redis`, counts converge.

### Task 15: Contract sweep and hardening
- A single table-driven test walks every operation in `openapi.yaml` (read-only) and asserts the
  status codes the spec lists, `Retry-After` on 429, and that no response contains fields the
  schema does not define. If a handler and the spec disagree, the handler is wrong.
- Check that logs never include tokens or comment bodies. Check body-size and header limits, and
  `gofmt`, `go vet`, `go test -race ./...`.
- **Demo:** `go test ./...` in `libs/go`, `services/catalog` and `services/interactions` is
  green. The `integration` set is green on Compose.

### Task 16: README, grants check, end-to-end
- `services/interactions/README.md` in Catalog's format: endpoints, behavior worth knowing,
  layout, configuration, tests, and a "Known differences from the frozen docs" section for the
  Secrets Manager note.
- Extend `deploy/local/checks/grants.sql` (additive): `comments` UPDATE allowed and DELETE
  denied, `likes` INSERT allowed and UPDATE denied, `video_stats` DELETE denied, `reports` UPDATE
  allowed and DELETE denied, and `interactions_svc` USAGE on `auth` allowed. Run it.
- **Demo (end to end, real Cognito token):** log in through Auth, then like, comment, view and
  report a video. Resolve the report as an operator and hide the comment. Check Catalog's
  `most_viewed` feed after the 5 s flush.

## Not in this plan

Edits to `docs/` or `openapi.yaml`, new migrations, Terraform and IAM (they belong to
`MyCilinder-Infra`), tracing, and a refactor of any other Catalog code.

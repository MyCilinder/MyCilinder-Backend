# Transcoder worker

Python + ffmpeg worker that turns uploaded videos into HLS (FR-TR, FR-UP-07, SEC-08). It
long-polls SQS `transcode-queue`, validates the real file against BR-LIM, encodes 360p
and 720p HLS plus a thumbnail into `hls-output`, and publishes `video.processing`,
`video.ready` or `video.failed` to SNS `video-events`. Catalog consumes those events and
moves the video's status. The worker has **no database access** and **no HTTP API**.

Design: Architecture §4.2, Interface Design §2.1, `docs/diagrams/c4-level3-transcoder.puml`,
and `TRANSCODER_SERVICE_PLAN.md` in the repo root.

## How a job runs

```
S3 raw/{videoId}/source ──ObjectCreated──▶ transcode-queue ──▶ worker
  1. videos/{id}/master.m3u8 exists?  → re-publish video.ready, delete message (idempotent)
  2. publish video.processing
  3. HeadObject source; > MAX_FILE_BYTES → video.failed
  4. download to /scratch, sniff bytes, ffprobe (demuxer forced, file protocol only)
  5. plan renditions (no upscaling), ffmpeg per rendition + thumbnail
  6. upload: thumbnail, segments + playlist per rendition, master.m3u8 LAST
  7. publish video.ready {durationSeconds, renditions}, delete message
```

| Outcome | Event | Message |
|---------|-------|---------|
| Success, or outputs already committed | `video.ready` | deleted |
| Permanent error (BR-LIM, format, damaged file) | `video.failed` with a reason | deleted |
| Transient error, receive count below `MAX_RECEIVES` | none | visibility set to the backoff (30 s, 60 s, …) |
| Transient error on the last receive | `video.failed` (generic reason) | left, so it moves to the DLQ |
| SIGTERM or lost receipt handle | none | left; reappears after the visibility timeout |
| `s3:TestEvent`, a foreign bucket, or a key not matching `raw/{uuid}/source` | none | deleted |

While a job runs, a heartbeat extends visibility to `VISIBILITY_TIMEOUT` every
`HEARTBEAT_INTERVAL` seconds. On SIGTERM (a Spot interruption) ffmpeg is terminated
within about 5 s, well inside the 120 s `stopTimeout`.

## Behavior notes (decisions where the docs were silent)

1. Permanent errors fail at once instead of retrying 3 times, because each retry would
   download up to 1 GB again for nothing.
2. A source below 360p gets one rendition named `360p` at its native size, because
   Catalog requires at least one rendition. Nothing is ever upscaled.
3. Sizes are based on the short side after rotation, so portrait video works. "1080p" means
   a short side of at most 1080 and a long side of at most 1920.
4. On a duplicate job, `renditions` come from the master playlist and the duration is the
   sum of `#EXTINF` in the first variant.
5. Encoding mirrors `services/catalog/scripts/seed-media.sh`: H.264 main, `veryfast`,
   800k/2500k, AAC 96k stereo, 4 s segments, and the same master format. On top of that:
   - keyframes are forced every 4 s of media time;
   - the frame rate is capped at 30;
   - `-maxrate` and `-bufsize` are set;
   - the H.264 level matches the CODECS string;
   - metadata (GPS tags, for example) is stripped.
6. Failure reasons are short user-facing text. ffmpeg output goes to the logs only.
7. File type comes from content. MP4/MOV (ISO atoms) and WebM (EBML DocType `webm`) are
   accepted. Matroska `.mkv`, AVI, playlists and concat files are rejected before ffprobe
   runs.

## Configuration

Copy `.env.example` to `.env`. Every variable is documented there. The required ones are
`TRANSCODE_QUEUE_URL`, `RAW_BUCKET`, `HLS_OUTPUT_BUCKET` and `VIDEO_EVENTS_TOPIC_ARN`.
`MAX_RECEIVES` must equal the queue's `maxReceiveCount`.

## IAM (task role, least privilege, SEC-06)

| Resource | Actions |
|----------|---------|
| `transcode-queue` | `sqs:ReceiveMessage`, `sqs:DeleteMessage`, `sqs:ChangeMessageVisibility`, `sqs:GetQueueAttributes` (preflight) |
| `raw-videos` | `s3:GetObject` on `raw/*`, `s3:ListBucket` (so a missing key is a 404, not a 403) |
| `hls-output` | `s3:PutObject` and `s3:GetObject` on `videos/*` and `thumbnails/*`, `s3:ListBucket` |
| `video-events` | `sns:Publish` (`sns:GetTopicAttributes` is optional, for preflight) |

The dev tools also need `sqs:SendMessage` (`enqueue-job.py`), `s3:PutObject` on raw
(uploading a sample), and `s3:DeleteObject` on hls-output (test cleanup).

Infra (MyCilinder-Infra) must provide:
- an S3 notification `s3:ObjectCreated:*` with prefix `raw/` on the raw bucket, delivered to `transcode-queue`;
- a 300 s visibility timeout on the queue;
- a redrive policy with `maxReceiveCount=3` and an alarm on DLQ depth;
- an ECS task with 2 vCPU / 4 GB, 30 GB ephemeral storage mounted at `/scratch`, `readonlyRootFilesystem=true` and `stopTimeout=120`, on Fargate Spot.

## Development

```bash
cd services/transcoder
uv venv -p 3.12 .venv && uv pip install -p .venv -e ../../libs/python -e '.[dev]'
.venv/bin/pytest -q                  # unit + ffmpeg tests (aws tests deselected)
.venv/bin/ruff check . && .venv/bin/black --check . && .venv/bin/mypy worker tests

# Local media, no AWS:
scripts/make-sample.sh /tmp/sample.mp4 20 1920x1080
SCRATCH_DIR=/tmp/tc .venv/bin/python -m worker probe /tmp/sample.mp4
SCRATCH_DIR=/tmp/tc .venv/bin/python -m worker encode /tmp/sample.mp4 /tmp/tc/out
```

### Against the AWS dev stack

```bash
# Check access to the queue, both buckets and the topic:
docker compose -f deploy/local/docker-compose.yml --profile transcoder run --rm transcoder preflight
# Integration tests (random video ids, outputs cleaned up):
.venv/bin/pytest -m aws
# Run the worker (it consumes the SHARED dev queue):
docker compose -f deploy/local/docker-compose.yml --profile transcoder up transcoder
```

End-to-end walkthrough, with Catalog running and `CONSUMER_ENABLED=true`:

```bash
ID=<a PENDING_UPLOAD video id, e.g. from deploy/local/seed>
scripts/make-sample.sh /tmp/sample.mp4 20
aws s3 cp /tmp/sample.mp4 "s3://$RAW_BUCKET/raw/$ID/source"   # S3 event → queue → worker
# Worker logs: job started → probed source → encoded → uploaded outputs → video ready
curl -s localhost:8001/api/v1/videos/$ID | jq .status           # "READY"
curl -si localhost:8001/api/v1/videos/$ID/playback               # signed cookies, master URL
# Re-queue the same video: the job is a duplicate and only re-publishes video.ready.
python scripts/enqueue-job.py --video $ID
# Ignore paths:
python scripts/enqueue-job.py --test-event
python scripts/enqueue-job.py --bad-key
```

## Observability

- **Logs:** structlog JSON on stdout. Lines carry `videoId`, `messageId`, `receiveCount` and `step`.
- **Metrics:** CloudWatch Embedded Metric Format lines, in namespace `MyCilinder/Transcoder` with dimension `Service`. The metrics are `JobSucceeded`, `JobFailed`, `JobRetried`, `JobCancelled`, `DuplicateJob`, `JobDurationSeconds`, `SourceDurationSeconds` and `QueueAgeSeconds`.
- **Tracing:** OpenTelemetry botocore spans plus per-step spans, exported over OTLP. It is enabled only when `OTEL_EXPORTER_OTLP_ENDPOINT` is set, and uses X-Ray trace ids.

## Known gaps

- FR-TR-08 (owner notification) is not implemented. It is a "Could" requirement.
- The image is about 900 MB because of Debian's ffmpeg dependencies. A static ffmpeg build would shrink it, at the cost of Debian's security updates.
- Network isolation of ffmpeg (SEC-08) is enforced only in code: forced demuxer, the `file` protocol, and sniffing. Egress limits belong in the infra repo (security groups and VPC endpoints).

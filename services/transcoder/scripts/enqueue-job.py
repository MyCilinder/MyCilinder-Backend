#!/usr/bin/env python3
"""Sends a synthetic S3 ObjectCreated event to transcode-queue, for local development only.
It stands in for the S3 notification, like Catalog's ``cmd/send-event`` stands in for the
Transcoder (Interface Design §2.1).

    python services/transcoder/scripts/enqueue-job.py --video <videoId>
    python services/transcoder/scripts/enqueue-job.py --test-event
    python services/transcoder/scripts/enqueue-job.py --bad-key

Reads TRANSCODE_QUEUE_URL and RAW_BUCKET from the environment (or --queue / --bucket).
Credentials come from the default AWS chain (AWS_PROFILE locally); it needs
sqs:SendMessage on the queue. Uploading the file itself to raw/{videoId}/source normally
triggers the real event; use this to re-queue a video or to try the ignore paths.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys

import boto3

UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--video", help="video id (lower-case UUID)")
    parser.add_argument("--queue", default=os.environ.get("TRANSCODE_QUEUE_URL", ""))
    parser.add_argument("--bucket", default=os.environ.get("RAW_BUCKET", ""))
    parser.add_argument("--test-event", action="store_true", help="send an s3:TestEvent")
    parser.add_argument("--bad-key", action="store_true", help="send a key the worker ignores")
    args = parser.parse_args()

    if not args.queue:
        parser.error("set TRANSCODE_QUEUE_URL or --queue")
    if args.test_event:
        body = json.dumps(
            {"Service": "Amazon S3", "Event": "s3:TestEvent", "Bucket": args.bucket or "x"}
        )
    else:
        if not args.bucket:
            parser.error("set RAW_BUCKET or --bucket")
        if args.bad_key:
            key = "raw/not-a-uuid/source"
        else:
            if not args.video or not UUID.match(args.video):
                parser.error("--video must be a lower-case UUID")
            key = f"raw/{args.video}/source"
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
        from worker.messages import s3_event_body

        body = s3_event_body(args.bucket, key)

    out = boto3.client("sqs").send_message(QueueUrl=args.queue, MessageBody=body)
    print(f"sent message {out['MessageId']}\n{body}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

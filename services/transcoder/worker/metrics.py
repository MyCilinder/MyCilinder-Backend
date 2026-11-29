"""Business metrics as CloudWatch Embedded Metric Format (EMF) lines on stdout (NFR7).

Each call writes one JSON object with an ``_aws`` block. CloudWatch extracts the metrics
from the log stream, so the worker needs no ``cloudwatch:PutMetricData`` permission
(plan decision 9). Locally the lines are ordinary JSON logs.
"""

from __future__ import annotations

import json
import sys
import threading
import time
from typing import TextIO

UNITS = {
    "JobSucceeded": "Count",
    "JobFailed": "Count",
    "JobRetried": "Count",
    "JobCancelled": "Count",
    "JobDurationSeconds": "Seconds",
    "SourceDurationSeconds": "Seconds",
    "QueueAgeSeconds": "Seconds",
    "DuplicateJob": "Count",
}


class Metrics:
    def __init__(
        self,
        namespace: str = "MyCilinder/Transcoder",
        service: str = "transcoder",
        enabled: bool = True,
        stream: TextIO | None = None,
    ) -> None:
        self.namespace = namespace
        self.service = service
        self.enabled = enabled
        self._stream = stream
        self._lock = threading.Lock()

    def emit(self, values: dict[str, float], **properties: str) -> None:
        """Writes the metrics in ``values`` with the ``Service`` dimension. Extra
        ``properties`` (for example ``videoId``) are searchable fields, not dimensions."""
        if not self.enabled or not values:
            return
        line = {
            "_aws": {
                "Timestamp": int(time.time() * 1000),
                "CloudWatchMetrics": [
                    {
                        "Namespace": self.namespace,
                        "Dimensions": [["Service"]],
                        "Metrics": [
                            {"Name": name, "Unit": UNITS.get(name, "None")} for name in values
                        ],
                    }
                ],
            },
            "Service": self.service,
            "msg": "metrics",
            **properties,
            **values,
        }
        stream = self._stream or sys.stdout
        with self._lock:
            stream.write(json.dumps(line, separators=(",", ":")) + "\n")
            stream.flush()

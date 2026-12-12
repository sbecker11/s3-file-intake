"""CloudWatch custom metrics in embedded metric format (EMF).

Each call prints one JSON line to the function's log; CloudWatch Logs turns it into a metric in the
``S3FileIntake`` namespace with dimensions Stage plus whatever is passed. No API calls or IAM needed.
"""

from __future__ import annotations

import json
import os
import sys
import time

NAMESPACE = "S3FileIntake"


def emit(name: str, value: float, unit: str = "Count", **dimensions: str) -> dict:
    dims = {"Stage": os.environ.get("STAGE", "dev"), **{k: str(v) for k, v in dimensions.items()}}
    doc = {
        "_aws": {
            "Timestamp": int(time.time() * 1000),
            "CloudWatchMetrics": [
                {"Namespace": NAMESPACE, "Dimensions": [list(dims)], "Metrics": [{"Name": name, "Unit": unit}]}
            ],
        },
        name: value,
        **dims,
    }
    print(json.dumps(doc), file=sys.stdout, flush=True)
    return doc

"""Check a run's manifest against the pipeline: every uploaded piece must reach its expected status.

    python -m generator.verify --manifest generator/runs/<run_id>/manifest.json --api-url <ApiUrl> [--timeout 600]

The API key comes from INTAKE_API_KEY. Polls ``GET /files/{file_id}`` until each uploaded piece is
terminal (PROCESSED, QUARANTINED or FAILED), then compares status and quarantine reason with the
manifest's ``expected`` (``PROCESSED`` or ``QUARANTINED:<reason>``). Exits 1 on any mismatch.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

import requests

TERMINAL = {"PROCESSED", "QUARANTINED", "FAILED"}
FATAL_STATUSES = {401, 403}  # bad or missing API key: polling on would only hide the cause
THROTTLED = 429  # API Gateway rate limit (10/s, burst 20) or monthly quota
PACE = 0.15  # seconds between requests: stays under the 10 requests/second rate limit
MAX_THROTTLED_RETRIES = 6  # consecutive 429s, with backoff 2, 4, ... 64 s, before treating it as the quota


def actual(record: dict) -> str:
    status = record.get("status", "UNKNOWN")
    return f"QUARANTINED:{record.get('reason')}" if status == "QUARANTINED" else status


def verify(
    manifest: dict,
    api_url: str,
    api_key: str,
    session: requests.Session | None = None,
    timeout: float = 600,
    interval: float = 10,
    clock=time.monotonic,
    sleep=time.sleep,
    pace: float = PACE,
) -> dict:
    session = session or requests.Session()
    base = api_url.rstrip("/")
    pending = {f["file_id"]: f for f in manifest["files"] if f["outcome"] == "uploaded" and f["file_id"]}
    seen: dict[str, str] = {}
    http_errors: dict[str, int] = {}
    fatal: str | None = None
    deadline = clock() + timeout
    throttled_in_a_row = 0
    while fatal is None:
        for fid in list(pending):
            sleep(pace)
            resp = session.get(f"{base}/files/{fid}", headers={"x-api-key": api_key}, timeout=30)
            if resp.status_code == 200:
                throttled_in_a_row = 0
                rec = resp.json()
                if rec.get("status") in TERMINAL:
                    seen[fid] = actual(rec)
                    del pending[fid]
                continue
            code = str(resp.status_code)
            http_errors[code] = http_errors.get(code, 0) + 1
            if resp.status_code in FATAL_STATUSES:
                fatal = f"HTTP {code}"
                break
            if resp.status_code == THROTTLED:
                throttled_in_a_row += 1
                if throttled_in_a_row > MAX_THROTTLED_RETRIES:  # still refused after ~2 minutes: quota, not rate
                    fatal = "HTTP 429 (quota?)"
                    break
                sleep(2**throttled_in_a_row)  # back off; this file is retried on the next pass
        if fatal or not pending or clock() >= deadline:
            break
        sleep(interval)

    files = {f["file_id"]: f for f in manifest["files"] if f["file_id"]}
    mismatches = [
        {"name": files[fid]["name"], "file_id": fid, "expected": files[fid]["expected"], "actual": got}
        for fid, got in seen.items()
        if got != files[fid]["expected"]
    ]
    mismatches += [
        {"name": f["name"], "file_id": fid, "expected": f["expected"], "actual": fatal or "TIMEOUT"}
        for fid, f in pending.items()
    ]
    counts: dict[str, int] = {}
    for got in seen.values():
        counts[got] = counts.get(got, 0) + 1
    return {
        "run_id": manifest.get("run_id"),
        "checked": len(seen) + len(pending),
        "counts": counts,
        "http_errors": http_errors,
        "mismatches": mismatches,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--manifest", type=Path, required=True)
    ap.add_argument("--api-url", required=True)
    ap.add_argument("--timeout", type=float, default=600)
    ap.add_argument("--interval", type=float, default=10)
    args = ap.parse_args(argv)
    api_key = os.environ.get("INTAKE_API_KEY")
    if not api_key:
        print("INTAKE_API_KEY is not set", file=sys.stderr)
        return 2
    result = verify(
        json.loads(args.manifest.read_text()), args.api_url, api_key, timeout=args.timeout, interval=args.interval
    )
    print(json.dumps(result, indent=2))
    return 1 if result["mismatches"] else 0


if __name__ == "__main__":
    sys.exit(main())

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
FATAL_STATUSES = {401, 403, 429}  # bad key, quota or throttling: polling on would only hide the cause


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
) -> dict:
    session = session or requests.Session()
    base = api_url.rstrip("/")
    pending = {f["file_id"]: f for f in manifest["files"] if f["outcome"] == "uploaded" and f["file_id"]}
    seen: dict[str, str] = {}
    http_errors: dict[str, int] = {}
    fatal: str | None = None
    deadline = clock() + timeout
    while fatal is None:
        for fid in list(pending):
            resp = session.get(f"{base}/files/{fid}", headers={"x-api-key": api_key}, timeout=30)
            if resp.status_code == 200:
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

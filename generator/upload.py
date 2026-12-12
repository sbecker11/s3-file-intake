"""Upload a Synthea output directory through the intake API, with fault injection.

    python -m generator.upload --out-dir <synthea-out> --api-url <ApiUrl> --run-id <id> \
        [--fault-rate 0.1] [--seed 42] [--max-bytes 10485760] [--manifest manifest.json]

The API key comes from INTAKE_API_KEY. Each piece goes through ``POST /uploads`` (with ``size``)
and a PUT to the presigned URL. A JSON manifest records every piece with its file_id, fault and
expected outcome, so a run can be verified later.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path

import requests

from generator import chunking, faults

logger = logging.getLogger("generator.upload")
RETRY_STATUSES = {429, 500, 502, 503, 504}


@dataclass
class Result:
    name: str
    table: str
    source: str
    size: int
    fault: str | None
    expected: str
    file_id: str | None = None
    outcome: str = "pending"  # uploaded | rejected:<error> | error:<detail>


class IntakeClient:
    def __init__(
        self,
        api_url: str,
        api_key: str,
        session: requests.Session | None = None,
        retries: int = 3,
        backoff: float = 1.0,
        timeout: float = 60.0,
    ) -> None:
        self.api_url = api_url.rstrip("/")
        self.api_key = api_key
        self.session = session or requests.Session()
        self.retries, self.backoff, self.timeout = retries, backoff, timeout

    def _send(self, method: str, url: str, **kwargs) -> requests.Response:
        for attempt in range(self.retries + 1):
            try:
                resp = self.session.request(method, url, timeout=self.timeout, **kwargs)
            except requests.ConnectionError:
                if attempt == self.retries:
                    raise
            else:
                if resp.status_code not in RETRY_STATUSES or attempt == self.retries:
                    return resp
            time.sleep(self.backoff * 2**attempt)
        raise AssertionError("unreachable")

    def upload(self, filename: str, data: bytes) -> tuple[str | None, str]:
        """Return (file_id, outcome)."""
        resp = self._send(
            "POST",
            f"{self.api_url}/uploads",
            headers={"x-api-key": self.api_key},
            json={"filename": filename, "size": len(data)},
        )
        if resp.status_code == 400:
            try:
                error = resp.json().get("error", "bad_request")
            except ValueError:
                error = "bad_request"
            return None, f"rejected:{error}"
        if resp.status_code != 201:
            return None, f"error:POST /uploads {resp.status_code}"
        body = resp.json()
        put = self._send("PUT", body["upload_url"], data=data, headers={"Content-Length": str(len(data))})
        if put.status_code != 200:
            return body["file_id"], f"error:PUT {put.status_code}"
        return body["file_id"], "uploaded"


def run(
    out_dir: Path, client: IntakeClient, run_id: str, fault_rate: float, seed: int, max_bytes: int, workers: int = 8
) -> list[Result]:
    planned = faults.plan(chunking.pieces(out_dir, run_id, max_bytes), fault_rate, seed, max_bytes, run_id)

    def one(p: faults.Planned) -> Result:
        r = Result(p.piece.name, p.piece.table, p.piece.source, len(p.piece.data), p.fault, p.expected)
        try:
            r.file_id, r.outcome = client.upload(p.piece.name, p.piece.data)
        except requests.RequestException as exc:
            r.outcome = f"error:{type(exc).__name__}"
        logger.info("%s %s %s", r.outcome, r.name, r.fault or "")
        return r

    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(one, planned))


def summarize(results: list[Result]) -> dict:
    """Counts by outcome, and whether every outcome matches what the plan expected at upload time."""
    counts: dict[str, int] = {}
    mismatches = []
    for r in results:
        counts[r.outcome] = counts.get(r.outcome, 0) + 1
        want_rejected = r.expected.startswith("REJECTED:")
        if r.outcome.startswith("error:") or want_rejected != r.outcome.startswith("rejected:"):
            mismatches.append(r.name)
    return {
        "pieces": len(results),
        "faults": sum(1 for r in results if r.fault),
        "counts": counts,
        "mismatches": mismatches,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--api-url", required=True)
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--fault-rate", type=float, default=0.10)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--max-bytes", type=int, default=10 * 1024 * 1024)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--manifest", type=Path)
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    api_key = os.environ.get("INTAKE_API_KEY")
    if not api_key:
        print("INTAKE_API_KEY is not set", file=sys.stderr)
        return 2
    client = IntakeClient(args.api_url, api_key)
    results = run(args.out_dir, client, args.run_id, args.fault_rate, args.seed, args.max_bytes, args.workers)
    summary = summarize(results)
    manifest = {
        "run_id": args.run_id,
        "seed": args.seed,
        "fault_rate": args.fault_rate,
        "summary": summary,
        "files": [asdict(r) for r in results],
    }
    if args.manifest:
        args.manifest.write_text(json.dumps(manifest, indent=2))
    print(json.dumps(summary, indent=2))
    return 1 if summary["mismatches"] else 0


if __name__ == "__main__":
    sys.exit(main())

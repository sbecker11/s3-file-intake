"""Compare schemas/silver_tables.json with the keys in real silver objects.

    python scripts/check_silver_schema.py <bucket> [--write]

For each table, reads the first line of the newest object under silver/<table>/ and compares its
keys (lower-cased, as the JSON SerDe sees them) with the schema's columns. With --write, replaces
the columns of every table that has data with the keys found, in file order; then run
scripts/gen_glue_tables.py and redeploy. Exits 1 if anything differs and --write was not given.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import boto3

SCHEMA = Path(__file__).resolve().parent.parent / "schemas" / "silver_tables.json"


def newest_key(s3, bucket: str, table: str) -> str | None:
    newest = None
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=f"silver/{table}/"):
        for obj in page.get("Contents", []):
            if newest is None or obj["LastModified"] > newest["LastModified"]:
                newest = obj
    return newest["Key"] if newest else None


def first_record_keys(s3, bucket: str, key: str) -> list[str]:
    body = s3.get_object(Bucket=bucket, Key=key, Range="bytes=0-1048575")["Body"].read()
    line = body.split(b"\n", 1)[0]
    return [k.lower() for k in json.loads(line)]


def compare(s3, bucket: str, tables: dict[str, list[str]]) -> dict[str, dict]:
    report = {}
    for table, columns in tables.items():
        key = newest_key(s3, bucket, table)
        if key is None:
            report[table] = {"status": "no_data"}
            continue
        found = first_record_keys(s3, bucket, key)
        if found == columns:
            report[table] = {"status": "ok"}
        else:
            report[table] = {
                "status": "differs",
                "object": key,
                "found": found,
                "missing_in_data": [c for c in columns if c not in found],
                "extra_in_data": [c for c in found if c not in columns],
            }
    return report


def main(argv: list[str], s3=None) -> int:
    args = [a for a in argv if not a.startswith("--")]
    if len(args) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    bucket, write = args[0], "--write" in argv
    doc = json.loads(SCHEMA.read_text())
    report = compare(s3 or boto3.client("s3"), bucket, doc["tables"])
    for table, r in sorted(report.items()):
        line = f"{r['status']:8} {table}"
        if r["status"] == "differs":
            line += f"  missing={r['missing_in_data']} extra={r['extra_in_data']}"
        print(line)
    differs = {t: r for t, r in report.items() if r["status"] == "differs"}
    if differs and write:
        for table, r in differs.items():
            doc["tables"][table] = r["found"]
        SCHEMA.write_text(json.dumps(doc, indent=2) + "\n")
        print(f"Updated {len(differs)} table(s) in {SCHEMA.name}; now run scripts/gen_glue_tables.py")
        return 0
    return 1 if differs else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

"""TransformFunction: convert a valid file to JSON Lines (txt files are copied) under silver/.

Step Functions task; input is the state with classification.valid == true. See CONTRACT.md "transform".
"""

from __future__ import annotations

import csv
import io
import json
import logging
import re
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

from common import aws, config, keys, metrics

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

NDJSON = "application/x-ndjson"
TEXT = "text/plain"
_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def column_name(header: str) -> str:
    """Silver column for a CSV header of a known table: lower snake_case ("Patient ID" -> "patient_id")."""
    return _NON_ALNUM.sub("_", header.strip().lower()).strip("_")


def today() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


def _csv_records(text: str, normalize: bool = False) -> Iterator[dict[str, str]]:
    rows = (row for row in csv.reader(io.StringIO(text, newline="")) if row)
    header = next(rows, [])
    if normalize:
        header = [column_name(h) for h in header]
    for row in rows:
        yield dict(zip(header, row, strict=True))


def _json_records(text: str) -> Iterable[Any]:
    data = json.loads(text)
    return data if isinstance(data, list) else [data]


def _jsonl_records(text: str) -> Iterator[Any]:
    for line in text.split("\n"):  # "\n" only; see classify._check_jsonl
        if line.strip():
            yield json.loads(line)


_READERS = {"csv": _csv_records, "json": _json_records, "jsonl": _jsonl_records}


def _with_run_id(record: Any, run_id: str) -> Any:
    return {**record, "run_id": run_id} if isinstance(record, dict) else record


def _to_ndjson(objects: Iterable[Any]) -> tuple[bytes, int]:
    lines = [json.dumps(obj, separators=(",", ":"), ensure_ascii=False) for obj in objects]
    body = "".join(line + "\n" for line in lines)
    return body.encode("utf-8"), len(lines)


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Read the source version, write the processed object, return its key and record count."""
    file_id: str = event["file_id"]
    source_key: str = event["key"]
    version_id: str = event.get("version_id") or ""
    fmt: str = event["classification"]["format"]

    params: dict[str, Any] = {"Bucket": event["bucket"], "Key": source_key}
    if version_id:
        params["VersionId"] = version_id
    s3 = aws.client("s3")
    data: bytes = s3.get_object(**params)["Body"].read()

    if fmt == "txt":
        body, count, content_type = data, len(data.decode("utf-8-sig").splitlines()), TEXT
    else:
        text = data.decode("utf-8-sig")
        safe_name = keys.safe_filename(event["filename"])
        run_id = keys.run_id_from_filename(safe_name)
        known_table = run_id is not None
        records = _csv_records(text, normalize=known_table) if fmt == "csv" else _READERS[fmt](text)
        if run_id is not None:  # generator files: tag every record so gold models can read one run as a snapshot
            records = (_with_run_id(r, run_id) for r in records)
        body, count = _to_ndjson(records)
        content_type = NDJSON

    output_key = keys.silver_key(file_id, event["filename"], fmt, today())
    s3.put_object(
        Bucket=config.bucket_name(),
        Key=output_key,
        Body=body,
        ContentType=content_type,
        Metadata={"source-key": quote(source_key, safe="/"), "source-version": version_id, "file-id": file_id},
    )
    logger.info("transformed", extra={"file_id": file_id, "output_key": output_key, "records": count})
    metrics.emit("RecordsWritten", count, Table=output_key.split("/")[1])
    metrics.emit("FilesByOutcome", 1, Outcome="PROCESSED")
    return {"output_key": output_key, "records": count}

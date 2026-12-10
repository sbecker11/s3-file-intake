"""TransformFunction: convert a valid file to JSON Lines (txt files are copied) under processed/.

Step Functions task; input is the state with classification.valid == true. See CONTRACT.md "transform".
"""

from __future__ import annotations

import csv
import io
import json
import logging
from collections.abc import Iterable, Iterator
from typing import Any
from urllib.parse import quote

from common import aws, config, keys

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

NDJSON = "application/x-ndjson"
TEXT = "text/plain"


def _csv_records(text: str) -> Iterator[dict[str, str]]:
    rows = (row for row in csv.reader(io.StringIO(text, newline="")) if row)
    header = next(rows, [])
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
        body, count = _to_ndjson(_READERS[fmt](data.decode("utf-8-sig")))
        content_type = NDJSON

    output_key = keys.processed_key(file_id, event["filename"], fmt)
    s3.put_object(
        Bucket=config.bucket_name(),
        Key=output_key,
        Body=body,
        ContentType=content_type,
        Metadata={"source-key": quote(source_key, safe="/"), "source-version": version_id, "file-id": file_id},
    )
    logger.info("transformed", extra={"file_id": file_id, "output_key": output_key, "records": count})
    return {"output_key": output_key, "records": count}

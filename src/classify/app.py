"""ClassifyFunction: validate an incoming file and detect its format.

Step Functions task; input is the execution input. See CONTRACT.md "classify".
Never raises for bad content: an invalid file yields {"valid": False, "reason": ...}.
"""

from __future__ import annotations

import csv
import io
import json
import logging
from typing import Any

from common import aws, config, keys

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

FORMATS = ("csv", "json", "jsonl", "txt")


def _result(valid: bool, fmt: str, reason: str | None) -> dict[str, Any]:
    return {"valid": valid, "format": fmt, "reason": reason}


def _check_csv(text: str) -> str | None:
    """Header row + at least one data row, every row with the header's column count."""
    width: int | None = None
    data_rows = 0
    try:
        for row in csv.reader(io.StringIO(text, newline="")):  # streamed: no list of all rows
            if not row:
                continue
            if width is None:
                width = len(row)
            elif len(row) != width:
                return "invalid_csv"
            else:
                data_rows += 1
    except csv.Error:
        return "invalid_csv"
    return None if data_rows else "invalid_csv"


def _check_json(text: str) -> str | None:
    """An object, or a non-empty array whose elements are all objects."""
    try:
        data = json.loads(text)
    except ValueError:
        return "invalid_json"
    if isinstance(data, dict):
        return None
    if isinstance(data, list) and data and all(isinstance(e, dict) for e in data):
        return None
    return "invalid_json"


def _check_jsonl(text: str) -> str | None:
    """Every non-blank line is a JSON object, and there is at least one."""
    count = 0
    # split on "\n" only: str.splitlines() also splits on U+2028/U+0085, which are legal inside JSON strings
    for line in text.split("\n"):
        line = line.rstrip("\r")
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            return "invalid_jsonl"
        if not isinstance(obj, dict):
            return "invalid_jsonl"
        count += 1
    return None if count else "invalid_jsonl"


_CHECKS = {"csv": _check_csv, "json": _check_json, "jsonl": _check_jsonl, "txt": lambda _text: None}


def _fetch(bucket: str, key: str, version_id: str) -> bytes:
    params: dict[str, Any] = {"Bucket": bucket, "Key": key}
    if version_id:
        params["VersionId"] = version_id
    return aws.client("s3").get_object(**params)["Body"].read()


def classify(event: dict[str, Any]) -> dict[str, Any]:
    """Apply the contract's rules in order and return the classification."""
    fmt = keys.extension(event.get("filename") or "")
    if fmt not in config.allowed_extensions() or fmt not in FORMATS:
        return _result(False, "unknown", "extension_not_allowed")

    size = int(event.get("size") or 0)
    if size > config.max_file_bytes():
        return _result(False, fmt, "too_large")
    if size == 0:
        return _result(False, fmt, "empty")

    data = _fetch(event["bucket"], event["key"], event.get("version_id") or "")
    if len(data) > config.max_file_bytes():
        return _result(False, fmt, "too_large")
    if not data:
        return _result(False, fmt, "empty")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return _result(False, fmt, "not_utf8")

    reason = _CHECKS[fmt](text)
    return _result(reason is None, fmt, reason)


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    result = classify(event)
    logger.info(
        "classified",
        extra={
            "file_id": event.get("file_id"),
            "valid": result["valid"],
            "format": result["format"],
            "reason": result["reason"],
        },
    )
    return result

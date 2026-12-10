"""DynamoDB file records. See CONTRACT.md "DynamoDB record".

One item per file, keyed by file_id. `status` and `updated_at` back the
status-index GSI used by the daily report.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from botocore.exceptions import ClientError

from common import aws, config

RECEIVED = "RECEIVED"
QUEUED = "QUEUED"
PROCESSING = "PROCESSING"
PROCESSED = "PROCESSED"
QUARANTINED = "QUARANTINED"
FAILED = "FAILED"
STATUSES = (RECEIVED, QUEUED, PROCESSING, PROCESSED, QUARANTINED, FAILED)
TERMINAL = (PROCESSED, QUARANTINED, FAILED)

STATUS_INDEX = "status-index"


def now_iso() -> str:
    """UTC timestamp, ISO 8601 with milliseconds and a trailing 'Z' (sorts lexically)."""
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _table():
    return aws.table(config.table_name())


def put_new(item: dict[str, Any]) -> bool:
    """Create the record if this file_id + version_id is new. Returns False for a duplicate event."""
    try:
        _table().put_item(
            Item=item,
            ConditionExpression="attribute_not_exists(file_id) OR version_id <> :v",
            ExpressionAttributeValues={":v": item.get("version_id", "")},
        )
        return True
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise


def get(file_id: str) -> dict[str, Any] | None:
    return _table().get_item(Key={"file_id": file_id}).get("Item")


def set_status(file_id: str, status: str, **fields: Any) -> None:
    """Set status, updated_at and any extra fields on an existing record."""
    if status not in STATUSES:
        raise ValueError(f"unknown status {status!r}")
    names = {"#status": "status"}
    values: dict[str, Any] = {":status": status, ":updated_at": now_iso()}
    sets = ["#status = :status", "updated_at = :updated_at"]
    for i, (name, value) in enumerate(fields.items()):
        names[f"#f{i}"] = name
        values[f":f{i}"] = value
        sets.append(f"#f{i} = :f{i}")
    _table().update_item(
        Key={"file_id": file_id},
        UpdateExpression="SET " + ", ".join(sets),
        ExpressionAttributeNames=names,
        ExpressionAttributeValues=values,
        ConditionExpression="attribute_exists(file_id)",
    )


def to_json(item: dict[str, Any]) -> dict[str, Any]:
    """Convert DynamoDB Decimals so the item can be passed to json.dumps."""
    out: dict[str, Any] = {}
    for k, v in item.items():
        if isinstance(v, Decimal):
            out[k] = int(v) if v == v.to_integral_value() else float(v)
        else:
            out[k] = v
    return out

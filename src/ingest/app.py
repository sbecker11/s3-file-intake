"""IngestFunction: record a new incoming/ object in DynamoDB and queue it for processing.

Trigger: EventBridge S3 "Object Created" (keys under incoming/). See CONTRACT.md "ingest".
"""

from __future__ import annotations

import json
import logging
from typing import Any
from urllib.parse import unquote_plus

from botocore.exceptions import ClientError

from common import aws, config, keys, records

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)


def _resolve_key(bucket: str, key: str) -> str:
    """Return the object's real key when the event key may be URL-encoded.

    Keys issued by POST /uploads use only [A-Za-z0-9._-], so this only matters for
    direct uploads whose names contain spaces or other characters. If the key as
    given does not exist but its decoded form does, use the decoded form.
    """
    if "%" not in key and "+" not in key:
        return key
    s3 = aws.client("s3")
    for candidate in (key, unquote_plus(key)):
        try:
            s3.head_object(Bucket=bucket, Key=candidate)
            return candidate
        except ClientError as exc:
            if exc.response["Error"]["Code"] not in ("404", "NoSuchKey", "NotFound"):
                raise
    return key


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Create the RECEIVED record, send the execution input to SQS, then mark it QUEUED.

    Safe to retry: if an earlier attempt created the record but failed before marking
    it QUEUED, the retry sends the message again (Dispatch is idempotent per version).
    """
    detail = event["detail"]
    bucket: str = detail["bucket"]["name"]
    obj = detail["object"]
    key: str = obj["key"]

    if key.endswith("/") or not key.startswith(keys.INCOMING):
        logger.info("ignored", extra={"bucket": bucket, "key": key})
        return {"status": "ignored"}

    key = _resolve_key(bucket, key)
    file_id, filename = keys.parse_incoming_key(key)
    if file_id is None:
        file_id = keys.direct_upload_file_id(bucket, key)

    execution_input: dict[str, Any] = {
        "file_id": file_id,
        "bucket": bucket,
        "key": key,
        "filename": filename,
        "version_id": obj.get("version-id") or "",
        "size": int(obj.get("size", 0)),
        "etag": obj.get("etag", ""),
    }

    now = records.now_iso()
    created = records.put_new({**execution_input, "status": records.RECEIVED, "received_at": now, "updated_at": now})
    if not created:
        existing = records.get(file_id) or {}
        unfinished = (
            existing.get("status") == records.RECEIVED
            and existing.get("version_id", "") == execution_input["version_id"]
        )
        if not unfinished:
            logger.info(
                "duplicate", extra={"file_id": file_id, "key": key, "version_id": execution_input["version_id"]}
            )
            return {"status": "duplicate", "file_id": file_id}
        logger.info("resending", extra={"file_id": file_id, "key": key})

    aws.client("sqs").send_message(QueueUrl=config.queue_url(), MessageBody=json.dumps(execution_input))
    records.set_status(file_id, records.QUEUED, expected=(records.RECEIVED,))
    logger.info("queued", extra={"file_id": file_id, "key": key, "version_id": execution_input["version_id"]})
    return {"status": "queued", "file_id": file_id}

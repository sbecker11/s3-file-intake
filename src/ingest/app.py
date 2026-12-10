"""IngestFunction: record a new incoming/ object in DynamoDB and queue it for processing.

Trigger: EventBridge S3 "Object Created" (keys under incoming/). See CONTRACT.md "ingest".
"""

from __future__ import annotations

import json
import logging
from typing import Any

from common import aws, config, keys, records

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Create the RECEIVED record, send the execution input to SQS, then mark it QUEUED."""
    detail = event["detail"]
    bucket: str = detail["bucket"]["name"]
    obj = detail["object"]
    key: str = obj["key"]

    if key.endswith("/") or not key.startswith(keys.INCOMING):
        logger.info("ignored", extra={"bucket": bucket, "key": key})
        return {"status": "ignored"}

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
        logger.info("duplicate", extra={"file_id": file_id, "key": key, "version_id": execution_input["version_id"]})
        return {"status": "duplicate", "file_id": file_id}

    aws.client("sqs").send_message(QueueUrl=config.queue_url(), MessageBody=json.dumps(execution_input))
    records.set_status(file_id, records.QUEUED)
    logger.info("queued", extra={"file_id": file_id, "key": key, "version_id": execution_input["version_id"]})
    return {"status": "queued", "file_id": file_id}

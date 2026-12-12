"""Mark a file FAILED and alert SNS when its execution fails, times out or aborts. See CONTRACT.md."""

from __future__ import annotations

import json
import logging
from typing import Any

from botocore.exceptions import ClientError

from common import aws, config, metrics, records

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

SUBJECT = "s3-file-intake: processing failed"
MAX_CAUSE = 1000


def _file_id(raw_input: Any) -> str | None:
    """file_id from the execution input JSON string, or None if missing or unparseable."""
    try:
        data = json.loads(raw_input)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    file_id = data.get("file_id")
    return file_id if isinstance(file_id, str) and file_id else None


def _mark_failed(file_id: str, error: str, cause: str) -> dict[str, Any] | None:
    """Set FAILED unless the record is missing or already terminal; return the record as found."""
    item = records.get(file_id)
    if item is None:
        logger.info("record_not_found", extra={"file_id": file_id})
        return None
    if item.get("status") in records.TERMINAL:
        logger.info("already_terminal", extra={"file_id": file_id, "status": item.get("status")})
        if item.get("status") == records.FAILED:
            # the state machine's MarkFailed state wrote FAILED before the execution failed: count it here,
            # once per failed-execution event, because nothing else emits a metric on that path
            metrics.emit("FilesByOutcome", 1, Outcome="FAILED")
        return item
    try:
        updated = records.set_status(
            file_id,
            records.FAILED,
            expected=(records.RECEIVED, records.QUEUED, records.PROCESSING),
            error=error,
            cause=cause,
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        updated = False
    if not updated:
        logger.info("record_not_updated", extra={"file_id": file_id})
        return item
    logger.info("marked_failed", extra={"file_id": file_id, "error": error})
    metrics.emit("FilesByOutcome", 1, Outcome="FAILED")
    return item


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Update the record (when appropriate) and publish a file.failed alert; return the alert."""
    detail = event.get("detail") or {}
    status = detail.get("status")
    error = detail.get("error") or status
    cause = (detail.get("cause") or "")[:MAX_CAUSE]

    file_id = _file_id(detail.get("input"))
    if file_id is None:
        logger.info("input_without_file_id", extra={"execution_arn": detail.get("executionArn")})
    else:
        item = _mark_failed(file_id, error, cause)
        # The state machine's MarkFailed already recorded the failing step's real error;
        # prefer it over the generic error of the Fail state.
        if item and item.get("status") == records.FAILED and item.get("error"):
            error = str(item["error"])
            cause = str(item.get("cause") or cause)[:MAX_CAUSE]

    message = {
        "event": "file.failed",
        "file_id": file_id,
        "status": status,
        "execution_arn": detail.get("executionArn"),
        "error": error,
        "cause": cause,
    }
    aws.client("sns").publish(TopicArn=config.topic_arn(), Subject=SUBJECT, Message=json.dumps(message))
    logger.info("failure_alert_published", extra={"file_id": file_id, "status": status})
    return message

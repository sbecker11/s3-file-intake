"""DispatchFunction: start one Step Functions execution per queued file.

Trigger: SQS batch with ReportBatchItemFailures. See CONTRACT.md "dispatch".
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from botocore.exceptions import ClientError

from common import aws, config, records

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

_NAME_UNSAFE = re.compile(r"[^A-Za-z0-9_-]")
_MAX_NAME = 80


def execution_name(file_id: str, version_id: str, etag: str) -> str:
    """`<file_id>-<version_id or etag>`, unsafe characters replaced with '_', at most 80 chars."""
    return _NAME_UNSAFE.sub("_", f"{file_id}-{version_id or etag}")[:_MAX_NAME]


def _parse_body(body: str) -> dict[str, Any] | None:
    """Return the execution input, or None when the body is malformed."""
    try:
        data = json.loads(body)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("file_id"), str) or not data["file_id"]:
        return None
    return data


def _dispatch(body: str, data: dict[str, Any]) -> None:
    """Start the execution and mark the record PROCESSING (unless the execution already existed)."""
    file_id = data["file_id"]
    name = execution_name(file_id, str(data.get("version_id") or ""), str(data.get("etag") or ""))
    try:
        resp = aws.client("stepfunctions").start_execution(
            stateMachineArn=config.state_machine_arn(), name=name, input=body
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ExecutionAlreadyExists":
            logger.info("execution_exists", extra={"file_id": file_id, "execution_name": name})
            return
        raise
    arn = resp["executionArn"]
    records.set_status(file_id, records.PROCESSING, expected=(records.RECEIVED, records.QUEUED), execution_arn=arn)
    logger.info("dispatched", extra={"file_id": file_id, "execution_arn": arn})


def handler(event: dict[str, Any], context: Any) -> dict[str, list[dict[str, str]]]:
    """Process each SQS record; report only retryable failures."""
    failures: list[dict[str, str]] = []
    for record in event.get("Records", []):
        message_id = record.get("messageId", "")
        body = record.get("body", "")
        data = _parse_body(body)
        if data is None:
            logger.error("malformed_message_dropped", extra={"message_id": message_id})
            continue
        try:
            _dispatch(body, data)
        except Exception:
            logger.exception("dispatch_failed", extra={"message_id": message_id, "file_id": data["file_id"]})
            failures.append({"itemIdentifier": message_id})
    return {"batchItemFailures": failures}

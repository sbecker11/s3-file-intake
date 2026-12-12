"""QuarantineFunction: copy a rejected file to quarantine/, tagged with its rejection reason.

Step Functions task; input is the state with classification.valid == false. See CONTRACT.md "quarantine".
"""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import quote

from common import aws, config, keys, metrics

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)


def tagging(reason: str, file_id: str) -> str:
    """S3 Tagging query string with URL-encoded values."""
    return f"reason={quote(reason, safe='')}&file-id={quote(file_id, safe='')}"


def handler(event: dict[str, Any], context: Any) -> dict[str, str]:
    """Copy the source version to quarantine/<file_id>/<filename> and return the new key."""
    file_id: str = event["file_id"]
    reason: str = (event.get("classification") or {}).get("reason") or "unknown"
    version_id: str = event.get("version_id") or ""

    source: dict[str, str] = {"Bucket": event["bucket"], "Key": event["key"]}
    if version_id:
        source["VersionId"] = version_id

    dest_key = keys.quarantine_key(file_id, event["filename"])
    aws.client("s3").copy_object(
        CopySource=source,
        Bucket=config.bucket_name(),
        Key=dest_key,
        TaggingDirective="REPLACE",
        Tagging=tagging(reason, file_id),
    )
    logger.info("quarantined", extra={"file_id": file_id, "quarantine_key": dest_key, "reason": reason})
    metrics.emit("FilesQuarantined", 1, Reason=reason)
    metrics.emit("FilesByOutcome", 1, Outcome="QUARANTINED")
    return {"quarantine_key": dest_key}

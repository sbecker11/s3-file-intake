"""GET /files/{fileId}: return a file's processing status. See CONTRACT.md."""

from __future__ import annotations

import logging
from typing import Any

from common import http, keys, records

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

PUBLIC_FIELDS = (
    "file_id",
    "status",
    "filename",
    "size",
    "format",
    "records",
    "output_key",
    "quarantine_key",
    "reason",
    "error",
    "received_at",
    "updated_at",
)


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Look up the record for fileId and return its public fields."""
    file_id = (event.get("pathParameters") or {}).get("fileId")
    if not isinstance(file_id, str) or not keys.is_file_id(file_id):
        logger.info("rejected", extra={"reason": "invalid_file_id"})
        return http.error(400, "fileId must be a uuid")

    item = records.get(file_id)
    if item is None:
        logger.info("not_found", extra={"file_id": file_id})
        return http.error(404, "not_found")

    data = records.to_json(item)
    body = {k: data[k] for k in PUBLIC_FIELDS if k in data}
    logger.info("status_returned", extra={"file_id": file_id, "status": body.get("status")})
    return http.response(200, body)

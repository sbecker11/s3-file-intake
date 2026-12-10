"""POST /uploads: issue a presigned S3 PUT URL under incoming/<file_id>/. See CONTRACT.md."""

from __future__ import annotations

import base64
import binascii
import json
import logging
from typing import Any

from common import aws, config, http, keys

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

EXPIRES_IN = 900


def _parse_body(event: dict[str, Any]) -> dict[str, Any] | None:
    """Return the JSON object body, or None if it is missing or not a JSON object."""
    raw = event.get("body")
    if raw is None or raw == "":
        return None
    if event.get("isBase64Encoded"):
        try:
            raw = base64.b64decode(raw).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError):
            return None
    try:
        body = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return body if isinstance(body, dict) else None


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Validate the requested filename and return a presigned PUT URL for a new file_id."""
    body = _parse_body(event)
    if body is None:
        logger.info("rejected", extra={"reason": "invalid_body"})
        return http.error(400, "request body must be a JSON object")

    filename = body.get("filename")
    if not isinstance(filename, str) or not filename.strip():
        logger.info("rejected", extra={"reason": "missing_filename"})
        return http.error(400, "filename is required")

    allowed = config.allowed_extensions()
    ext = keys.extension(keys.safe_filename(filename))
    if ext not in allowed:
        logger.info("rejected", extra={"reason": "extension_not_allowed", "extension": ext})
        return http.response(
            400,
            {
                "error": "extension_not_allowed",
                "message": f"extension must be one of: {', '.join(allowed)}",
                "allowed_extensions": list(allowed),
            },
        )

    file_id = keys.new_file_id()
    key = keys.incoming_key(file_id, filename)
    url = aws.client("s3").generate_presigned_url(
        "put_object",
        Params={"Bucket": config.bucket_name(), "Key": key},
        ExpiresIn=EXPIRES_IN,
    )
    logger.info("upload_url_issued", extra={"file_id": file_id, "key": key})
    return http.response(
        201,
        {"file_id": file_id, "key": key, "upload_url": url, "expires_in": EXPIRES_IN, "method": "PUT"},
    )

"""API Gateway (REST, Lambda proxy) response helper."""

from __future__ import annotations

import json
from typing import Any


def response(status_code: int, body: dict[str, Any]) -> dict[str, Any]:
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body, default=str),
    }


def error(status_code: int, message: str) -> dict[str, Any]:
    return response(status_code, {"error": message})

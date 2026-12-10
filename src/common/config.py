"""Environment-variable configuration, read at call time so tests can set it per test."""

from __future__ import annotations

import os

DEFAULT_MAX_FILE_BYTES = 10 * 1024 * 1024
DEFAULT_ALLOWED_EXTENSIONS = ("csv", "json", "jsonl", "txt")


def table_name() -> str:
    return os.environ["TABLE_NAME"]


def bucket_name() -> str:
    return os.environ["BUCKET_NAME"]


def topic_arn() -> str:
    return os.environ["TOPIC_ARN"]


def queue_url() -> str:
    return os.environ["QUEUE_URL"]


def state_machine_arn() -> str:
    return os.environ["STATE_MACHINE_ARN"]


def max_file_bytes() -> int:
    return int(os.environ.get("MAX_FILE_BYTES", DEFAULT_MAX_FILE_BYTES))


def allowed_extensions() -> tuple[str, ...]:
    raw = os.environ.get("ALLOWED_EXTENSIONS")
    if not raw:
        return DEFAULT_ALLOWED_EXTENSIONS
    return tuple(e.strip().lower().lstrip(".") for e in raw.split(",") if e.strip())

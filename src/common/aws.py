"""boto3 clients, created on first use and cached per process.

Lambda reuses the process across invocations, so caching saves connection setup.
Tests call `reset_clients()` (see tests/conftest.py) so each test gets clients
created inside its own moto mock.
"""

from __future__ import annotations

from functools import cache

import boto3
from botocore.config import Config

_CONFIG = Config(retries={"max_attempts": 5, "mode": "standard"})


@cache
def client(service: str):
    return boto3.client(service, config=_CONFIG)


@cache
def table(name: str):
    return boto3.resource("dynamodb", config=_CONFIG).Table(name)


def reset_clients() -> None:
    client.cache_clear()
    table.cache_clear()

"""boto3 clients, created on first use and cached per process.

Lambda reuses the process across invocations, so caching saves connection setup.
Tests call `reset_clients()` (see tests/conftest.py) so each test gets clients
created inside its own moto mock.
"""

from __future__ import annotations

import os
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


@cache
def s3_presign_client():
    """S3 client for presigned URLs: SigV4, regional virtual-hosted endpoint.

    The default client can sign with SigV2 against the global endpoint, which
    SigV4-only regions reject and which can redirect for new buckets.
    """
    region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"
    return boto3.client(
        "s3",
        region_name=region,
        endpoint_url=f"https://s3.{region}.amazonaws.com",
        config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}),
    )


def reset_clients() -> None:
    client.cache_clear()
    table.cache_clear()
    s3_presign_client.cache_clear()

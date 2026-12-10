"""Unit tests for QuarantineFunction, written from CONTRACT.md ("quarantine" and Level 2)."""

from __future__ import annotations

import boto3
import pytest

from common import keys
from quarantine import app

FILE_ID = "4e5f6071-3333-4444-8555-666677778888"


def _state(resources, filename, body, reason, *, fmt="csv", version_id=None):
    """Upload the source and build the Quarantine task input (execution input + invalid classification)."""
    data = body.encode() if isinstance(body, str) else body
    key = f"incoming/{FILE_ID}/{filename}"
    uploaded_version = resources.put_incoming(key, data)
    return {
        "file_id": FILE_ID,
        "bucket": resources.bucket,
        "key": key,
        "filename": filename,
        "version_id": uploaded_version if version_id is None else version_id,
        "size": len(data),
        "etag": "etag-1",
        "classification": {"valid": False, "format": fmt, "reason": reason},
    }


def _tags(resources, key):
    tag_set = boto3.client("s3").get_object_tagging(Bucket=resources.bucket, Key=key)["TagSet"]
    return {t["Key"]: t["Value"] for t in tag_set}


def test_copy_lands_at_quarantine_key_with_tags(resources, lambda_context):
    state = _state(resources, "data.csv", "a,b\n1\n", "invalid_csv")

    result = app.handler(state, lambda_context)

    expected_key = f"quarantine/{FILE_ID}/data.csv"
    assert expected_key == keys.quarantine_key(FILE_ID, "data.csv")
    assert result == {"quarantine_key": expected_key}
    assert resources.get_object(expected_key) == b"a,b\n1\n"
    assert _tags(resources, expected_key) == {"reason": "invalid_csv", "file-id": FILE_ID}
    assert resources.get_object(state["key"]) == b"a,b\n1\n"  # source left in place


def test_tag_values_are_url_encoded(resources, lambda_context):
    # '+' and ' ' only survive the round trip if the Tagging values are URL-encoded.
    reason = "bad+value with spaces=1"
    state = _state(resources, "data.txt", b"\xff\xfe", reason, fmt="txt")

    result = app.handler(state, lambda_context)

    assert _tags(resources, result["quarantine_key"]) == {"reason": reason, "file-id": FILE_ID}


def test_existing_source_tags_are_replaced(resources, lambda_context):
    state = _state(resources, "data.json", "[1]", "invalid_json", fmt="json")
    boto3.client("s3").put_object_tagging(
        Bucket=resources.bucket,
        Key=state["key"],
        VersionId=state["version_id"],
        Tagging={"TagSet": [{"Key": "owner", "Value": "someone"}]},
    )

    result = app.handler(state, lambda_context)

    assert _tags(resources, result["quarantine_key"]) == {"reason": "invalid_json", "file-id": FILE_ID}


def test_source_version_honoured(resources, lambda_context):
    old = _state(resources, "data.csv", "old,version\n", "invalid_csv")
    resources.put_incoming(old["key"], "new,version\n1,2\n")  # newer version of the same key

    result = app.handler(old, lambda_context)

    assert resources.get_object(result["quarantine_key"]) == b"old,version\n"


def test_unversioned_source_copies_latest(resources, lambda_context):
    _state(resources, "data.csv", "first\n", "invalid_csv")
    state = _state(resources, "data.csv", "second\n", "invalid_csv", version_id="")

    result = app.handler(state, lambda_context)

    assert result == {"quarantine_key": f"quarantine/{FILE_ID}/data.csv"}
    assert resources.get_object(result["quarantine_key"]) == b"second\n"


@pytest.mark.parametrize(
    ("filename", "expected_name"),
    [("program.exe", "program.exe"), ("my file (1).csv", "my_file_1_.csv")],
)
def test_returns_quarantine_key_for_filename(resources, lambda_context, filename, expected_name):
    state = _state(resources, filename, "x", "extension_not_allowed", fmt="unknown")

    result = app.handler(state, lambda_context)

    assert result == {"quarantine_key": keys.quarantine_key(FILE_ID, filename)}
    assert result["quarantine_key"] == f"quarantine/{FILE_ID}/{expected_name}"
    assert resources.get_object(result["quarantine_key"]) == b"x"

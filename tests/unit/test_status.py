"""Tests for StatusFunction (GET /files/{fileId}), written from CONTRACT.md "status"."""

from __future__ import annotations

import json
from decimal import Decimal

import pytest

from common import keys
from status import app

ALLOWED = {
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
}


def _get(api_event, lambda_context, file_id):
    event = api_event("GET", f"/files/{file_id}", path_parameters={"fileId": file_id})
    resp = app.handler(event, lambda_context)
    return resp["statusCode"], json.loads(resp["body"])


def test_processed_record_returns_only_allowed_fields(resources, api_event, lambda_context):
    fid = keys.new_file_id()
    resources.put_item(
        {
            "file_id": fid,
            "status": "PROCESSED",
            "bucket": resources.bucket,
            "key": f"incoming/{fid}/data.csv",
            "filename": "data.csv",
            "version_id": "v1",
            "etag": "etag-1",
            "size": Decimal("123"),
            "received_at": "2026-12-10T12:00:00.000Z",
            "updated_at": "2026-12-10T12:01:00.000Z",
            "execution_arn": "arn:aws:states:us-east-1:123456789012:execution:sm:x",
            "format": "csv",
            "output_key": f"processed/{fid}/data.jsonl",
            "records": Decimal("2"),
        }
    )

    status, body = _get(api_event, lambda_context, fid)

    assert status == 200
    assert body == {
        "file_id": fid,
        "status": "PROCESSED",
        "filename": "data.csv",
        "size": 123,
        "format": "csv",
        "records": 2,
        "output_key": f"processed/{fid}/data.jsonl",
        "received_at": "2026-12-10T12:00:00.000Z",
        "updated_at": "2026-12-10T12:01:00.000Z",
    }
    assert isinstance(body["size"], int) and isinstance(body["records"], int)


def test_quarantined_and_failed_fields_and_no_internal_fields(resources, api_event, lambda_context):
    fid = keys.new_file_id()
    resources.put_item(
        {
            "file_id": fid,
            "status": "QUARANTINED",
            "bucket": resources.bucket,
            "key": f"incoming/{fid}/x.exe",
            "filename": "x.exe",
            "version_id": "",
            "etag": "e",
            "size": Decimal("7"),
            "format": "unknown",
            "quarantine_key": f"quarantine/{fid}/x.exe",
            "reason": "extension_not_allowed",
            "error": "States.TaskFailed",
            "cause": "secret stack trace",
            "execution_arn": "arn:x",
            "received_at": "2026-12-10T12:00:00.000Z",
            "updated_at": "2026-12-10T12:01:00.000Z",
        }
    )

    status, body = _get(api_event, lambda_context, fid)

    assert status == 200
    assert set(body) <= ALLOWED
    for hidden in ("bucket", "key", "version_id", "etag", "execution_arn", "cause"):
        assert hidden not in body
    assert body["quarantine_key"] == f"quarantine/{fid}/x.exe"
    assert body["reason"] == "extension_not_allowed"
    assert body["error"] == "States.TaskFailed"
    assert body["size"] == 7


def test_missing_attributes_are_omitted(resources, api_event, lambda_context):
    fid = keys.new_file_id()
    resources.put_item(
        {
            "file_id": fid,
            "status": "QUEUED",
            "filename": "a.txt",
            "size": Decimal("3"),
            "received_at": "2026-12-10T12:00:00.000Z",
            "updated_at": "2026-12-10T12:00:00.000Z",
        }
    )

    status, body = _get(api_event, lambda_context, fid)

    assert status == 200
    assert body == {
        "file_id": fid,
        "status": "QUEUED",
        "filename": "a.txt",
        "size": 3,
        "received_at": "2026-12-10T12:00:00.000Z",
        "updated_at": "2026-12-10T12:00:00.000Z",
    }
    for absent in ("format", "records", "output_key", "quarantine_key", "reason", "error"):
        assert absent not in body


def test_fractional_decimal_is_converted(resources, api_event, lambda_context):
    fid = keys.new_file_id()
    resources.put_item({"file_id": fid, "status": "RECEIVED", "size": Decimal("1.5")})

    status, body = _get(api_event, lambda_context, fid)

    assert status == 200
    assert body["size"] == 1.5


def test_unknown_id_is_404(resources, api_event, lambda_context):
    status, body = _get(api_event, lambda_context, keys.new_file_id())
    assert status == 404
    assert body == {"error": "not_found"}


@pytest.mark.parametrize("bad_id", ["not-a-uuid", "123", "../etc/passwd", "ZZZZZZZZ-ZZZZ-ZZZZ-ZZZZ-ZZZZZZZZZZZZ"])
def test_non_uuid_id_is_400(resources, api_event, lambda_context, bad_id):
    status, body = _get(api_event, lambda_context, bad_id)
    assert status == 400
    assert "error" in body

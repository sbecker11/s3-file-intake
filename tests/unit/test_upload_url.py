"""Tests for UploadUrlFunction (POST /uploads), written from CONTRACT.md "upload_url"."""

from __future__ import annotations

import base64
import json
from urllib.parse import parse_qs, unquote, urlparse

import pytest
import requests

from common import config, keys
from upload_url import app


def _call(api_event, lambda_context, body):
    resp = app.handler(api_event("POST", "/uploads", body=body), lambda_context)
    return resp["statusCode"], json.loads(resp["body"])


def _assert_presigned_put_url(url: str, bucket: str, key: str) -> None:
    parsed = urlparse(url)
    assert parsed.scheme == "https"
    path = unquote(parsed.path)
    # virtual-hosted style (bucket in host) or path style (bucket first in path)
    assert parsed.hostname.startswith(f"{bucket}.") or path.startswith(f"/{bucket}/")
    assert path.endswith(f"/{key}")
    query = parse_qs(parsed.query)
    # SigV4 against the regional endpoint (review finding: SigV2/global host fails in newer regions)
    assert query["X-Amz-Algorithm"] == ["AWS4-HMAC-SHA256"]
    assert query["X-Amz-Expires"] == ["900"]
    assert "X-Amz-Signature" in query
    assert parsed.hostname == f"{bucket}.s3.us-east-1.amazonaws.com"
    assert "content-length" in query["X-Amz-SignedHeaders"][0].split(";")


def test_created_with_presigned_put_url(resources, api_event, lambda_context):
    status, body = _call(api_event, lambda_context, {"filename": "data.csv", "size": 8})

    assert status == 201
    assert set(body) >= {"file_id", "key", "upload_url", "expires_in", "method"}
    file_id = body["file_id"]
    assert keys.is_file_id(file_id)
    assert body["key"] == f"incoming/{file_id}/data.csv"
    assert body["expires_in"] == 900
    assert body["method"] == "PUT"
    _assert_presigned_put_url(body["upload_url"], resources.bucket, body["key"])


def test_response_is_json_api_gateway_proxy_shape(resources, api_event, lambda_context):
    resp = app.handler(api_event("POST", "/uploads", body={"filename": "a.txt", "size": 8}), lambda_context)
    assert resp["statusCode"] == 201
    assert resp["headers"]["Content-Type"] == "application/json"
    assert isinstance(resp["body"], str)


def test_presigned_url_accepts_a_put_of_the_object(resources, api_event, lambda_context):
    _, body = _call(api_event, lambda_context, {"filename": "data.csv", "size": 8})

    put = requests.put(body["upload_url"], data=b"a,b\n1,2\n", timeout=10)

    assert put.status_code == 200
    assert resources.get_object(body["key"]) == b"a,b\n1,2\n"


def test_each_request_gets_a_new_file_id(resources, api_event, lambda_context):
    _, first = _call(api_event, lambda_context, {"filename": "data.csv", "size": 8})
    _, second = _call(api_event, lambda_context, {"filename": "data.csv", "size": 8})
    assert first["file_id"] != second["file_id"]


def test_filename_is_sanitised(resources, api_event, lambda_context):
    status, body = _call(api_event, lambda_context, {"filename": "../../My Report (final).CSV", "size": 8})

    assert status == 201
    file_id = body["file_id"]
    assert body["key"] == keys.incoming_key(file_id, "../../My Report (final).CSV")
    assert body["key"] == f"incoming/{file_id}/My_Report_final_.CSV"
    assert ".." not in body["key"]
    _assert_presigned_put_url(body["upload_url"], resources.bucket, body["key"])


def test_missing_body_is_400(resources, api_event, lambda_context):
    status, body = _call(api_event, lambda_context, None)
    assert status == 400
    assert "error" in body


def test_invalid_json_is_400(resources, api_event, lambda_context):
    status, body = _call(api_event, lambda_context, "{not json")
    assert status == 400
    assert "error" in body


@pytest.mark.parametrize("payload", [{}, {"name": "data.csv"}, {"filename": ""}, {"filename": None}])
def test_missing_filename_is_400(resources, api_event, lambda_context, payload):
    status, body = _call(api_event, lambda_context, payload)
    assert status == 400
    assert "error" in body


@pytest.mark.parametrize("payload", ["[]", '["data.csv"]', '"data.csv"', "null", '{"filename": 42}'])
def test_body_that_is_not_an_object_with_string_filename_is_400(resources, api_event, lambda_context, payload):
    status, body = _call(api_event, lambda_context, payload)
    assert status == 400
    assert "error" in body


@pytest.mark.parametrize("filename", ["malware.exe", "noextension", "archive.csv.zip"])
def test_disallowed_extension_is_400_and_lists_allowed(resources, api_event, lambda_context, filename):
    status, body = _call(api_event, lambda_context, {"filename": filename})

    assert status == 400
    text = json.dumps(body)
    assert "extension_not_allowed" in text
    for ext in config.allowed_extensions():
        assert ext in text


def test_allowed_extensions_follow_configuration(resources, api_event, lambda_context, monkeypatch):
    monkeypatch.setenv("ALLOWED_EXTENSIONS", "txt")

    status, body = _call(api_event, lambda_context, {"filename": "data.csv", "size": 8})
    assert status == 400
    assert "extension_not_allowed" in json.dumps(body)

    status, _ = _call(api_event, lambda_context, {"filename": "notes.txt", "size": 8})
    assert status == 201


def test_base64_encoded_body_is_decoded(resources, api_event, lambda_context):
    event = api_event("POST", "/uploads", body=base64.b64encode(b'{"filename": "data.csv", "size": 8}').decode())
    event["isBase64Encoded"] = True

    resp = app.handler(event, lambda_context)

    assert resp["statusCode"] == 201
    assert json.loads(resp["body"])["key"].endswith("/data.csv")


@pytest.mark.parametrize("size", [None, 0, -1, 1025, "8", 1.5, True])
def test_missing_or_out_of_range_size_is_400(resources, api_event, lambda_context, size):
    """Added after review: the declared size is required, 1..MAX_FILE_BYTES (1024 in tests), and is signed."""
    payload = {"filename": "data.csv"} if size is None else {"filename": "data.csv", "size": size}
    status, body = _call(api_event, lambda_context, payload)
    assert status == 400
    assert body["error"] == "invalid_size"

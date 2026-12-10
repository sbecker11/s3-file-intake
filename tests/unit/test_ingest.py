"""Unit tests for IngestFunction, written from CONTRACT.md ("ingest" and Level 2)."""

from __future__ import annotations

from unittest import mock

import pytest
from botocore.exceptions import ClientError

from common import aws as common_aws
from common import keys
from ingest import app

FILE_ID = "0b7a5c1e-3f2d-4e8a-9b6c-1d2e3f4a5b6c"
INGEST_ATTRIBUTES = {
    "file_id",
    "status",
    "bucket",
    "key",
    "filename",
    "version_id",
    "etag",
    "size",
    "received_at",
    "updated_at",
}


def _execution_input(resources, file_id, key, filename, version_id, size, etag):
    return {
        "file_id": file_id,
        "bucket": resources.bucket,
        "key": key,
        "filename": filename,
        "version_id": version_id,
        "size": size,
        "etag": etag,
    }


def test_uuid_key_creates_queued_record_and_one_message(resources, s3_object_created_event, lambda_context):
    key = f"incoming/{FILE_ID}/data.csv"
    event = s3_object_created_event(key, size=12, version_id="v1", etag="etag-1")

    result = app.handler(event, lambda_context)

    assert result == {"status": "queued", "file_id": FILE_ID}
    item = resources.item(FILE_ID)
    assert set(item) >= INGEST_ATTRIBUTES
    assert item["status"] == "QUEUED"
    assert item["bucket"] == resources.bucket
    assert item["key"] == key
    assert item["filename"] == "data.csv"
    assert item["version_id"] == "v1"
    assert item["etag"] == "etag-1"
    assert item["size"] == 12
    assert item["received_at"].endswith("Z") and item["updated_at"].endswith("Z")
    assert item["updated_at"] >= item["received_at"]

    messages = resources.queued_messages()
    assert messages == [_execution_input(resources, FILE_ID, key, "data.csv", "v1", 12, "etag-1")]


def test_key_without_uuid_gets_new_file_id(resources, s3_object_created_event, lambda_context):
    key = "incoming/report.json"
    result = app.handler(s3_object_created_event(key, size=5), lambda_context)

    assert result["status"] == "queued"
    file_id = result["file_id"]
    assert keys.is_file_id(file_id)
    item = resources.item(file_id)
    assert item["status"] == "QUEUED"
    assert item["key"] == key
    assert item["filename"] == "report.json"
    [message] = resources.queued_messages()
    assert message == _execution_input(resources, file_id, key, "report.json", "v1", 5, "etag-1")


def test_two_direct_uploads_get_different_file_ids(resources, s3_object_created_event, lambda_context):
    first = app.handler(s3_object_created_event("incoming/a.csv", size=5), lambda_context)
    second = app.handler(s3_object_created_event("incoming/b.csv", size=5), lambda_context)
    assert first["file_id"] != second["file_id"]


def test_missing_version_id_is_empty_string(resources, s3_object_created_event, lambda_context):
    key = f"incoming/{FILE_ID}/notes.txt"
    result = app.handler(s3_object_created_event(key, size=3, version_id=None), lambda_context)

    assert result == {"status": "queued", "file_id": FILE_ID}
    assert resources.item(FILE_ID)["version_id"] == ""
    [message] = resources.queued_messages()
    assert message["version_id"] == ""


def test_key_is_used_as_is(resources, s3_object_created_event, lambda_context):
    key = f"incoming/{FILE_ID}/my data.csv"
    app.handler(s3_object_created_event(key, size=3), lambda_context)

    item = resources.item(FILE_ID)
    assert item["key"] == key
    assert item["filename"] == "my data.csv"
    [message] = resources.queued_messages()
    assert message["key"] == key


def test_duplicate_event_same_version_sends_nothing(resources, s3_object_created_event, lambda_context):
    key = f"incoming/{FILE_ID}/data.csv"
    event = s3_object_created_event(key, size=12, version_id="v1")

    assert app.handler(event, lambda_context)["status"] == "queued"
    assert app.handler(event, lambda_context) == {"status": "duplicate", "file_id": FILE_ID}

    assert len(resources.queued_messages()) == 1
    assert resources.item(FILE_ID)["status"] == "QUEUED"


def test_new_version_of_same_key_is_queued_again(resources, s3_object_created_event, lambda_context):
    key = f"incoming/{FILE_ID}/data.csv"
    app.handler(s3_object_created_event(key, size=12, version_id="v1", etag="etag-1"), lambda_context)
    result = app.handler(s3_object_created_event(key, size=20, version_id="v2", etag="etag-2"), lambda_context)

    assert result == {"status": "queued", "file_id": FILE_ID}
    messages = resources.queued_messages()
    assert [m["version_id"] for m in messages] == ["v1", "v2"]
    assert messages[1] == _execution_input(resources, FILE_ID, key, "data.csv", "v2", 20, "etag-2")
    item = resources.item(FILE_ID)
    assert item["status"] == "QUEUED"
    assert item["version_id"] == "v2"
    assert item["size"] == 20


@pytest.mark.parametrize("key", ["incoming/folder/", f"incoming/{FILE_ID}/"])
def test_folder_marker_is_ignored(resources, s3_object_created_event, lambda_context, key):
    result = app.handler(s3_object_created_event(key, size=0), lambda_context)

    assert result == {"status": "ignored"}
    assert resources.queued_messages() == []
    assert resources.item(FILE_ID) is None


def test_queue_error_raises_and_record_not_queued(resources, s3_object_created_event, lambda_context):
    sqs = common_aws.client("sqs")
    error = ClientError({"Error": {"Code": "InternalError", "Message": "boom"}}, "SendMessage")
    with mock.patch.object(sqs, "send_message", side_effect=error), pytest.raises(ClientError):
        app.handler(s3_object_created_event(f"incoming/{FILE_ID}/data.csv", size=3), lambda_context)

    assert resources.item(FILE_ID)["status"] == "RECEIVED"


def test_duplicate_event_for_direct_upload_is_detected(resources, s3_object_created_event, lambda_context):
    """Added at integration: direct uploads get a stable file_id, so redelivered events are duplicates."""
    event = s3_object_created_event("incoming/direct.csv", size=5, version_id="v1")
    first = app.handler(event, lambda_context)
    second = app.handler(event, lambda_context)
    assert first["status"] == "queued"
    assert second == {"status": "duplicate", "file_id": first["file_id"]}
    assert len(resources.queued_messages()) == 1


def test_retry_after_failed_send_resends_instead_of_dropping(resources, s3_object_created_event, lambda_context):
    """Added after review: a retry must not strand a record in RECEIVED."""
    key = f"incoming/{FILE_ID}/retry.csv"
    event = s3_object_created_event(key, size=5, version_id="v1")
    sqs = common_aws.client("sqs")
    throttled = ClientError({"Error": {"Code": "Throttling"}}, "Send")
    with mock.patch.object(sqs, "send_message", side_effect=throttled), pytest.raises(ClientError):
        app.handler(event, lambda_context)
    assert resources.item(FILE_ID)["status"] == "RECEIVED"

    assert app.handler(event, lambda_context) == {"status": "queued", "file_id": FILE_ID}
    assert resources.item(FILE_ID)["status"] == "QUEUED"
    assert len(resources.queued_messages()) == 1


def test_queued_never_overwrites_a_later_status(resources, s3_object_created_event, lambda_context):
    """Added after review: ingest only moves RECEIVED -> QUEUED."""
    key = f"incoming/{FILE_ID}/late.csv"
    event = s3_object_created_event(key, size=5, version_id="v1")
    app.handler(event, lambda_context)
    resources.put_item({**resources.item(FILE_ID), "status": "PROCESSED"})
    assert app.handler(event, lambda_context)["status"] == "duplicate"
    assert resources.item(FILE_ID)["status"] == "PROCESSED"


def test_url_encoded_event_key_resolves_to_real_object(resources, s3_object_created_event, lambda_context):
    """Added after review: if the event key is URL-encoded, ingest records the real key."""
    real_key = "incoming/my data.csv"
    version = resources.put_incoming(real_key, "a,b\n1,2\n")
    result = app.handler(s3_object_created_event("incoming/my+data.csv", size=8, version_id=version), lambda_context)
    [message] = resources.queued_messages()
    assert message["key"] == real_key and message["filename"] == "my data.csv"
    assert resources.item(result["file_id"])["key"] == real_key


def test_plain_plus_in_key_is_kept_when_that_object_exists(resources, s3_object_created_event, lambda_context):
    real_key = "incoming/c++notes.txt"
    version = resources.put_incoming(real_key, "hi")
    app.handler(s3_object_created_event(real_key, size=2, version_id=version), lambda_context)
    [message] = resources.queued_messages()
    assert message["key"] == real_key

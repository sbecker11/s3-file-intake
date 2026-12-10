"""Tests for FailureFunction (Step Functions execution FAILED/TIMED_OUT/ABORTED), from CONTRACT.md "failure"."""

from __future__ import annotations

import pytest

from common import keys, records
from failure import app

SUBJECT = "s3-file-intake: processing failed"
MESSAGE_FIELDS = {"event", "file_id", "status", "execution_arn", "error", "cause"}


def _seed(resources, status: str = records.PROCESSING) -> str:
    fid = keys.new_file_id()
    resources.put_item(
        {
            "file_id": fid,
            "status": status,
            "filename": "data.csv",
            "received_at": "2026-12-10T12:00:00.000Z",
            "updated_at": "2026-12-10T12:00:00.000Z",
        }
    )
    return fid


def _input(fid: str) -> dict:
    return {
        "file_id": fid,
        "bucket": "b",
        "key": f"incoming/{fid}/data.csv",
        "filename": "data.csv",
        "version_id": "v1",
        "size": 5,
        "etag": "e",
    }


def _single_alert(resources) -> dict:
    published = resources.published_messages()
    assert len(published) == 1
    assert published[0]["Subject"] == SUBJECT
    message = published[0]["Message"]
    assert isinstance(message, dict)
    assert set(message) == MESSAGE_FIELDS
    assert message["event"] == "file.failed"
    return message


def test_failed_execution_marks_record_failed_and_alerts(resources, sfn_status_event, lambda_context):
    fid = _seed(resources)
    event = sfn_status_event("FAILED", _input(fid), error="States.TaskFailed", cause="boom")

    result = app.handler(event, lambda_context)

    item = resources.item(fid)
    assert item["status"] == records.FAILED
    assert item["error"] == "States.TaskFailed"
    assert item["cause"] == "boom"
    assert item["updated_at"] != "2026-12-10T12:00:00.000Z"

    message = _single_alert(resources)
    assert message == result
    assert message["file_id"] == fid
    assert message["status"] == "FAILED"
    assert message["execution_arn"] == event["detail"]["executionArn"]
    assert message["error"] == "States.TaskFailed"
    assert message["cause"] == "boom"


@pytest.mark.parametrize("status", ["TIMED_OUT", "ABORTED"])
def test_timed_out_and_aborted_without_error_use_status(resources, sfn_status_event, lambda_context, status):
    fid = _seed(resources, records.QUEUED)
    event = sfn_status_event(status, _input(fid), error=None, cause=None)

    result = app.handler(event, lambda_context)

    item = resources.item(fid)
    assert item["status"] == records.FAILED
    assert item["error"] == status
    assert item["cause"] == ""
    message = _single_alert(resources)
    assert message == result
    assert message["status"] == status and message["file_id"] == fid


@pytest.mark.parametrize("status", ["TIMED_OUT", "ABORTED"])
def test_timed_out_and_aborted_with_error(resources, sfn_status_event, lambda_context, status):
    fid = _seed(resources)
    app.handler(sfn_status_event(status, _input(fid), error="States.Timeout", cause="took too long"), lambda_context)

    item = resources.item(fid)
    assert item["status"] == records.FAILED
    assert item["error"] == "States.Timeout"
    assert item["cause"] == "took too long"
    assert _single_alert(resources)["status"] == status


def test_cause_truncated_to_1000_chars(resources, sfn_status_event, lambda_context):
    fid = _seed(resources)
    long_cause = "c" * 1500 + "END"

    result = app.handler(sfn_status_event("FAILED", _input(fid), cause=long_cause), lambda_context)

    assert resources.item(fid)["cause"] == "c" * 1000
    message = _single_alert(resources)
    assert message == result
    # contract does not say whether the alert's cause is truncated; it must be the original or its prefix
    assert message["cause"] in (long_cause[:1000], long_cause)


@pytest.mark.parametrize("terminal", [records.PROCESSED, records.QUARANTINED, records.FAILED])
def test_terminal_record_unchanged_but_alert_published(resources, sfn_status_event, lambda_context, terminal):
    fid = _seed(resources, terminal)
    before = resources.item(fid)

    result = app.handler(sfn_status_event("FAILED", _input(fid), error="Late.Error", cause="late"), lambda_context)

    assert resources.item(fid) == before
    message = _single_alert(resources)
    assert message == result
    assert message["file_id"] == fid


@pytest.mark.parametrize("execution_input", [None, "not json {", "{}", '{"bucket": "b"}', "[1, 2]"])
def test_missing_or_unparseable_input_alerts_with_null_file_id(
    resources, sfn_status_event, lambda_context, execution_input
):
    event = sfn_status_event("FAILED", execution_input)

    result = app.handler(event, lambda_context)

    message = _single_alert(resources)
    assert message == result
    assert message["file_id"] is None
    assert message["status"] == "FAILED"
    assert message["execution_arn"] == event["detail"]["executionArn"]


def test_unknown_file_id_alerts_without_creating_record(resources, sfn_status_event, lambda_context):
    fid = keys.new_file_id()

    result = app.handler(sfn_status_event("FAILED", _input(fid)), lambda_context)

    assert resources.item(fid) is None
    message = _single_alert(resources)
    assert message == result
    assert message["file_id"] == fid


def test_record_deleted_before_update_still_alerts(resources, sfn_status_event, lambda_context, monkeypatch):
    """Race: the record exists when read but the conditional update finds it gone."""
    from botocore.exceptions import ClientError

    fid = _seed(resources)

    def vanished(*_args, **_kwargs):
        raise ClientError({"Error": {"Code": "ConditionalCheckFailedException", "Message": "gone"}}, "UpdateItem")

    monkeypatch.setattr(records, "set_status", vanished)

    result = app.handler(sfn_status_event("FAILED", _input(fid)), lambda_context)

    message = _single_alert(resources)
    assert message == result
    assert message["file_id"] == fid


def test_alert_uses_error_recorded_by_state_machine(resources, sfn_status_event, lambda_context):
    """Added after review: MarkFailed records the failing step's error; the alert should carry it."""
    file_id = keys.new_file_id()
    resources.put_item(
        {
            "file_id": file_id,
            "status": "FAILED",
            "error": "Lambda.Unknown",
            "cause": "Transform ran out of memory",
            "updated_at": records.now_iso(),
        }
    )
    message = app.handler(
        sfn_status_event("FAILED", {"file_id": file_id}, error="IntakeFailed", cause="generic"), lambda_context
    )
    assert message["error"] == "Lambda.Unknown"
    assert message["cause"] == "Transform ran out of memory"

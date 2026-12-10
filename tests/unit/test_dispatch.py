"""Unit tests for DispatchFunction, written from CONTRACT.md ("dispatch" and Level 2)."""

from __future__ import annotations

import json
import re
from unittest import mock

import boto3
import pytest
from botocore.exceptions import ClientError

from common import aws as common_aws
from dispatch import app

FILE_IDS = [
    "1a2b3c4d-0000-4000-8000-000000000001",
    "1a2b3c4d-0000-4000-8000-000000000002",
    "1a2b3c4d-0000-4000-8000-000000000003",
    "1a2b3c4d-0000-4000-8000-000000000004",
]


def _body(resources, file_id, version_id="v1", etag="etag-1"):
    return {
        "file_id": file_id,
        "bucket": resources.bucket,
        "key": f"incoming/{file_id}/data.csv",
        "filename": "data.csv",
        "version_id": version_id,
        "size": 12,
        "etag": etag,
    }


def _queued_record(resources, body):
    resources.put_item(
        {
            **body,
            "status": "QUEUED",
            "received_at": "2026-12-10T12:00:00.000Z",
            "updated_at": "2026-12-10T12:00:00.000Z",
        }
    )


def _expected_name(file_id, version_id, etag):
    return re.sub(r"[^A-Za-z0-9_-]", "_", f"{file_id}-{version_id or etag}")[:80]


def _executions(resources):
    return boto3.client("stepfunctions").list_executions(stateMachineArn=resources.state_machine_arn)["executions"]


def _client_error(code, operation="StartExecution"):
    return ClientError({"Error": {"Code": code, "Message": code}}, operation)


def _already_exists():
    sfn = common_aws.client("stepfunctions")
    return sfn.exceptions.ExecutionAlreadyExists(
        {"Error": {"Code": "ExecutionAlreadyExists", "Message": "Execution Already Exists"}}, "StartExecution"
    )


def test_one_execution_per_message_and_record_processing(resources, sqs_event, lambda_context):
    bodies = [_body(resources, FILE_IDS[0]), _body(resources, FILE_IDS[1], version_id="v7")]
    for b in bodies:
        _queued_record(resources, b)

    result = app.handler(sqs_event(*bodies), lambda_context)

    assert result == {"batchItemFailures": []}
    executions = {e["name"]: e["executionArn"] for e in _executions(resources)}
    assert set(executions) == {f"{FILE_IDS[0]}-v1", f"{FILE_IDS[1]}-v7"}
    sfn = boto3.client("stepfunctions")
    for b in bodies:
        arn = executions[f"{b['file_id']}-{b['version_id']}"]
        assert json.loads(sfn.describe_execution(executionArn=arn)["input"]) == b
        item = resources.item(b["file_id"])
        assert item["status"] == "PROCESSING"
        assert item["execution_arn"] == arn
        assert item["updated_at"] > "2026-12-10T12:00:00.000Z"


def test_execution_uses_state_machine_arn_name_and_body_as_input(resources, sqs_event, lambda_context):
    body = _body(resources, FILE_IDS[0])
    _queued_record(resources, body)
    sfn = common_aws.client("stepfunctions")
    real = sfn.start_execution
    with mock.patch.object(sfn, "start_execution", side_effect=real) as start:
        app.handler(sqs_event(body), lambda_context)

    kwargs = start.call_args.kwargs
    assert kwargs["stateMachineArn"] == resources.state_machine_arn
    assert kwargs["name"] == f"{FILE_IDS[0]}-v1"
    assert json.loads(kwargs["input"]) == body


@pytest.mark.parametrize(
    ("version_id", "etag"),
    [
        ("3HL4kqtJlcpXroDTDmJ+rmSpXd3dIbrHY.aZ/Q", "etag-1"),  # unsafe characters
        ("", '"9b2cf535f27731c974343645a3985328"'),  # unversioned: falls back to the (quoted) etag
        ("v" * 120, "etag-1"),  # long: truncated to 80
        ("a b:c;d", "etag-1"),
    ],
)
def test_execution_name_sanitised_and_truncated(resources, sqs_event, lambda_context, version_id, etag):
    body = _body(resources, FILE_IDS[0], version_id=version_id, etag=etag)
    _queued_record(resources, body)

    assert app.handler(sqs_event(body), lambda_context) == {"batchItemFailures": []}

    [execution] = _executions(resources)
    name = execution["name"]
    assert name == _expected_name(FILE_IDS[0], version_id, etag)
    assert len(name) <= 80
    assert re.fullmatch(r"[A-Za-z0-9_-]+", name)


def test_redelivered_message_execution_already_exists_is_success(resources, sqs_event, lambda_context):
    body = _body(resources, FILE_IDS[0])
    _queued_record(resources, body)
    assert app.handler(sqs_event(body), lambda_context) == {"batchItemFailures": []}
    before = resources.item(FILE_IDS[0])
    assert before["status"] == "PROCESSING"

    sfn = common_aws.client("stepfunctions")
    with mock.patch.object(sfn, "start_execution", side_effect=_already_exists()):
        result = app.handler(sqs_event(body), lambda_context)

    assert result == {"batchItemFailures": []}
    assert resources.item(FILE_IDS[0]) == before  # update skipped for an already-existing execution


def test_already_exists_skips_record_update(resources, sqs_event, lambda_context):
    body = _body(resources, FILE_IDS[0])
    _queued_record(resources, body)
    sfn = common_aws.client("stepfunctions")
    with mock.patch.object(sfn, "start_execution", side_effect=_already_exists()):
        assert app.handler(sqs_event(body), lambda_context) == {"batchItemFailures": []}

    item = resources.item(FILE_IDS[0])
    assert item["status"] == "QUEUED"
    assert "execution_arn" not in item


@pytest.mark.parametrize("raw_body", ["{not json", json.dumps({"bucket": "b", "key": "k"}), "", "[1, 2]"])
def test_malformed_body_is_dropped(resources, sqs_event, lambda_context, raw_body):
    event = sqs_event({"placeholder": True})
    event["Records"][0]["body"] = raw_body

    assert app.handler(event, lambda_context) == {"batchItemFailures": []}
    assert _executions(resources) == []


@pytest.mark.parametrize("error", [_client_error("ThrottlingException"), RuntimeError("boom")])
def test_start_execution_error_reports_only_that_message(resources, sqs_event, lambda_context, error):
    bodies = [_body(resources, fid) for fid in FILE_IDS[:3]]
    for b in bodies:
        _queued_record(resources, b)
    sfn = common_aws.client("stepfunctions")
    real = sfn.start_execution

    def start(**kwargs):
        if json.loads(kwargs["input"])["file_id"] == FILE_IDS[1]:
            raise error
        return real(**kwargs)

    with mock.patch.object(sfn, "start_execution", side_effect=start):
        result = app.handler(sqs_event(*bodies), lambda_context)

    assert result == {"batchItemFailures": [{"itemIdentifier": "msg-1"}]}
    assert resources.item(FILE_IDS[0])["status"] == "PROCESSING"
    assert resources.item(FILE_IDS[1])["status"] == "QUEUED"
    assert resources.item(FILE_IDS[2])["status"] == "PROCESSING"
    assert len(_executions(resources)) == 2


def test_mixed_batch(resources, sqs_event, lambda_context):
    ok = _body(resources, FILE_IDS[0])
    failing = _body(resources, FILE_IDS[1])
    existing = _body(resources, FILE_IDS[2])
    ok2 = _body(resources, FILE_IDS[3], version_id="", etag="etag-4")
    for b in (ok, failing, existing, ok2):
        _queued_record(resources, b)
    event = sqs_event(ok, {"placeholder": True}, failing, existing, ok2)
    event["Records"][1]["body"] = "not json at all"

    sfn = common_aws.client("stepfunctions")
    real = sfn.start_execution

    def start(**kwargs):
        file_id = json.loads(kwargs["input"])["file_id"]
        if file_id == FILE_IDS[1]:
            raise _client_error("ServiceUnavailable")
        if file_id == FILE_IDS[2]:
            raise _already_exists()
        return real(**kwargs)

    with mock.patch.object(sfn, "start_execution", side_effect=start):
        result = app.handler(event, lambda_context)

    assert result == {"batchItemFailures": [{"itemIdentifier": "msg-2"}]}
    assert resources.item(FILE_IDS[0])["status"] == "PROCESSING"
    assert resources.item(FILE_IDS[1])["status"] == "QUEUED"
    assert resources.item(FILE_IDS[2])["status"] == "QUEUED"
    assert resources.item(FILE_IDS[3])["status"] == "PROCESSING"
    assert {e["name"] for e in _executions(resources)} == {f"{FILE_IDS[0]}-v1", f"{FILE_IDS[3]}-etag-4"}


def test_empty_batch(resources, lambda_context):
    assert app.handler({"Records": []}, lambda_context) == {"batchItemFailures": []}

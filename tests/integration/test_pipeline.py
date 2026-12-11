"""Level 3: drive the handlers in pipeline order against moto (CONTRACT.md "Testing requirements").

moto does not execute Step Functions definitions, so `_run_state_machine` follows
statemachine/intake.asl.json by hand: Classify → Transform | Quarantine, applying
the same DynamoDB updates (and SNS publish) the ASL's service-integration states do.
"""

from __future__ import annotations

import json
from pathlib import Path

import boto3
import pytest

from common import keys

ASL = json.loads((Path(__file__).resolve().parents[2] / "statemachine" / "intake.asl.json").read_text())


def _update_like_asl(table: str, file_id: str, status: str, **fields) -> None:
    names = {"#s": "status"}
    values = {":s": status, ":u": "2026-12-10T12:00:01.000Z"}
    sets = ["#s = :s", "updated_at = :u"]
    for i, (k, v) in enumerate(fields.items()):
        names[f"#f{i}"] = k
        values[f":f{i}"] = v
        sets.append(f"#f{i} = :f{i}")
    boto3.resource("dynamodb").Table(table).update_item(
        Key={"file_id": file_id},
        UpdateExpression="SET " + ", ".join(sets),
        ExpressionAttributeNames=names,
        ExpressionAttributeValues=values,
    )


def _run_state_machine(state: dict, resources, ctx) -> str:
    from classify import app as classify
    from quarantine import app as quarantine
    from transform import app as transform

    assert ASL["StartAt"] == "Classify"
    result = classify.handler(dict(state), ctx)
    state["classification"] = {"valid": result["valid"], "format": result["format"], "reason": result["reason"]}
    if state["classification"]["valid"]:
        out = transform.handler(dict(state), ctx)
        _update_like_asl(
            resources.table,
            state["file_id"],
            "PROCESSED",
            format=state["classification"]["format"],
            output_key=out["output_key"],
            records=out["records"],
        )
        return "PROCESSED"
    out = quarantine.handler(dict(state), ctx)
    _update_like_asl(
        resources.table,
        state["file_id"],
        "QUARANTINED",
        format=state["classification"]["format"],
        quarantine_key=out["quarantine_key"],
        reason=state["classification"]["reason"],
    )
    boto3.client("sns").publish(
        TopicArn=resources.topic_arn,
        Subject="s3-file-intake: file quarantined",
        Message=json.dumps(
            {
                "event": "file.quarantined",
                "file_id": state["file_id"],
                "quarantine_key": out["quarantine_key"],
                "reason": state["classification"]["reason"],
            }
        ),
    )
    return "QUARANTINED"


def _intake(resources, s3_object_created_event, sqs_event, ctx, filename: str, body: str):
    from dispatch import app as dispatch
    from ingest import app as ingest
    from upload_url import app as upload_url

    resp = upload_url.handler(
        {
            "httpMethod": "POST",
            "path": "/uploads",
            "body": json.dumps({"filename": filename, "size": len(body.encode())}),
            "headers": {},
            "pathParameters": None,
            "queryStringParameters": None,
            "isBase64Encoded": False,
            "requestContext": {},
        },
        ctx,
    )
    assert resp["statusCode"] == 201
    created = json.loads(resp["body"])
    file_id, key = created["file_id"], created["key"]
    assert key == keys.incoming_key(file_id, filename)

    version = resources.put_incoming(key, body)
    size = len(body.encode())
    assert ingest.handler(s3_object_created_event(key, size, version_id=version), ctx)["status"] == "queued"
    assert resources.item(file_id)["status"] == "QUEUED"

    messages = resources.queued_messages()
    assert len(messages) == 1
    execution_input = messages[0]
    assert execution_input["file_id"] == file_id

    result = dispatch.handler(sqs_event(execution_input), ctx)
    assert result == {"batchItemFailures": []}
    assert resources.item(file_id)["status"] == "PROCESSING"
    return file_id, execution_input


@pytest.mark.parametrize("body", ["id,name\n1,alpha\n2,beta\n"])
def test_valid_csv_ends_processed(resources, s3_object_created_event, sqs_event, lambda_context, body):
    file_id, state = _intake(resources, s3_object_created_event, sqs_event, lambda_context, "people.csv", body)

    assert _run_state_machine(state, resources, lambda_context) == "PROCESSED"

    item = resources.item(file_id)
    assert item["status"] == "PROCESSED" and item["format"] == "csv" and int(item["records"]) == 2
    dt = item["output_key"].split("/")[2].removeprefix("dt=")
    assert item["output_key"] == keys.silver_key(file_id, "people.csv", "csv", dt)
    lines = resources.get_object(item["output_key"]).decode().splitlines()
    assert [json.loads(line) for line in lines] == [{"id": "1", "name": "alpha"}, {"id": "2", "name": "beta"}]

    from status import app as status

    resp = status.handler(
        {
            "httpMethod": "GET",
            "path": f"/files/{file_id}",
            "pathParameters": {"fileId": file_id},
            "headers": {},
            "body": None,
            "queryStringParameters": None,
        },
        lambda_context,
    )
    assert resp["statusCode"] == 200 and json.loads(resp["body"])["status"] == "PROCESSED"


def test_invalid_csv_ends_quarantined(resources, s3_object_created_event, sqs_event, lambda_context):
    file_id, state = _intake(resources, s3_object_created_event, sqs_event, lambda_context, "empty.csv", "id,name\n")

    assert _run_state_machine(state, resources, lambda_context) == "QUARANTINED"

    item = resources.item(file_id)
    assert item["status"] == "QUARANTINED" and item["reason"] == "invalid_csv"
    qkey = keys.quarantine_key(file_id, "empty.csv")
    assert item["quarantine_key"] == qkey
    tags = {
        t["Key"]: t["Value"] for t in boto3.client("s3").get_object_tagging(Bucket=resources.bucket, Key=qkey)["TagSet"]
    }
    assert tags == {"reason": "invalid_csv", "file-id": file_id}
    alerts = resources.published_messages()
    assert alerts and alerts[-1]["Message"]["event"] == "file.quarantined"

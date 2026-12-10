"""Shared pytest fixtures: a moto-mocked AWS account with the stack's resources.

Every test that touches AWS takes the `aws` fixture (directly or through
`resources`). Event builders return payloads shaped like the real Lambda events.
"""

from __future__ import annotations

import contextlib
import json
import os
import uuid
from dataclasses import dataclass
from typing import Any

import boto3
import pytest
from moto import mock_aws

from common import aws as common_aws

REGION = "us-east-1"
ACCOUNT = "123456789012"
BUCKET = "intake-bucket-test"
TABLE = "files-table-test"
QUEUE = "intake-queue-test"
TOPIC = "alerts-topic-test"
STATE_MACHINE = "intake-state-machine-test"


@pytest.fixture(autouse=True)
def _aws_env(monkeypatch):
    """Fake credentials and the stack's environment variables, for every test."""
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.setenv("AWS_REGION", REGION)
    monkeypatch.setenv("TABLE_NAME", TABLE)
    monkeypatch.setenv("BUCKET_NAME", BUCKET)
    monkeypatch.setenv("MAX_FILE_BYTES", "1024")
    monkeypatch.setenv("ALLOWED_EXTENSIONS", "csv,json,jsonl,txt")
    monkeypatch.setenv("STAGE", "test")
    common_aws.reset_clients()
    yield
    common_aws.reset_clients()


@pytest.fixture
def aws():
    with mock_aws():
        common_aws.reset_clients()
        yield
        common_aws.reset_clients()


@dataclass
class Resources:
    bucket: str
    table: str
    queue_url: str
    topic_arn: str
    topic_inbox_url: str  # SQS queue subscribed to the topic, to read published messages
    state_machine_arn: str

    def put_incoming(self, key: str, body: bytes | str, content_type: str = "text/plain") -> str:
        """Upload to the versioned bucket; returns the VersionId."""
        data = body.encode() if isinstance(body, str) else body
        resp = boto3.client("s3").put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=content_type)
        return resp["VersionId"]

    def get_object(self, key: str) -> bytes:
        return boto3.client("s3").get_object(Bucket=self.bucket, Key=key)["Body"].read()

    def queued_messages(self) -> list[dict[str, Any]]:
        """Bodies (parsed JSON) of messages waiting in the intake queue."""
        return _drain(self.queue_url)

    def published_messages(self) -> list[dict[str, Any]]:
        """SNS messages published to the alerts topic: {'Subject', 'Message'} (Message parsed if JSON)."""
        out = []
        for envelope in _drain(self.topic_inbox_url):
            msg = envelope.get("Message", "")
            with contextlib.suppress(TypeError, ValueError):
                msg = json.loads(msg)
            out.append({"Subject": envelope.get("Subject"), "Message": msg})
        return out

    def item(self, file_id: str) -> dict[str, Any] | None:
        return boto3.resource("dynamodb").Table(self.table).get_item(Key={"file_id": file_id}).get("Item")

    def put_item(self, item: dict[str, Any]) -> None:
        boto3.resource("dynamodb").Table(self.table).put_item(Item=item)


def _drain(queue_url: str) -> list[dict[str, Any]]:
    sqs = boto3.client("sqs")
    bodies = []
    while True:
        resp = sqs.receive_message(QueueUrl=queue_url, MaxNumberOfMessages=10, WaitTimeSeconds=0)
        msgs = resp.get("Messages", [])
        if not msgs:
            return bodies
        for m in msgs:
            bodies.append(json.loads(m["Body"]))
            sqs.delete_message(QueueUrl=queue_url, ReceiptHandle=m["ReceiptHandle"])


@pytest.fixture
def resources(aws, monkeypatch) -> Resources:
    """Bucket (versioned), table (with status-index), queue, topic and state machine."""
    s3 = boto3.client("s3")
    s3.create_bucket(Bucket=BUCKET)
    s3.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})

    boto3.client("dynamodb").create_table(
        TableName=TABLE,
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "file_id", "AttributeType": "S"},
            {"AttributeName": "status", "AttributeType": "S"},
            {"AttributeName": "updated_at", "AttributeType": "S"},
        ],
        KeySchema=[{"AttributeName": "file_id", "KeyType": "HASH"}],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "status-index",
                "KeySchema": [
                    {"AttributeName": "status", "KeyType": "HASH"},
                    {"AttributeName": "updated_at", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
    )

    sqs = boto3.client("sqs")
    queue_url = sqs.create_queue(QueueName=QUEUE)["QueueUrl"]
    inbox_url = sqs.create_queue(QueueName="topic-inbox-test")["QueueUrl"]
    inbox_arn = sqs.get_queue_attributes(QueueUrl=inbox_url, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]

    sns = boto3.client("sns")
    topic_arn = sns.create_topic(Name=TOPIC)["TopicArn"]
    sns.subscribe(TopicArn=topic_arn, Protocol="sqs", Endpoint=inbox_arn)

    sfn_arn = boto3.client("stepfunctions").create_state_machine(
        name=STATE_MACHINE,
        definition=json.dumps({"StartAt": "Done", "States": {"Done": {"Type": "Succeed"}}}),
        roleArn=f"arn:aws:iam::{ACCOUNT}:role/test-sfn-role",
    )["stateMachineArn"]

    monkeypatch.setenv("QUEUE_URL", queue_url)
    monkeypatch.setenv("TOPIC_ARN", topic_arn)
    monkeypatch.setenv("STATE_MACHINE_ARN", sfn_arn)
    return Resources(BUCKET, TABLE, queue_url, topic_arn, inbox_url, sfn_arn)


# ------------------------------------------------------------------ event builders


@pytest.fixture
def s3_object_created_event():
    """EventBridge 'Object Created' event from S3 (the IngestFunction trigger)."""

    def build(key: str, size: int, version_id: str | None = "v1", etag: str = "etag-1") -> dict[str, Any]:
        obj: dict[str, Any] = {"key": key, "size": size, "etag": etag, "sequencer": "0001"}
        if version_id is not None:
            obj["version-id"] = version_id
        return {
            "version": "0",
            "id": str(uuid.uuid4()),
            "detail-type": "Object Created",
            "source": "aws.s3",
            "account": ACCOUNT,
            "time": "2026-12-10T12:00:00Z",
            "region": REGION,
            "resources": [f"arn:aws:s3:::{BUCKET}"],
            "detail": {
                "version": "0",
                "bucket": {"name": BUCKET},
                "object": obj,
                "request-id": "req-1",
                "requester": ACCOUNT,
                "reason": "PutObject",
            },
        }

    return build


@pytest.fixture
def sqs_event():
    """SQS batch event (the DispatchFunction trigger). Pass the message bodies as dicts."""

    def build(*bodies: dict[str, Any]) -> dict[str, Any]:
        return {
            "Records": [
                {
                    "messageId": f"msg-{i}",
                    "receiptHandle": f"rh-{i}",
                    "body": json.dumps(b),
                    "attributes": {"ApproximateReceiveCount": "1"},
                    "messageAttributes": {},
                    "eventSource": "aws:sqs",
                    "eventSourceARN": f"arn:aws:sqs:{REGION}:{ACCOUNT}:{QUEUE}",
                    "awsRegion": REGION,
                }
                for i, b in enumerate(bodies)
            ]
        }

    return build


@pytest.fixture
def api_event():
    """API Gateway REST (Lambda proxy) event."""

    def build(
        method: str, path: str, body: Any = None, path_parameters: dict[str, str] | None = None
    ) -> dict[str, Any]:
        return {
            "resource": path,
            "path": path,
            "httpMethod": method,
            "headers": {"Content-Type": "application/json"},
            "pathParameters": path_parameters,
            "queryStringParameters": None,
            "body": None if body is None else (body if isinstance(body, str) else json.dumps(body)),
            "isBase64Encoded": False,
            "requestContext": {"stage": "test", "requestId": "api-req-1"},
        }

    return build


@pytest.fixture
def sfn_status_event():
    """EventBridge 'Step Functions Execution Status Change' event (the FailureFunction trigger)."""

    def build(
        status: str,
        execution_input: dict[str, Any] | str | None,
        error: str | None = "States.TaskFailed",
        cause: str | None = "boom",
        state_machine_arn: str | None = None,
    ) -> dict[str, Any]:
        default_sm = f"arn:aws:states:{REGION}:{ACCOUNT}:stateMachine:{STATE_MACHINE}"
        sm = state_machine_arn or os.environ.get("STATE_MACHINE_ARN", default_sm)
        return {
            "version": "0",
            "id": str(uuid.uuid4()),
            "detail-type": "Step Functions Execution Status Change",
            "source": "aws.states",
            "account": ACCOUNT,
            "time": "2026-12-10T12:05:00Z",
            "region": REGION,
            "resources": [f"{sm.replace(':stateMachine:', ':execution:')}:exec-1"],
            "detail": {
                "executionArn": f"{sm.replace(':stateMachine:', ':execution:')}:exec-1",
                "stateMachineArn": sm,
                "name": "exec-1",
                "status": status,
                "startDate": 1765368000000,
                "stopDate": 1765368300000,
                "input": execution_input
                if isinstance(execution_input, str) or execution_input is None
                else json.dumps(execution_input),
                "output": None,
                "error": error,
                "cause": cause,
            },
        }

    return build


@pytest.fixture
def lambda_context():
    class Ctx:
        function_name = "test-fn"
        aws_request_id = "ctx-req-1"
        memory_limit_in_mb = 256

        @staticmethod
        def get_remaining_time_in_millis() -> int:
            return 30_000

    return Ctx()

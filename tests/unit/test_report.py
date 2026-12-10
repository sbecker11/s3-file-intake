"""Tests for ReportFunction (daily summary), written from CONTRACT.md "report"."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import boto3

from common import keys, records
from report import app

SUBJECT = "s3-file-intake daily report"


def _iso(dt: datetime) -> str:
    """Same shape as records.now_iso()."""
    return dt.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _parse(iso: str) -> datetime:
    return datetime.fromisoformat(iso.replace("Z", "+00:00"))


def _seed(resources, status: str, age: timedelta, **extra) -> str:
    fid = keys.new_file_id()
    resources.put_item({"file_id": fid, "status": status, "updated_at": _iso(datetime.now(UTC) - age), **extra})
    return fid


def _zeros() -> dict[str, int]:
    return dict.fromkeys(records.STATUSES, 0)


def test_counts_only_records_updated_in_last_24h(resources, lambda_context):
    recent = timedelta(hours=1)
    for _ in range(3):
        _seed(resources, records.PROCESSED, recent)
    _seed(resources, records.QUARANTINED, recent)
    _seed(resources, records.FAILED, timedelta(hours=23, minutes=50))
    _seed(resources, records.QUEUED, timedelta(minutes=5))
    # older than 24 h: excluded
    _seed(resources, records.PROCESSED, timedelta(hours=25))
    _seed(resources, records.FAILED, timedelta(days=3))
    _seed(resources, records.RECEIVED, timedelta(hours=24, minutes=10))

    result = app.handler({}, lambda_context)

    expected = {**_zeros(), "PROCESSED": 3, "QUARANTINED": 1, "FAILED": 1, "QUEUED": 1}
    assert result["counts"] == expected
    assert result["total"] == 6
    assert result["event"] == "daily.report"


def test_since_until_span_24_hours(resources, lambda_context):
    before = datetime.now(UTC)
    result = app.handler({}, lambda_context)
    after = datetime.now(UTC)

    since, until = _parse(result["since"]), _parse(result["until"])
    assert before - timedelta(seconds=1) <= until <= after + timedelta(seconds=1)
    assert abs((until - since) - timedelta(hours=24)) < timedelta(seconds=1)


def test_publishes_documented_subject_and_message_and_returns_it(resources, lambda_context):
    _seed(resources, records.PROCESSED, timedelta(hours=2))

    result = app.handler({}, lambda_context)

    published = resources.published_messages()
    assert len(published) == 1
    assert published[0]["Subject"] == SUBJECT
    message = published[0]["Message"]
    assert isinstance(message, dict)
    assert set(message) == {"event", "since", "until", "counts", "total"}
    assert message == result
    assert message["event"] == "daily.report"
    assert message["counts"]["PROCESSED"] == 1 and message["total"] == 1


def test_empty_table_reports_all_zeros(resources, lambda_context):
    result = app.handler({}, lambda_context)

    assert result["counts"] == _zeros()
    assert result["total"] == 0
    published = resources.published_messages()
    assert len(published) == 1 and published[0]["Message"] == result


def test_paginates_status_index_query(resources, lambda_context):
    """Items large enough that one status needs several 1 MB query pages."""
    pad = "x" * 350_000
    for _ in range(5):
        _seed(resources, records.PROCESSED, timedelta(hours=1), pad=pad)
    _seed(resources, records.PROCESSED, timedelta(hours=30), pad=pad)

    # precondition: a single query really returns a LastEvaluatedKey
    since = _iso(datetime.now(UTC) - timedelta(hours=24))
    first_page = (
        boto3.resource("dynamodb")
        .Table(resources.table)
        .query(
            IndexName=records.STATUS_INDEX,
            KeyConditionExpression="#s = :s AND updated_at >= :since",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":s": records.PROCESSED, ":since": since},
        )
    )
    assert "LastEvaluatedKey" in first_page and first_page["Count"] < 5

    result = app.handler({}, lambda_context)

    assert result["counts"]["PROCESSED"] == 5
    assert result["total"] == 5

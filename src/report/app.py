"""Daily report: count records per status updated in the last 24 h and publish to SNS. See CONTRACT.md."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from common import aws, config, records

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

SUBJECT = "s3-file-intake daily report"
WINDOW = timedelta(hours=24)


def _iso(moment: datetime) -> str:
    """Same format as records.now_iso(): milliseconds and a trailing 'Z'."""
    return moment.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _count(table: Any, status: str, since: str) -> int:
    """Count items in status-index with this status and updated_at >= since, following pagination."""
    kwargs: dict[str, Any] = {
        "IndexName": records.STATUS_INDEX,
        "KeyConditionExpression": "#s = :s AND updated_at >= :since",
        "ExpressionAttributeNames": {"#s": "status"},
        "ExpressionAttributeValues": {":s": status, ":since": since},
        "Select": "COUNT",
    }
    total = 0
    while True:
        resp = table.query(**kwargs)
        total += int(resp.get("Count", len(resp.get("Items", []))))
        last = resp.get("LastEvaluatedKey")
        if not last:
            return total
        kwargs["ExclusiveStartKey"] = last


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Build the daily summary, publish it to TOPIC_ARN and return it."""
    now = datetime.now(UTC)
    since, until = _iso(now - WINDOW), _iso(now)
    table = aws.table(config.table_name())

    counts = {status: _count(table, status, since) for status in records.STATUSES}
    report = {
        "event": "daily.report",
        "since": since,
        "until": until,
        "counts": counts,
        "total": sum(counts.values()),
    }
    aws.client("sns").publish(TopicArn=config.topic_arn(), Subject=SUBJECT, Message=json.dumps(report))
    logger.info("report_published", extra={"since": since, "until": until, "total": report["total"]})
    return report

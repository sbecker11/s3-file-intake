"""Pipeline quality from the DynamoDB status-index: files per day by status, quarantine reasons."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

from boto3.dynamodb.conditions import Key

STATUSES = ("RECEIVED", "QUEUED", "PROCESSING", "PROCESSED", "QUARANTINED", "FAILED")


def collect(table: Any, days: int = 30, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    since = (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    by_day: dict[str, Counter] = defaultdict(Counter)
    reasons: Counter = Counter()
    totals: Counter = Counter()
    for status in STATUSES:
        kwargs: dict[str, Any] = {
            "IndexName": "status-index",
            "KeyConditionExpression": Key("status").eq(status) & Key("updated_at").gte(since),
        }
        while True:
            page = table.query(**kwargs)
            for item in page.get("Items", []):
                by_day[item["updated_at"][:10]][status] += 1
                totals[status] += 1
                if status == "QUARANTINED":
                    reasons[item.get("reason") or "unknown"] += 1
            if "LastEvaluatedKey" not in page:
                break
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    terminal = totals["PROCESSED"] + totals["QUARANTINED"] + totals["FAILED"]
    return {
        "since": since,
        "days": [{"day": d, **{s: by_day[d][s] for s in STATUSES}} for d in sorted(by_day)],
        "totals": {s: totals[s] for s in STATUSES},
        "reasons": dict(reasons.most_common()),
        "success_rate": round(totals["PROCESSED"] / terminal, 4) if terminal else None,
    }

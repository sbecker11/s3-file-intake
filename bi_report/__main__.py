"""Build the static BI report from the gold tables and the pipeline's DynamoDB records.

    python -m bi_report [--stack s3-file-intake-dev] [--region us-west-2] [--days 30] [--out site]

Writes <out>/index.html and <out>/data.json. Needs AWS credentials (Athena, Glue, S3 results, DynamoDB).
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import boto3

from bi_report import athena, quality, render

QUERIES = {
    "encounters_by_month": """
        select cast(month_start as varchar) as month_start, sum(encounters) as encounters, sum(patients) as patients
        from encounters_monthly
        where month_start >= date_add('month', -24, current_date)
        group by month_start order by month_start""",
    "claims_by_payer": """
        select payer_name, sum(encounters) as encounters, round(sum(total_claim_cost), 0) as total_claim_cost,
               round(sum(payer_coverage), 0) as payer_coverage
        from claims_by_payer_month group by payer_name order by 3 desc limit 10""",
    "top_conditions": """
        select condition_rank, code, description, patients, active_patients
        from top_conditions order by condition_rank limit 15""",
}


def stack_outputs(cfn: Any, stack: str) -> dict[str, str]:
    outputs = cfn.describe_stacks(StackName=stack)["Stacks"][0].get("Outputs", [])
    return {o["OutputKey"]: o["OutputValue"] for o in outputs}


def build(
    stack: str,
    outputs: dict[str, str],
    athena_client: Any,
    table: Any,
    days: int,
    now: datetime | None = None,
    sleep=None,
) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    db, wg = outputs["GlueDatabaseName"], outputs["AthenaWorkGroupName"]
    kwargs = {"sleep": sleep} if sleep else {}
    data: dict[str, Any] = {
        name: athena.run_query(athena_client, sql, db, wg, **kwargs) for name, sql in QUERIES.items()
    }
    data.update(
        stack=stack,
        days=days,
        generated_at=now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        quality=quality.collect(table, days, now),
    )
    return data


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--stack", default="s3-file-intake-dev")
    ap.add_argument("--region", default="us-west-2")
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--out", type=Path, default=Path("site"))
    args = ap.parse_args(argv)
    session = boto3.Session(region_name=args.region)
    outputs = stack_outputs(session.client("cloudformation"), args.stack)
    table = session.resource("dynamodb").Table(outputs["TableName"])
    data = build(args.stack, outputs, session.client("athena"), table, args.days)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "data.json").write_text(json.dumps(data, indent=2, default=str))
    (args.out / "index.html").write_text(render.render(data))
    print(f"Wrote {args.out / 'index.html'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

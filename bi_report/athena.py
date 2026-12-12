"""Run an Athena query and return rows as dicts of strings."""

from __future__ import annotations

import time
from typing import Any


class QueryFailed(RuntimeError):
    pass


def run_query(
    client: Any, sql: str, database: str, workgroup: str, poll: float = 1.0, timeout: float = 300, sleep=time.sleep
) -> list[dict[str, str | None]]:
    qid = client.start_query_execution(
        QueryString=sql, QueryExecutionContext={"Database": database}, WorkGroup=workgroup
    )["QueryExecutionId"]
    waited = 0.0
    while True:
        status = client.get_query_execution(QueryExecutionId=qid)["QueryExecution"]["Status"]
        state = status["State"]
        if state == "SUCCEEDED":
            break
        if state in ("FAILED", "CANCELLED"):
            raise QueryFailed(f"{state}: {status.get('StateChangeReason', '')}")
        if waited >= timeout:
            raise QueryFailed(f"timed out after {timeout}s")
        sleep(poll)
        waited += poll

    rows: list[dict[str, str | None]] = []
    header: list[str] | None = None
    kwargs: dict[str, Any] = {"QueryExecutionId": qid}
    while True:
        page = client.get_query_results(**kwargs)
        for row in page["ResultSet"]["Rows"]:
            values = [d.get("VarCharValue") for d in row["Data"]]
            if header is None:
                header = [v or "" for v in values]
                continue
            rows.append(dict(zip(header, values, strict=False)))
        if not page.get("NextToken"):
            return rows
        kwargs["NextToken"] = page["NextToken"]

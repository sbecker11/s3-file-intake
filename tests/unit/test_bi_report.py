"""Unit tests for bi_report/ (Athena runner, DynamoDB quality, charts, HTML render, CLI)."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import boto3
import pytest
from bi_report import __main__ as cli
from bi_report import athena, charts, quality, render

NOW = datetime(2026, 12, 11, 20, 0, tzinfo=UTC)


class FakeAthena:
    """Answers each query from `results` (keyed by a substring of the SQL), paging two rows at a time."""

    def __init__(self, results, states=("RUNNING", "SUCCEEDED")):
        self.results, self.states, self.started = results, list(states), []

    def start_query_execution(self, QueryString, QueryExecutionContext, WorkGroup):
        self.started.append((QueryString, QueryExecutionContext["Database"], WorkGroup))
        return {"QueryExecutionId": str(len(self.started) - 1)}

    def get_query_execution(self, QueryExecutionId):
        state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        return {"QueryExecution": {"Status": {"State": state, "StateChangeReason": "boom"}}}

    def _rows(self, qid):
        sql = self.started[int(qid)][0]
        rows = next(v for k, v in self.results.items() if k in sql)
        header = list(rows[0]) if rows else ["x"]
        return [header] + [[r[h] for h in header] for r in rows]

    def get_query_results(self, QueryExecutionId, NextToken=None):
        all_rows = self._rows(QueryExecutionId)
        start = int(NextToken or 0)
        chunk = all_rows[start : start + 2]
        page = {
            "ResultSet": {"Rows": [{"Data": [{} if v is None else {"VarCharValue": str(v)} for v in r]} for r in chunk]}
        }
        if start + 2 < len(all_rows):
            page["NextToken"] = str(start + 2)
        return page


RESULTS = {
    "encounters_monthly": [
        {"month_start": "2026-10-01", "encounters": "40"},
        {"month_start": "2026-11-01", "encounters": "55"},
        {"month_start": "2026-12-01", "encounters": "12"},
    ],
    "claims_by_payer_month": [
        {"payer_name": "Medicare", "encounters": "50", "total_claim_cost": "120000", "payer_coverage": "90000"},
        {"payer_name": "NO_INSURANCE <x>", "encounters": "5", "total_claim_cost": "900", "payer_coverage": "0"},
    ],
    "top_conditions": [
        {
            "condition_rank": "1",
            "code": "444814009",
            "description": "Viral sinusitis (disorder)",
            "patients": "61",
            "active_patients": "2",
        }
    ],
}


def test_run_query_polls_and_pages():
    fake = FakeAthena(RESULTS)
    rows = athena.run_query(fake, "select * from encounters_monthly", "db", "wg", sleep=lambda _: None)
    assert rows == RESULTS["encounters_monthly"]
    assert fake.started[0][1:] == ("db", "wg")


def test_run_query_null_values_and_failures():
    fake = FakeAthena({"t": [{"a": None, "b": "1"}]})
    assert athena.run_query(fake, "t", "db", "wg", sleep=lambda _: None) == [{"a": None, "b": "1"}]
    with pytest.raises(athena.QueryFailed, match="FAILED: boom"):
        athena.run_query(FakeAthena(RESULTS, states=("FAILED",)), "x top_conditions", "d", "w")
    with pytest.raises(athena.QueryFailed, match="timed out"):
        athena.run_query(
            FakeAthena(RESULTS, states=("RUNNING",)),
            "top_conditions",
            "d",
            "w",
            poll=1,
            timeout=2,
            sleep=lambda _: None,
        )


def _items(resources):
    t = boto3.resource("dynamodb").Table(resources.table)
    rows = [
        ("a", "PROCESSED", "2026-12-10T10:00:00.000Z", None),
        ("b", "PROCESSED", "2026-12-11T09:00:00.000Z", None),
        ("c", "QUARANTINED", "2026-12-11T09:30:00.000Z", "not_utf8"),
        ("d", "QUARANTINED", "2026-12-11T09:40:00.000Z", None),
        ("e", "FAILED", "2026-12-09T01:00:00.000Z", None),
        ("old", "PROCESSED", "2026-10-01T00:00:00.000Z", None),
    ]
    for fid, status, at, reason in rows:
        item = {"file_id": fid, "status": status, "updated_at": at}
        if reason:
            item["reason"] = reason
        t.put_item(Item=item)
    return t


def test_quality_counts_window_days_and_reasons(resources):
    q = quality.collect(_items(resources), days=30, now=NOW)
    assert q["totals"]["PROCESSED"] == 2 and q["totals"]["QUARANTINED"] == 2 and q["totals"]["FAILED"] == 1
    assert q["reasons"] == {"not_utf8": 1, "unknown": 1}
    assert [d["day"] for d in q["days"]] == ["2026-12-09", "2026-12-10", "2026-12-11"]
    assert q["days"][-1]["QUARANTINED"] == 2 and q["success_rate"] == 0.4


def test_quality_empty_table(resources):
    q = quality.collect(boto3.resource("dynamodb").Table(resources.table), now=NOW)
    assert q["success_rate"] is None and q["days"] == [] and q["reasons"] == {}


def test_quality_paginates():
    class Paged:
        def __init__(self):
            self.calls = 0

        def query(self, **kw):
            self.calls += 1
            if "ExclusiveStartKey" in kw:
                return {"Items": [{"updated_at": "2026-12-11T00:00:00Z"}]}
            return {"Items": [{"updated_at": "2026-12-11T00:00:00Z"}], "LastEvaluatedKey": {"k": 1}}

    q = quality.collect(Paged(), now=NOW)
    assert q["totals"]["PROCESSED"] == 2


def test_charts_escape_and_handle_edges():
    svg = charts.hbar(["<b>A very long payer name that will be shortened</b>", "B"], [1500.0, 0.5], "T", " USD")
    assert "<b>" not in svg and "&lt;b&gt;" in svg and "…" in svg and "1,500 USD" in svg
    assert "no data" in charts.hbar([], [], "Empty") and "no data" in charts.line([], [], "Empty")
    one = charts.line(["2026-12"], [3.0], "One point")
    assert one.count("<circle") == 1
    assert charts._fmt(2_500_000) == "2.5M" and charts._fmt(25_000) == "25k" and charts._fmt(0.25) == "0.25"
    assert charts._nice_max(0) == 1 and charts._nice_max(73) == 100 and charts._nice_max(120) == 200
    assert charts._nice_max(10) == 10


def test_build_and_render(resources):
    outputs = {"GlueDatabaseName": "s3_file_intake_dev", "AthenaWorkGroupName": "wg"}
    fake = FakeAthena(RESULTS)
    data = cli.build("stack-x", outputs, fake, _items(resources), 30, now=NOW, sleep=lambda _: None)
    assert {q[1] for q in fake.started} == {"s3_file_intake_dev"}
    page = render.render(data)
    assert page.startswith("<!DOCTYPE html>") and "Synthea claims analytics" in page
    assert "Viral sinusitis" in page and "NO_INSURANCE &lt;x&gt;" in page and "<x>" not in page
    assert "40.0%" in page and "107" in page  # success rate tile; encounter total
    assert page.count("<svg") == 5 and page.count("Table view") == 5
    assert "encounters, last 24 months" in page
    assert "sum(patients)" not in cli.QUERIES["encounters_by_month"]  # distinct patients cannot be summed
    json.dumps(data)


def test_render_with_no_data():
    empty = {
        "stack": "s",
        "days": 30,
        "generated_at": "2026-12-11T00:00:00Z",
        "encounters_by_month": [],
        "claims_by_payer": [],
        "top_conditions": [],
        "quality": {"totals": dict.fromkeys(quality.STATUSES, 0), "reasons": {}, "days": [], "success_rate": None},
    }
    page = render.render(empty)
    assert "no data yet" in page and "—" in page
    assert render._num("x") == 0.0


def test_main_writes_site(resources, monkeypatch, tmp_path):
    outputs = {"GlueDatabaseName": "db", "AthenaWorkGroupName": "wg", "TableName": resources.table}
    monkeypatch.setattr(cli, "stack_outputs", lambda cfn, stack: outputs)
    real_session = boto3.Session

    class Session:
        def __init__(self, region_name):
            self._s = real_session(region_name=region_name)

        def client(self, name):
            return FakeAthena(RESULTS) if name == "athena" else self._s.client(name)

        def resource(self, name):
            return self._s.resource(name)

    monkeypatch.setattr(cli.boto3, "Session", Session)
    monkeypatch.setattr(athena.time, "sleep", lambda _: None)
    assert cli.main(["--out", str(tmp_path / "site"), "--region", "us-east-1"]) == 0
    assert (tmp_path / "site" / "index.html").read_text().startswith("<!DOCTYPE html>")
    assert json.loads((tmp_path / "site" / "data.json").read_text())["stack"] == "s3-file-intake-dev"


def test_stack_outputs():
    class Cfn:
        def describe_stacks(self, StackName):
            return {"Stacks": [{"Outputs": [{"OutputKey": "A", "OutputValue": "1"}]}]}

    assert cli.stack_outputs(Cfn(), "s") == {"A": "1"}

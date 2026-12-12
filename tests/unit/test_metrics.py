"""EMF custom metrics: format, and where the handlers emit them."""

from __future__ import annotations

import json

from common import metrics


def _emf(capsys):
    """Parse every EMF line printed so far."""
    out = capsys.readouterr().out
    return [json.loads(line) for line in out.splitlines() if line.startswith('{"_aws"')]


def test_emit_format(capsys, monkeypatch):
    monkeypatch.setenv("STAGE", "prod")
    doc = metrics.emit("RecordsWritten", 42, Table="patients")
    [line] = _emf(capsys)
    assert line == doc
    meta = line["_aws"]["CloudWatchMetrics"][0]
    assert meta["Namespace"] == "S3FileIntake"
    assert meta["Dimensions"] == [["Stage", "Table"]]
    assert meta["Metrics"] == [{"Name": "RecordsWritten", "Unit": "Count"}]
    assert line["RecordsWritten"] == 42 and line["Stage"] == "prod" and line["Table"] == "patients"
    assert isinstance(line["_aws"]["Timestamp"], int)


def test_emit_defaults_stage_and_stringifies_dimensions(capsys, monkeypatch):
    monkeypatch.delenv("STAGE", raising=False)
    metrics.emit("X", 1.5, unit="Seconds", Part=3)
    [line] = _emf(capsys)
    assert line["Stage"] == "dev" and line["Part"] == "3"
    assert line["_aws"]["CloudWatchMetrics"][0]["Metrics"][0]["Unit"] == "Seconds"


def test_transform_emits_records_and_outcome(resources, lambda_context, capsys):
    from tests.unit.test_transform import _state

    from transform import app

    name = "patients__r1__part001.csv"
    app.handler(_state(resources, name, "Id,NAME\n1,a\n2,b\n", "csv"), lambda_context)
    by_name = {next(iter(m["_aws"]["CloudWatchMetrics"][0]["Metrics"]))["Name"]: m for m in _emf(capsys)}
    assert by_name["RecordsWritten"]["RecordsWritten"] == 2 and by_name["RecordsWritten"]["Table"] == "patients"
    assert by_name["FilesByOutcome"]["Outcome"] == "PROCESSED"


def test_quarantine_emits_reason_and_outcome(resources, lambda_context, capsys):
    from tests.unit.test_quarantine import _state

    from quarantine import app

    app.handler(_state(resources, "data.csv", "a,b\n1\n", "invalid_csv"), lambda_context)
    lines = _emf(capsys)
    assert {(m.get("Reason"), m.get("Outcome")) for m in lines} == {("invalid_csv", None), (None, "QUARANTINED")}


def test_failure_emits_failed_outcome_once_per_failed_execution(resources, sfn_status_event, lambda_context, capsys):
    from tests.unit.test_failure import _input, _seed

    from failure import app

    fid = _seed(resources)  # not yet terminal: the function marks it FAILED
    app.handler(sfn_status_event("FAILED", _input(fid), error="E", cause="c"), lambda_context)
    assert [m["Outcome"] for m in _emf(capsys)] == ["FAILED"]
    # already FAILED (the usual case: MarkFailed ran inside the state machine) still counts the failure
    app.handler(sfn_status_event("FAILED", _input(fid), error="E", cause="c"), lambda_context)
    assert [m["Outcome"] for m in _emf(capsys)] == ["FAILED"]


def test_failure_does_not_count_processed_or_quarantined(resources, sfn_status_event, lambda_context, capsys):
    from tests.unit.test_failure import _input, _seed

    from common import records
    from failure import app

    for status in (records.PROCESSED, records.QUARANTINED):
        fid = _seed(resources)
        records.set_status(fid, status)
        app.handler(sfn_status_event("FAILED", _input(fid), error="E", cause="c"), lambda_context)
        assert _emf(capsys) == []

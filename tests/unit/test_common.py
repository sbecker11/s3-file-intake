"""Tests for the shared helpers in src/common."""

from __future__ import annotations

from decimal import Decimal

import pytest

from common import config, keys, records


def test_keys_round_trip():
    fid = keys.new_file_id()
    key = keys.incoming_key(fid, "../My Report (final).CSV")
    assert key == f"incoming/{fid}/My_Report_final_.CSV"
    assert keys.parse_incoming_key(key) == (fid, "My_Report_final_.CSV")
    assert keys.extension("My_Report_final_.CSV") == "csv"
    assert keys.silver_key(fid, "data.csv", "csv", "2026-12-11") == f"silver/_other/dt=2026-12-11/{fid}.jsonl"
    assert keys.silver_key(fid, "notes.txt", "txt", "2026-12-11") == f"silver/_other/dt=2026-12-11/{fid}.txt"
    assert (
        keys.silver_key(fid, "patients__r-1__part001.csv", "csv", "2026-12-11")
        == f"silver/patients/dt=2026-12-11/{fid}.jsonl"
    )
    assert keys.quarantine_key(fid, "bad.exe") == f"quarantine/{fid}/bad.exe"


def test_parse_incoming_key_without_file_id():
    assert keys.parse_incoming_key("incoming/data.csv") == (None, "data.csv")
    with pytest.raises(ValueError):
        keys.parse_incoming_key("processed/x/data.csv")


def test_safe_filename_never_empty():
    assert keys.safe_filename("...") == "upload"
    assert keys.extension("noext") == ""


def test_config_allowed_extensions(monkeypatch):
    monkeypatch.setenv("ALLOWED_EXTENSIONS", " CSV, .json ,")
    assert config.allowed_extensions() == ("csv", "json")
    monkeypatch.delenv("ALLOWED_EXTENSIONS")
    assert config.allowed_extensions() == config.DEFAULT_ALLOWED_EXTENSIONS


def test_records_put_new_is_idempotent_per_version(resources):
    fid = keys.new_file_id()
    item = {"file_id": fid, "status": records.RECEIVED, "version_id": "v1", "updated_at": records.now_iso()}
    assert records.put_new(item) is True
    assert records.put_new(item) is False
    assert records.put_new({**item, "version_id": "v2"}) is True


def test_records_set_status_and_to_json(resources):
    fid = keys.new_file_id()
    records.put_new(
        {"file_id": fid, "status": records.RECEIVED, "version_id": "", "size": 5, "updated_at": records.now_iso()}
    )
    records.set_status(fid, records.QUEUED, execution_arn="arn:x")
    item = records.get(fid)
    assert item["status"] == records.QUEUED and item["execution_arn"] == "arn:x"
    assert records.to_json({"a": Decimal("5"), "b": Decimal("1.5"), "c": "x"}) == {"a": 5, "b": 1.5, "c": "x"}
    with pytest.raises(ValueError):
        records.set_status(fid, "NOPE")


def test_set_status_expected_blocks_backward_moves(resources):
    """Added after review: an `expected` guard makes status changes forward-only."""
    fid = keys.new_file_id()
    records.put_new({"file_id": fid, "status": records.PROCESSED, "version_id": "", "updated_at": records.now_iso()})
    assert records.set_status(fid, records.QUEUED, expected=(records.RECEIVED,)) is False
    assert records.get(fid)["status"] == records.PROCESSED
    assert records.set_status(fid, records.FAILED, expected=(records.PROCESSED,)) is True


def test_table_from_filename_matches_generator():
    from generator import naming

    names = [
        "patients__r1__part001.csv",
        "fhir_bundles__20261211-s42__part107.json",
        "data.csv",
        "Bad__r1__part001.csv",
        "a__b.csv",
        "x__r1__p1.csv",
        "claims__r1__part001",
    ]
    for name in names:
        assert keys.table_from_filename(name) == naming.table_from_filename(name), name
    assert keys.table_from_filename("patients__r1__part001.csv") == "patients"
    assert keys.table_from_filename("data.csv") is None

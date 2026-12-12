"""Tests for scripts/check_silver_schema.py and scripts/gen_glue_tables.py."""

from __future__ import annotations

import importlib.util
import json
import time
from pathlib import Path

import boto3
import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def check(tmp_path, monkeypatch):
    mod = _load("check_silver_schema")
    schema = tmp_path / "silver_tables.json"
    schema.write_text(
        json.dumps(
            {
                "_comment": "c",
                "tables": {"patients": ["id", "birthdate"], "claims": ["id", "patient_id"], "devices": ["start"]},
            }
        )
    )
    monkeypatch.setattr(mod, "SCHEMA", schema)
    return mod


def _put(resources, key, rows):
    boto3.client("s3").put_object(
        Bucket=resources.bucket, Key=key, Body="".join(json.dumps(r) + "\n" for r in rows).encode()
    )


def test_compare_ok_differs_and_no_data(resources, check, capsys):
    _put(resources, "silver/patients/dt=2026-12-10/old.jsonl", [{"x": 1}])
    time.sleep(1.1)
    _put(resources, "silver/patients/dt=2026-12-11/new.jsonl", [{"Id": "1", "BIRTHDATE": "2000-01-01"}])
    _put(resources, "silver/claims/dt=2026-12-11/a.jsonl", [{"id": "1", "patientid": "p"}])
    s3 = boto3.client("s3")
    assert check.main([resources.bucket], s3=s3) == 1
    out = capsys.readouterr().out
    assert "ok       patients" in out and "no_data  devices" in out
    assert "missing=['patient_id'] extra=['patientid']" in out

    assert check.main([resources.bucket, "--write"], s3=s3) == 0
    tables = json.loads(check.SCHEMA.read_text())["tables"]
    assert tables["claims"] == ["id", "patientid"] and tables["devices"] == ["start"]
    assert check.main([resources.bucket], s3=s3) == 0


def test_usage(check):
    assert check.main([]) == 2


def test_gen_glue_tables_check_detects_drift(tmp_path, monkeypatch):
    gen = _load("gen_glue_tables")
    template = tmp_path / "template.yaml"
    template.write_text("Resources:\n" + gen.BEGIN + gen.END + "Outputs: {}\n")
    schema = tmp_path / "s.json"
    schema.write_text(json.dumps({"tables": {"claims_transactions": ["id", "amount"]}}))
    monkeypatch.setattr(gen, "TEMPLATE", template)
    monkeypatch.setattr(gen, "SCHEMA", schema)
    assert gen.main(["--check"]) == 1
    assert gen.main([]) == 0
    assert gen.main(["--check"]) == 0
    text = template.read_text()
    assert "SilverClaimsTransactionsTable:" in text and "- {Name: amount, Type: string}" in text
    assert gen.logical_id("fhir_bundles") == "SilverFhirBundlesTable"

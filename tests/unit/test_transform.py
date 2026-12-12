"""Unit tests for TransformFunction, written from CONTRACT.md ("transform" and Level 2)."""

from __future__ import annotations

import json

import boto3
import pytest

from common import keys
from transform import app

FILE_ID = "3d4e5f60-2222-4333-8444-555566667777"
NDJSON = "application/x-ndjson"
DT = "2026-12-11"
OTHER = f"silver/_other/dt={DT}/{FILE_ID}"


@pytest.fixture(autouse=True)
def _fixed_date(monkeypatch):
    monkeypatch.setattr(app, "today", lambda: DT)


def _state(resources, filename, body, fmt, *, version_id=None):
    """Upload the source and build the Transform task input (execution input + valid classification)."""
    data = body.encode() if isinstance(body, str) else body
    key = f"incoming/{FILE_ID}/{filename}"
    uploaded_version = resources.put_incoming(key, data)
    return {
        "file_id": FILE_ID,
        "bucket": resources.bucket,
        "key": key,
        "filename": filename,
        "version_id": uploaded_version if version_id is None else version_id,
        "size": len(data),
        "etag": "etag-1",
        "classification": {"valid": True, "format": fmt, "reason": None},
    }


def _head(resources, key):
    return boto3.client("s3").head_object(Bucket=resources.bucket, Key=key)


def _lines(resources, key):
    text = resources.get_object(key).decode("utf-8")
    lines = text.rstrip("\n").split("\n")
    assert all(line.strip() for line in lines), "output must not contain blank lines"
    return lines


def _assert_output_object(resources, state, output_key, content_type):
    head = _head(resources, output_key)
    assert head["ContentType"].split(";")[0].strip() == content_type
    assert head["Metadata"] == {
        "source-key": state["key"],
        "source-version": state["version_id"],
        "file-id": FILE_ID,
    }


def test_csv_one_object_per_row_keyed_by_header(resources, lambda_context):
    state = _state(resources, "people.csv", 'name,age,city\nann,30,"Lehi, UT"\nbob,40,Provo\n', "csv")

    result = app.handler(state, lambda_context)

    expected_key = f"{OTHER}.jsonl"
    assert expected_key == keys.silver_key(FILE_ID, "people.csv", "csv", DT)
    assert result == {"output_key": expected_key, "records": 2}
    rows = [json.loads(line) for line in _lines(resources, expected_key)]
    assert rows == [
        {"name": "ann", "age": "30", "city": "Lehi, UT"},
        {"name": "bob", "age": "40", "city": "Provo"},
    ]
    _assert_output_object(resources, state, expected_key, NDJSON)


def test_json_object_is_one_line(resources, lambda_context):
    state = _state(resources, "one.json", '{\n  "a": 1,\n  "b": {"c": [1, 2]}\n}\n', "json")

    result = app.handler(state, lambda_context)

    expected_key = f"{OTHER}.jsonl"
    assert result == {"output_key": expected_key, "records": 1}
    assert [json.loads(line) for line in _lines(resources, expected_key)] == [{"a": 1, "b": {"c": [1, 2]}}]
    _assert_output_object(resources, state, expected_key, NDJSON)


def test_json_array_is_one_line_per_element(resources, lambda_context):
    elements = [{"id": 1}, {"id": 2, "tags": ["x"]}, {"id": 3}]
    state = _state(resources, "many.json", json.dumps(elements, indent=2), "json")

    result = app.handler(state, lambda_context)

    expected_key = f"{OTHER}.jsonl"
    assert result == {"output_key": expected_key, "records": 3}
    assert [json.loads(line) for line in _lines(resources, expected_key)] == elements
    _assert_output_object(resources, state, expected_key, NDJSON)


def test_jsonl_compact_and_blank_lines_dropped(resources, lambda_context):
    body = '{"a": 1,   "b": "x"}\n\n   \n{ "c" : [1, 2] }\n\n'
    state = _state(resources, "events.jsonl", body, "jsonl")

    result = app.handler(state, lambda_context)

    expected_key = f"{OTHER}.jsonl"
    assert result == {"output_key": expected_key, "records": 2}
    assert _lines(resources, expected_key) == ['{"a":1,"b":"x"}', '{"c":[1,2]}']
    _assert_output_object(resources, state, expected_key, NDJSON)


@pytest.mark.parametrize(
    ("body", "lines"), [(b"hello\nworld\n", 2), (b"single line, no newline", 1), ("café\nnaïve\nend".encode(), 3)]
)
def test_txt_byte_copy_with_text_plain(resources, lambda_context, body, lines):
    state = _state(resources, "notes.txt", body, "txt")

    result = app.handler(state, lambda_context)

    expected_key = f"{OTHER}.txt"
    assert expected_key == keys.silver_key(FILE_ID, "notes.txt", "txt", DT)
    assert result == {"output_key": expected_key, "records": lines}
    assert resources.get_object(expected_key) == body
    _assert_output_object(resources, state, expected_key, "text/plain")


def test_output_key_uses_safe_filename(resources, lambda_context):
    state = _state(resources, "my data.csv", "a\n1\n", "csv")
    result = app.handler(state, lambda_context)
    assert result["output_key"] == keys.silver_key(FILE_ID, "my data.csv", "csv", DT)
    assert result["output_key"] == f"{OTHER}.jsonl"
    assert [json.loads(line) for line in _lines(resources, result["output_key"])] == [{"a": "1"}]


def test_unversioned_source_metadata_is_empty_string(resources, lambda_context):
    state = _state(resources, "data.csv", "a,b\n1,2\n", "csv", version_id="")
    result = app.handler(state, lambda_context)
    assert _head(resources, result["output_key"])["Metadata"]["source-version"] == ""


def test_non_ascii_source_key_is_url_encoded_in_metadata(resources, lambda_context):
    """Added at integration: S3 user metadata must be ASCII."""
    state = _state(resources, "café.csv", "a,b\n1,2\n", "csv")
    result = app.handler(state, lambda_context)
    metadata = _head(resources, result["output_key"])["Metadata"]
    assert metadata["source-key"] == f"incoming/{FILE_ID}/caf%C3%A9.csv"
    assert metadata["source-key"].isascii()


def test_generator_csv_goes_to_its_table_with_snake_case_columns(resources, lambda_context):
    name = "claims_transactions__20261211-s42__part002.csv"
    state = _state(resources, name, "Id,Claim ID,PATIENTID,Place of Service\n1,c1,p1,21\n", "csv")
    result = app.handler(state, lambda_context)
    assert result == {"output_key": f"silver/claims_transactions/dt={DT}/{FILE_ID}.jsonl", "records": 1}
    rows = [json.loads(line) for line in _lines(resources, result["output_key"])]
    assert rows == [
        {"id": "1", "claim_id": "c1", "patientid": "p1", "place_of_service": "21", "run_id": "20261211-s42"}
    ]


def test_generator_fhir_array_goes_to_fhir_bundles(resources, lambda_context):
    name = "fhir_bundles__20261211-s42__part001.json"
    body = '[{"fullUrl": "urn:uuid:1", "resource": {"resourceType": "Patient", "Name": "x"}}]'
    result = app.handler(_state(resources, name, body, "json"), lambda_context)
    assert result["output_key"] == f"silver/fhir_bundles/dt={DT}/{FILE_ID}.jsonl"
    # JSON keys are not renamed; only CSV headers of known tables are
    row = json.loads(_lines(resources, result["output_key"])[0])
    assert row["resource"]["Name"] == "x" and row["run_id"] == "20261211-s42"


def test_non_generator_files_get_no_run_id(resources, lambda_context):
    result = app.handler(_state(resources, "people.csv", "Name\nAda\n", "csv"), lambda_context)
    assert json.loads(_lines(resources, result["output_key"])[0]) == {"Name": "Ada"}


def test_run_id_from_filename():
    assert keys.run_id_from_filename("patients__20261218-s42__part003.csv") == "20261218-s42"
    assert keys.run_id_from_filename("patients__20261218-s42__part003-fault.csv") == "20261218-s42"
    assert keys.run_id_from_filename("people.csv") is None


def test_today_is_utc_date():
    from transform import app as real

    assert len(real.today()) == 10 and real.today()[4] == "-"


@pytest.mark.parametrize(
    ("header", "column"),
    [
        ("Patient ID", "patient_id"),
        ("BIRTHDATE", "birthdate"),
        ("FIPS County Code", "fips_county_code"),
        (" Base_Encounter_Cost ", "base_encounter_cost"),
        ("Lat", "lat"),
    ],
)
def test_column_name(header, column):
    assert app.column_name(header) == column

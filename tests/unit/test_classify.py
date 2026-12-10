"""Unit tests for ClassifyFunction, written from CONTRACT.md ("classify" and Level 2).

conftest sets MAX_FILE_BYTES=1024 and ALLOWED_EXTENSIONS=csv,json,jsonl,txt.
"""

from __future__ import annotations

import pytest

from classify import app

FILE_ID = "2c3d4e5f-1111-4222-8333-444455556666"


def _task_input(resources, filename, body, *, size=None, version_id=None):
    """Upload body under incoming/<file_id>/<filename> and build the execution input for it."""
    data = body.encode() if isinstance(body, str) else body
    key = f"incoming/{FILE_ID}/{filename}"
    uploaded_version = resources.put_incoming(key, data)
    return {
        "file_id": FILE_ID,
        "bucket": resources.bucket,
        "key": key,
        "filename": filename,
        "version_id": uploaded_version if version_id is None else version_id,
        "size": len(data) if size is None else size,
        "etag": "etag-1",
    }


# ------------------------------------------------------------------ valid files


@pytest.mark.parametrize(
    ("filename", "body", "fmt"),
    [
        ("data.csv", "name,age\nann,30\nbob,40\n", "csv"),
        ("data.csv", 'a,b\n"x, y",2\n', "csv"),  # quoted comma: still two columns
        ("one.json", '{"a": 1, "b": [1, 2]}', "json"),
        ("many.json", '[{"a": 1}, {"a": 2}]', "json"),
        ("lines.jsonl", '{"a": 1}\n\n{"b": 2}\n', "jsonl"),  # blank lines allowed
        ("notes.txt", "hello\nworld\n", "txt"),
        ("UPPER.CSV", "a\n1\n", "csv"),  # extension check is case-insensitive
        ("unicode.txt", "héllo wörld ✓\n", "txt"),
    ],
)
def test_valid_files(resources, lambda_context, filename, body, fmt):
    result = app.handler(_task_input(resources, filename, body), lambda_context)
    assert result == {"valid": True, "format": fmt, "reason": None}


def test_size_equal_to_limit_is_allowed(resources, lambda_context):
    result = app.handler(_task_input(resources, "big.txt", "a" * 1024), lambda_context)
    assert result == {"valid": True, "format": "txt", "reason": None}


# ------------------------------------------------------------------ invalid files


@pytest.mark.parametrize("filename", ["program.exe", "README", "archive.csv.zip", "data.xml"])
def test_extension_not_allowed(resources, lambda_context, filename):
    result = app.handler(_task_input(resources, filename, "a,b\n1,2\n"), lambda_context)
    assert result == {"valid": False, "format": "unknown", "reason": "extension_not_allowed"}


def test_extension_checked_before_size(resources, lambda_context):
    result = app.handler(_task_input(resources, "big.exe", "x", size=5000), lambda_context)
    assert result == {"valid": False, "format": "unknown", "reason": "extension_not_allowed"}


def test_too_large(resources, lambda_context):
    result = app.handler(_task_input(resources, "big.csv", "a" * 1025), lambda_context)
    assert result == {"valid": False, "format": "csv", "reason": "too_large"}


def test_too_large_uses_input_size(resources, lambda_context):
    result = app.handler(_task_input(resources, "small.txt", "tiny", size=1025), lambda_context)
    assert result["valid"] is False
    assert result["reason"] == "too_large"


@pytest.mark.parametrize(("filename", "fmt"), [("empty.csv", "csv"), ("empty.txt", "txt"), ("empty.json", "json")])
def test_empty(resources, lambda_context, filename, fmt):
    result = app.handler(_task_input(resources, filename, b""), lambda_context)
    assert result == {"valid": False, "format": fmt, "reason": "empty"}


@pytest.mark.parametrize(
    "body",
    [
        "a,b\n",  # header only, no data row
        "a,b,c\n1,2,3\n4,5\n",  # ragged row
        "a,b\n1,2,3\n",  # extra column
    ],
)
def test_invalid_csv(resources, lambda_context, body):
    result = app.handler(_task_input(resources, "data.csv", body), lambda_context)
    assert result == {"valid": False, "format": "csv", "reason": "invalid_csv"}


@pytest.mark.parametrize(
    "body",
    [
        '{"a": 1',  # syntax error
        "[1, 2, 3]",  # array of non-objects
        '[{"a": 1}, 2]',  # mixed array
        '"just a string"',  # scalar
        "42",
    ],
)
def test_invalid_json(resources, lambda_context, body):
    result = app.handler(_task_input(resources, "data.json", body), lambda_context)
    assert result == {"valid": False, "format": "json", "reason": "invalid_json"}


@pytest.mark.parametrize(
    "body",
    [
        '{"a": 1}\nnot json\n',
        '{"a": 1}\n[1, 2]\n',  # a line that is not an object
        '{"a": 1}\n"str"\n',
    ],
)
def test_invalid_jsonl(resources, lambda_context, body):
    result = app.handler(_task_input(resources, "data.jsonl", body), lambda_context)
    assert result == {"valid": False, "format": "jsonl", "reason": "invalid_jsonl"}


@pytest.mark.parametrize(("filename", "fmt"), [("bad.txt", "txt"), ("bad.csv", "csv"), ("bad.json", "json")])
def test_not_utf8(resources, lambda_context, filename, fmt):
    result = app.handler(_task_input(resources, filename, b"\xff\xfe\xfa bad bytes"), lambda_context)
    assert result == {"valid": False, "format": fmt, "reason": "not_utf8"}


# ------------------------------------------------------------------ object version


def test_uses_version_id_when_given(resources, lambda_context):
    good = _task_input(resources, "data.csv", "a,b\n1,2\n")
    bad = _task_input(resources, "data.csv", "a,b\n1\n")  # newer version of the same key
    assert good["version_id"] != bad["version_id"]

    assert app.handler(good, lambda_context) == {"valid": True, "format": "csv", "reason": None}
    assert app.handler(bad, lambda_context) == {"valid": False, "format": "csv", "reason": "invalid_csv"}


def test_empty_version_id_reads_latest(resources, lambda_context):
    _task_input(resources, "data.csv", "a,b\n1\n")
    latest = _task_input(resources, "data.csv", "a,b\n1,2\n", version_id="")
    assert app.handler(latest, lambda_context) == {"valid": True, "format": "csv", "reason": None}


# ------------------------------------------------------------------ never raises on bad content


@pytest.mark.parametrize(
    ("filename", "body"),
    [
        ("deep.json", "[" * 1000),
        ("deep.jsonl", "[" * 1000 + "\n"),
        ("quote.csv", 'a,b\n"unterminated,2\n'),
        ("nul.csv", "a,b\n1,\x00\n"),
        ("nan.json", "NaN"),
        ("ws.json", "   \n  "),
        ("ws.csv", "\n\n\n"),
        ("blank.jsonl", "\n\n"),
        ("half.txt", "abc\xe2\x82".encode("latin-1")),
    ],
)
def test_never_raises_on_bad_content(resources, lambda_context, filename, body):
    result = app.handler(_task_input(resources, filename, body), lambda_context)
    assert result["valid"] in (True, False)
    assert result["format"] in ("csv", "json", "jsonl", "txt", "unknown")
    if result["valid"]:
        assert result["reason"] is None
    else:
        assert isinstance(result["reason"], str) and result["reason"]

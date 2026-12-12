"""Unit tests for generator/ (naming, chunking, faults, uploader)."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

import pytest
import requests
from generator import chunking, faults, naming, upload

MAX = 400


def _write_synthea(tmp_path: Path, rows: int = 40) -> Path:
    out = tmp_path / "synthea"
    (out / "csv").mkdir(parents=True)
    (out / "fhir").mkdir()
    lines = ["Id,NAME,NOTE"] + [f'{i},Patient {i},"line one\nline two"' for i in range(rows)]
    (out / "csv" / "patients.csv").write_text("\n".join(lines) + "\n")
    (out / "csv" / "claims_transactions.csv").write_text("ID,AMOUNT\n1,2.5\n")
    bundle = {"resourceType": "Bundle", "entry": [{"resource": {"id": str(i), "x": "y" * 30}} for i in range(20)]}
    (out / "fhir" / "Ann_Lee_0b8c.json").write_text(json.dumps(bundle))
    (out / "fhir" / "hospitalInformation1700000000.json").write_text(json.dumps({"entry": []}))
    return out


# ---------------------------------------------------------------- naming
def test_table_for_csv_and_fhir():
    assert naming.table_for("csv/claims_transactions.csv") == "claims_transactions"
    assert naming.table_for("fhir/Ann_Lee_0b8c.json") == "fhir_bundles"
    with pytest.raises(ValueError):
        naming.table_for("weird name.csv")


def test_upload_name_round_trip():
    name = naming.upload_name("encounters", "20261211-s42", 7, "csv")
    assert name == "encounters__20261211-s42__part007.csv"
    assert naming.table_from_filename(name) == "encounters"
    assert naming.table_from_filename("data.csv") is None
    with pytest.raises(ValueError):
        naming.upload_name("Bad", "r", 1, "csv")
    with pytest.raises(ValueError):
        naming.upload_name("ok", "bad_run", 1, "csv")


# ---------------------------------------------------------------- chunking
def test_split_csv_keeps_header_and_quoted_newlines(tmp_path):
    out = _write_synthea(tmp_path)
    parts = chunking.split_csv(out / "csv" / "patients.csv", MAX)
    assert len(parts) > 1
    total = 0
    for part in parts:
        assert len(part) <= MAX
        rows = list(csv.reader(io.StringIO(part.decode())))
        assert rows[0] == ["Id", "NAME", "NOTE"]
        assert all(r[2] == "line one\nline two" for r in rows[1:])
        total += len(rows) - 1
    assert total == 40


def test_split_csv_header_only_and_empty(tmp_path):
    p = tmp_path / "a.csv"
    p.write_text("A,B\n")
    assert chunking.split_csv(p, MAX) == []
    p.write_text("")
    assert chunking.split_csv(p, MAX) == []


def test_split_csv_row_too_large(tmp_path):
    p = tmp_path / "a.csv"
    p.write_text("A\n" + "x" * MAX + "\n")
    with pytest.raises(chunking.TooLargeRecord):
        chunking.split_csv(p, MAX)


def test_split_fhir_arrays_of_entries(tmp_path):
    out = _write_synthea(tmp_path)
    parts = chunking.split_fhir(out / "fhir" / "Ann_Lee_0b8c.json", MAX)
    assert len(parts) > 1
    ids = []
    for part in parts:
        assert len(part) <= MAX
        arr = json.loads(part)
        assert isinstance(arr, list) and all(isinstance(e, dict) for e in arr)
        ids += [e["resource"]["id"] for e in arr]
    assert ids == [str(i) for i in range(20)]
    assert chunking.split_fhir(out / "fhir" / "hospitalInformation1700000000.json", MAX) == []


def test_split_fhir_entry_too_large(tmp_path):
    p = tmp_path / "b.json"
    p.write_text(json.dumps({"entry": [{"x": "y" * MAX}]}))
    with pytest.raises(chunking.TooLargeRecord):
        chunking.split_fhir(p, MAX)


def test_pieces_names_are_unique_and_ordered(tmp_path):
    out = _write_synthea(tmp_path)
    ps = chunking.pieces(out, "r1", MAX)
    names = [p.name for p in ps]
    assert len(names) == len(set(names))
    assert names[0] == "claims_transactions__r1__part001.csv"
    assert {p.table for p in ps} == {"claims_transactions", "patients", "fhir_bundles"}
    assert all(len(p.data) <= MAX for p in ps)
    assert chunking.pieces(out, "r1", MAX) == ps  # deterministic


# ---------------------------------------------------------------- faults
def _pieces():
    csv_p = chunking.Piece("t__r__part001.csv", "t", "t.csv", b"A,B\n1,2\n3,4\n")
    json_p = chunking.Piece("fhir_bundles__r__part001.json", "fhir_bundles", "x.json", b'[{"a":1},{"b":2}]')
    return [csv_p, json_p] * 10


def test_plan_rate_and_determinism():
    a = faults.plan(_pieces(), 0.1, 7, MAX)
    b = faults.plan(_pieces(), 0.1, 7, MAX)
    assert [(p.fault, p.piece.data) for p in a] == [(p.fault, p.piece.data) for p in b]
    assert sum(1 for p in a if p.fault) == 2
    assert all(p.expected == "PROCESSED" for p in a if not p.fault)
    assert len(a) == 22  # 20 intact + 2 faulty copies
    assert sum(1 for p in faults.plan(_pieces(), 0, 7, MAX) if p.fault) == 0
    with pytest.raises(ValueError):
        faults.plan(_pieces(), 1.5, 7, MAX)


def test_each_fault_breaks_the_file_as_classify_would_see_it():
    csv_p, json_p = _pieces()[:2]
    dropped = faults._apply("drop_rows", csv_p, MAX)
    assert list(csv.reader(io.StringIO(dropped.decode()))) == [["A", "B"]]
    with pytest.raises(ValueError):
        json.loads(faults._apply("break_json", json_p, MAX))
    with pytest.raises(UnicodeDecodeError):
        faults._apply("invalid_utf8", csv_p, MAX).decode("utf-8")
    assert len(faults._apply("invalid_utf8", csv_p, MAX)) == len(csv_p.data)
    full = chunking.Piece("t__r__part001.csv", "t", "t.csv", b"A\n" + b"x" * (MAX - 3) + b"\n")
    assert len(full.data) == MAX and len(faults._apply("invalid_utf8", full, MAX)) == MAX
    assert len(faults._apply("oversize", csv_p, MAX)) == MAX + 1
    with pytest.raises(ValueError):
        faults._apply("nope", csv_p, MAX)


def test_all_faults_used_with_full_rate():
    planned = [p for p in faults.plan(_pieces(), 1.0, 1, MAX) if p.fault]
    assert len(planned) == 20
    for p in planned:
        assert p.expected == faults.EXPECTED[p.fault]
        if p.piece.name.endswith(".csv"):
            assert p.fault != "break_json"
        else:
            assert p.fault != "drop_rows"


# ---------------------------------------------------------------- uploader
class FakeResponse:
    def __init__(self, status: int, body: dict | None = None):
        self.status_code = status
        self._body = body

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


class FakeSession:
    """Mimics the intake API: POST /uploads checks size, PUT stores the bytes."""

    def __init__(self, max_bytes: int = MAX, script: list | None = None):
        self.max_bytes = max_bytes
        self.script = list(script or [])
        self.calls: list[tuple] = []
        self.stored: dict[str, bytes] = {}
        self.n = 0

    def request(self, method, url, timeout=None, **kw):
        self.calls.append((method, url, kw))
        if self.script:
            item = self.script.pop(0)
            if isinstance(item, Exception):
                raise item
            return item
        if method == "POST":
            assert kw["headers"]["x-api-key"] == "k"
            size = kw["json"]["size"]
            if not 1 <= size <= self.max_bytes:
                return FakeResponse(400, {"error": "invalid_size"})
            self.n += 1
            fid = f"id-{self.n}"
            return FakeResponse(201, {"file_id": fid, "upload_url": f"https://put/{fid}"})
        assert kw["headers"]["Content-Length"] == str(len(kw["data"]))
        self.stored[url] = kw["data"]
        return FakeResponse(200)


def _client(session):
    return upload.IntakeClient("https://api/dev/", "k", session=session, backoff=0)


def test_client_upload_success_and_rejection():
    s = FakeSession()
    assert _client(s).upload("a.csv", b"A\n1\n") == ("id-1", "uploaded")
    assert s.calls[0][1] == "https://api/dev/uploads"
    assert s.stored["https://put/id-1"] == b"A\n1\n"
    assert _client(s).upload("a.csv", b"x" * (MAX + 1)) == (None, "rejected:invalid_size")


def test_client_retries_then_reports_errors():
    s = FakeSession(script=[FakeResponse(503), FakeResponse(429)])
    assert _client(s).upload("a.csv", b"A\n1\n") == ("id-1", "uploaded")
    s = FakeSession(script=[FakeResponse(500)] * 4)
    assert _client(s).upload("a.csv", b"A\n1\n") == (None, "error:POST /uploads 500")
    s = FakeSession(script=[FakeResponse(400)])
    assert _client(s).upload("a.csv", b"A\n1\n") == (None, "rejected:bad_request")
    s = FakeSession(script=[FakeResponse(201, {"file_id": "f", "upload_url": "u"}), FakeResponse(403)])
    assert _client(s).upload("a.csv", b"A\n1\n") == ("f", "error:PUT 403")
    s = FakeSession(script=[requests.ConnectionError()] * 4)
    with pytest.raises(requests.ConnectionError):
        _client(s).upload("a.csv", b"A\n1\n")


def test_run_uploads_every_piece_and_summary_matches(tmp_path):
    out = _write_synthea(tmp_path)
    s = FakeSession()
    results = upload.run(out, _client(s), "r1", 0.3, 3, MAX, workers=2)
    n = len(chunking.pieces(out, "r1", MAX))
    assert len(results) == n + round(0.3 * n)
    summary = upload.summarize(results)
    assert summary["mismatches"] == []
    assert summary["faults"] == round(0.3 * n)
    # every real piece arrives intact, including single-piece tables
    clean = {r.name for r in results if r.fault is None}
    assert clean == {p.name for p in chunking.pieces(out, "r1", MAX)}
    assert all(r.outcome == "uploaded" for r in results if r.fault is None)
    for r in results:
        if r.fault == "oversize":
            assert r.outcome == "rejected:invalid_size" and r.file_id is None
        else:
            assert r.outcome == "uploaded" and r.file_id


def test_run_records_transport_errors(tmp_path):
    out = _write_synthea(tmp_path)
    client = _client(FakeSession(script=[requests.Timeout()] * 100))
    client.retries = 0
    results = upload.run(out, client, "r1", 0, 1, MAX, workers=1)
    assert all(r.outcome == "error:Timeout" for r in results)
    assert len(upload.summarize(results)["mismatches"]) == len(results)


def test_main(tmp_path, monkeypatch, capsys):
    out = _write_synthea(tmp_path)
    monkeypatch.delenv("INTAKE_API_KEY", raising=False)
    assert upload.main(["--out-dir", str(out), "--api-url", "https://api", "--run-id", "r1"]) == 2
    monkeypatch.setenv("INTAKE_API_KEY", "k")
    monkeypatch.setattr(upload.requests, "Session", lambda: FakeSession())
    manifest = tmp_path / "m.json"
    rc = upload.main(
        [
            "--out-dir",
            str(out),
            "--api-url",
            "https://api",
            "--run-id",
            "r1",
            "--max-bytes",
            str(MAX),
            "--manifest",
            str(manifest),
            "--workers",
            "1",
        ]
    )
    assert rc == 0
    data = json.loads(manifest.read_text())
    assert data["run_id"] == "r1" and data["summary"]["mismatches"] == []
    assert len(data["files"]) == data["summary"]["pieces"]
    assert '"pieces"' in capsys.readouterr().out


def test_faults_are_extra_copies_and_originals_stay_intact():
    pieces = [chunking.Piece(f"t{i}__r__part001.csv", f"t{i}", "x.csv", b"A\n1\n") for i in range(10)]
    planned = faults.plan(pieces, 0.3, 42, MAX, "20261211-s42")
    assert [p.piece for p in planned[:10]] == pieces and all(p.fault is None for p in planned[:10])
    bad = planned[10:]
    assert len(bad) == 3 and all(p.fault for p in bad)
    assert all(p.piece.name.endswith("__part001-fault.csv") for p in bad)
    assert all(naming.table_from_filename(p.piece.name) == p.piece.table for p in bad)


def test_run_id_changes_which_pieces_get_faults():
    pieces = [chunking.Piece(f"t{i}__r__part001.csv", f"t{i}", "x.csv", b"A\n1\n") for i in range(40)]
    picks = {
        run: {p.piece.table for p in faults.plan(pieces, 0.1, 42, MAX, run) if p.fault}
        for run in ("20261211-s42", "20261218-s42", "20261225-s42")
    }
    assert len({frozenset(v) for v in picks.values()}) > 1
    again = faults.plan(pieces, 0.1, 42, MAX, "20261211-s42")
    assert picks["20261211-s42"] == {p.piece.table for p in again if p.fault}


def test_fault_name():
    assert faults.fault_name("encounters__r1__part001.csv") == "encounters__r1__part001-fault.csv"

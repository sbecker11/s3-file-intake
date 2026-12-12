"""Unit tests for generator/verify.py."""

from __future__ import annotations

import json

from generator import verify


class Resp:
    def __init__(self, status, body=None):
        self.status_code, self._body = status, body

    def json(self):
        return self._body


class Session:
    """Returns scripted records per file_id; each GET pops the next one (last one repeats)."""

    def __init__(self, script):
        self.script = {k: list(v) for k, v in script.items()}
        self.gets = 0

    def get(self, url, headers=None, timeout=None):
        assert headers == {"x-api-key": "k"}
        self.gets += 1
        fid = url.rsplit("/", 1)[1]
        seq = self.script[fid]
        item = seq.pop(0) if len(seq) > 1 else seq[0]
        return item if isinstance(item, Resp) else Resp(200, item)


def _manifest():
    return {
        "run_id": "r1",
        "files": [
            {"name": "a.csv", "file_id": "a", "outcome": "uploaded", "expected": "PROCESSED"},
            {"name": "b.json", "file_id": "b", "outcome": "uploaded", "expected": "QUARANTINED:invalid_json"},
            {"name": "c.csv", "file_id": None, "outcome": "rejected:invalid_size", "expected": "REJECTED:invalid_size"},
        ],
    }


def _clock(step=1.0):
    t = [0.0]

    def clock():
        t[0] += step
        return t[0]

    return clock


def test_all_match_after_polling():
    s = Session(
        {
            "a": [Resp(404), {"status": "PROCESSING"}, {"status": "PROCESSED"}],
            "b": [{"status": "QUARANTINED", "reason": "invalid_json"}],
        }
    )
    r = verify.verify(_manifest(), "https://api/", "k", session=s, clock=_clock(), sleep=lambda _: None)
    assert r["mismatches"] == [] and r["checked"] == 2
    assert r["counts"] == {"PROCESSED": 1, "QUARANTINED:invalid_json": 1}
    assert s.gets == 4


def test_wrong_outcome_and_timeout():
    s = Session({"a": [{"status": "FAILED"}], "b": [{"status": "PROCESSING"}]})
    r = verify.verify(_manifest(), "https://api", "k", session=s, timeout=3, clock=_clock(), sleep=lambda _: None)
    got = {m["file_id"]: m["actual"] for m in r["mismatches"]}
    assert got == {"a": "FAILED", "b": "TIMEOUT"}


def test_main(tmp_path, monkeypatch, capsys):
    path = tmp_path / "m.json"
    path.write_text(json.dumps(_manifest()))
    args = ["--manifest", str(path), "--api-url", "https://api", "--interval", "0"]
    monkeypatch.delenv("INTAKE_API_KEY", raising=False)
    assert verify.main(args) == 2
    monkeypatch.setenv("INTAKE_API_KEY", "k")
    ok = Session({"a": [{"status": "PROCESSED"}], "b": [{"status": "QUARANTINED", "reason": "invalid_json"}]})
    monkeypatch.setattr(verify.requests, "Session", lambda: ok)
    assert verify.main(args) == 0
    bad = Session({"a": [{"status": "FAILED"}], "b": [{"status": "QUARANTINED", "reason": "not_utf8"}]})
    monkeypatch.setattr(verify.requests, "Session", lambda: bad)
    assert verify.main(args) == 1
    assert '"mismatches"' in capsys.readouterr().out


def test_throttling_backs_off_and_retries():
    slept = []
    s = Session(
        {
            "a": [Resp(429), Resp(429), {"status": "PROCESSED"}],
            "b": [Resp(500), {"status": "QUARANTINED", "reason": "invalid_json"}],
        }
    )
    r = verify.verify(_manifest(), "https://api", "k", session=s, clock=_clock(0.001), sleep=slept.append, pace=0)
    assert r["mismatches"] == [] and r["http_errors"] == {"429": 2, "500": 1}
    assert 2 in slept and 4 in slept  # exponential backoff after consecutive 429s


def test_persistent_429_is_reported_as_quota():
    s = Session({"a": [Resp(429)], "b": [Resp(429)]})
    r = verify.verify(_manifest(), "https://api", "k", session=s, clock=_clock(0.001), sleep=lambda _: None, pace=0)
    assert {m["actual"] for m in r["mismatches"]} == {"HTTP 429 (quota?)"}
    assert r["http_errors"]["429"] == verify.MAX_THROTTLED_RETRIES + 1


def test_bad_key_stops_at_once():
    s = Session({"a": [Resp(403)], "b": [Resp(403)]})
    r = verify.verify(_manifest(), "https://api", "k", session=s, clock=_clock(), sleep=lambda _: None, pace=0)
    assert {m["actual"] for m in r["mismatches"]} == {"HTTP 403"} and s.gets == 1


def test_requests_are_paced():
    slept = []
    s = Session({"a": [{"status": "PROCESSED"}], "b": [{"status": "QUARANTINED", "reason": "invalid_json"}]})
    verify.verify(_manifest(), "https://api", "k", session=s, clock=_clock(), sleep=slept.append)
    assert slept.count(verify.PACE) == 2

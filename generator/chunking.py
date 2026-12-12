"""Turn Synthea output files into upload-sized pieces (each at most ``max_bytes``).

CSV files are split on row boundaries with the header repeated in every part. A FHIR bundle
becomes JSON arrays of its ``entry`` items, which Transform writes one line per element.
"""

from __future__ import annotations

import io
import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from generator import naming


@dataclass
class Piece:
    name: str
    table: str
    source: str
    data: bytes


class TooLargeRecord(ValueError):
    """A single CSV row or FHIR entry does not fit in max_bytes on its own."""


def _split_lines(header: bytes, rows: Iterator[bytes], max_bytes: int, source: str) -> Iterator[bytes]:
    buf = io.BytesIO()
    buf.write(header)
    has_rows = False
    for row in rows:
        if len(header) + len(row) > max_bytes:
            raise TooLargeRecord(f"{source}: a row of {len(row)} bytes exceeds {max_bytes}")
        if buf.tell() + len(row) > max_bytes:
            yield buf.getvalue()
            buf = io.BytesIO()
            buf.write(header)
        buf.write(row)
        has_rows = True
    if has_rows:
        yield buf.getvalue()


def _csv_records(f: io.BufferedReader) -> Iterator[bytes]:
    """Yield whole CSV records (a quoted field may contain newlines)."""
    pending = b""
    for line in f:
        pending += line
        if pending.count(b'"') % 2 == 0:
            yield pending if pending.endswith(b"\n") else pending + b"\n"
            pending = b""
    if pending:
        yield pending if pending.endswith(b"\n") else pending + b"\n"


def split_csv(path: Path, max_bytes: int) -> list[bytes]:
    with path.open("rb") as f:
        records = _csv_records(f)
        header = next(records, b"")
        if not header:
            return []
        return list(_split_lines(header, records, max_bytes, path.name))


def split_fhir(path: Path, max_bytes: int) -> list[bytes]:
    doc = json.loads(path.read_bytes())
    entries = doc.get("entry", []) if isinstance(doc, dict) else []
    items = [json.dumps(e, separators=(",", ":")).encode() for e in entries if isinstance(e, dict)]
    parts, current, size = [], [], 2  # "[" + "]"
    for item in items:
        if len(item) + 2 > max_bytes:
            raise TooLargeRecord(f"{path.name}: an entry of {len(item)} bytes exceeds {max_bytes}")
        extra = len(item) + (1 if current else 0)
        if current and size + extra > max_bytes:
            parts.append(b"[" + b",".join(current) + b"]")
            current, size = [], 2
            extra = len(item)
        current.append(item)
        size += extra
    if current:
        parts.append(b"[" + b",".join(current) + b"]")
    return parts


def pieces(out_dir: Path, run_id: str, max_bytes: int) -> list[Piece]:
    """All upload pieces for a Synthea output directory (csv/ and fhir/ below it), in a stable order."""
    result: list[Piece] = []
    counters: dict[str, int] = {}
    files = sorted((out_dir / "csv").glob("*.csv")) + sorted((out_dir / "fhir").glob("*.json"))
    for path in files:
        table = naming.table_for(path.name)
        if path.suffix == ".csv":
            chunks, ext = split_csv(path, max_bytes), "csv"
        else:
            chunks, ext = split_fhir(path, max_bytes), "json"
        for data in chunks:
            counters[table] = counters.get(table, 0) + 1
            name = naming.upload_name(table, run_id, counters[table], ext)
            result.append(Piece(name=name, table=table, source=path.name, data=data))
    return result

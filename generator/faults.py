"""Deterministic fault injection so the quarantine path and alerts get exercised.

Faults are added as corrupted *copies* of real pieces (named ``...part<NNN>-fault.<ext>``); every real
piece is still uploaded intact, so no silver table loses data. Each fault records the outcome the
pipeline should produce, so a run can be checked afterwards.
"""

from __future__ import annotations

import random
import zlib
from dataclasses import dataclass

from generator.chunking import Piece

# fault -> expected outcome (a Classify reason, or the API rejection for oversize)
EXPECTED = {
    "drop_rows": "QUARANTINED:invalid_csv",
    "break_json": "QUARANTINED:invalid_json",
    "invalid_utf8": "QUARANTINED:not_utf8",
    "oversize": "REJECTED:invalid_size",
}


@dataclass
class Planned:
    piece: Piece
    fault: str | None
    expected: str


def _apply(fault: str, piece: Piece, max_bytes: int) -> bytes:
    data = piece.data
    if fault == "drop_rows":  # header only -> no data row
        return data.split(b"\n", 1)[0] + b"\n"
    if fault == "break_json":
        return data[: max(1, len(data) // 2)]
    if fault == "invalid_utf8":  # overwrite rather than insert, so the size (and the upload limit check) is unchanged
        mid = max(0, len(data) // 2 - 1)
        return data[:mid] + b"\xff\xfe\xfd" + data[mid + 3 :]
    if fault == "oversize":
        return data + b" " * (max_bytes + 1 - len(data))
    raise ValueError(fault)


def _choices(piece: Piece) -> list[str]:
    if piece.name.endswith(".csv"):
        return ["drop_rows", "invalid_utf8", "oversize"]
    return ["break_json", "invalid_utf8", "oversize"]


def fault_name(name: str) -> str:
    """encounters__r1__part001.csv -> encounters__r1__part001-fault.csv (still parses to the same table)."""
    stem, dot, ext = name.rpartition(".")
    return f"{stem}-fault{dot}{ext}"


def plan(pieces: list[Piece], rate: float, seed: int, max_bytes: int, run_id: str = "") -> list[Planned]:
    """All pieces intact, plus round(rate * n) corrupted copies chosen by ``seed`` and ``run_id``.

    Mixing in the run id means weekly runs with the same seed corrupt different pieces.
    """
    if not 0 <= rate <= 1:
        raise ValueError("rate must be between 0 and 1")
    rng = random.Random(zlib.crc32(f"{seed}:{run_id}".encode()))  # noqa: S311 - reproducible test data
    n_faults = round(rate * len(pieces))
    chosen = sorted(rng.sample(range(len(pieces)), n_faults))
    planned = [Planned(piece, None, "PROCESSED") for piece in pieces]
    for i in chosen:
        piece = pieces[i]
        fault = rng.choice(_choices(piece))
        bad = Piece(fault_name(piece.name), piece.table, piece.source, _apply(fault, piece, max_bytes))
        planned.append(Planned(bad, fault, EXPECTED[fault]))
    return planned

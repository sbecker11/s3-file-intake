"""Deterministic fault injection so the quarantine path and alerts get exercised.

Each fault records the outcome the pipeline should produce, so a run can be checked afterwards.
"""

from __future__ import annotations

import random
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
    if fault == "invalid_utf8":
        mid = len(data) // 2
        return data[:mid] + b"\xff\xfe\xfd" + data[mid:]
    if fault == "oversize":
        return data + b" " * (max_bytes + 1 - len(data))
    raise ValueError(fault)


def _choices(piece: Piece) -> list[str]:
    if piece.name.endswith(".csv"):
        return ["drop_rows", "invalid_utf8", "oversize"]
    return ["break_json", "invalid_utf8", "oversize"]


def plan(pieces: list[Piece], rate: float, seed: int, max_bytes: int) -> list[Planned]:
    """Corrupt round(rate * n) pieces, chosen and varied by ``seed``; the rest pass through."""
    if not 0 <= rate <= 1:
        raise ValueError("rate must be between 0 and 1")
    rng = random.Random(seed)  # noqa: S311 - reproducible test data, not security
    n_faults = round(rate * len(pieces))
    chosen = set(rng.sample(range(len(pieces)), n_faults))
    planned = []
    for i, piece in enumerate(pieces):
        if i in chosen:
            fault = rng.choice(_choices(piece))
            bad = Piece(piece.name, piece.table, piece.source, _apply(fault, piece, max_bytes))
            planned.append(Planned(bad, fault, EXPECTED[fault]))
        else:
            planned.append(Planned(piece, None, "PROCESSED"))
    return planned

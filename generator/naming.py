"""Upload filenames for generated files. See generator/README.md "Filename convention".

    <table>__<run_id>__part<NNN>.<ext>

<table> is the Synthea CSV file stem (patients, encounters, claims, ...) or ``fhir_bundles``;
round two's Transform reads it back with ``table_from_filename`` to choose the silver table.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath

FHIR_TABLE = "fhir_bundles"
SEP = "__"
_TABLE_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_RUN_RE = re.compile(r"^[A-Za-z0-9-]+$")


def table_for(path: str) -> str:
    """Silver table for a Synthea output file: CSV stem, or fhir_bundles for any FHIR JSON."""
    p = PurePosixPath(path.replace("\\", "/"))
    if p.suffix.lower() == ".json":
        return FHIR_TABLE
    table = p.stem.lower()
    if not _TABLE_RE.match(table):
        raise ValueError(f"unexpected Synthea file name: {p.name!r}")
    return table


def upload_name(table: str, run_id: str, part: int, ext: str) -> str:
    if not _TABLE_RE.match(table) or SEP in table:
        raise ValueError(f"bad table name: {table!r}")
    if not _RUN_RE.match(run_id):
        raise ValueError(f"bad run id: {run_id!r}")
    return f"{table}{SEP}{run_id}{SEP}part{part:03d}.{ext.lstrip('.')}"


def table_from_filename(filename: str) -> str | None:
    """Inverse of upload_name: the table, or None if the name does not follow the convention."""
    stem = PurePosixPath(filename).stem
    parts = stem.split(SEP)
    if len(parts) == 3 and _TABLE_RE.match(parts[0]) and parts[2].startswith("part"):
        return parts[0]
    return None

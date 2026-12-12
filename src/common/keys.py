"""S3 key layout. See CONTRACT.md "S3 layout".

incoming/<file_id>/<filename>     uploads (presigned URL or direct)
silver/<table>/dt=YYYY-MM-DD/<file_id>.jsonl   transformed output (.txt: <file_id>.txt)
quarantine/<file_id>/<filename>   copies of rejected files
"""

from __future__ import annotations

import re
import uuid
from pathlib import PurePosixPath

INCOMING = "incoming/"
SILVER = "silver/"
OTHER_TABLE = "_other"  # silver table for files that do not follow the generator naming convention
QUARANTINE = "quarantine/"

_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")
_TABLE_RE = re.compile(r"^[a-z][a-z0-9_]*$")


def new_file_id() -> str:
    return str(uuid.uuid4())


def direct_upload_file_id(bucket: str, key: str) -> str:
    """Stable file_id for an upload that skipped the presigned URL (incoming/<filename>).

    Derived from the bucket and key, so a repeated S3 event for the same object maps to
    the same record and is caught as a duplicate.
    """
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"s3://{bucket}/{key}"))


def is_file_id(value: str) -> bool:
    return bool(_UUID_RE.match(value))


def safe_filename(name: str) -> str:
    """Basename only, unsafe characters replaced with '_', never empty or a dot-file."""
    base = PurePosixPath(name.replace("\\", "/")).name
    cleaned = _UNSAFE.sub("_", base).strip("._")
    return cleaned or "upload"


def extension(filename: str) -> str:
    """Lower-case extension without the dot ('' if none)."""
    suffix = PurePosixPath(filename).suffix
    return suffix[1:].lower() if suffix else ""


def incoming_key(file_id: str, filename: str) -> str:
    return f"{INCOMING}{file_id}/{safe_filename(filename)}"


def parse_incoming_key(key: str) -> tuple[str | None, str]:
    """Return (file_id, filename) for an incoming/ key.

    file_id is None when the key is not incoming/<uuid>/<filename> (for example a
    direct upload to incoming/<filename>); the caller then assigns a new one.
    """
    if not key.startswith(INCOMING):
        raise ValueError(f"not an incoming/ key: {key!r}")
    parts = key[len(INCOMING) :].split("/")
    if len(parts) >= 2 and is_file_id(parts[0]):
        return parts[0], parts[-1]
    return None, parts[-1]


def table_from_filename(filename: str) -> str | None:
    """Silver table from a generator filename <table>__<run_id>__part<NNN>.<ext>, else None.

    Mirrors generator.naming.table_from_filename (a test keeps the two in step).
    """
    parts = PurePosixPath(filename).stem.split("__")
    if len(parts) == 3 and _TABLE_RE.match(parts[0]) and parts[2].startswith("part"):
        return parts[0]
    return None


def run_id_from_filename(filename: str) -> str | None:
    """Generator run id from <table>__<run_id>__part<NNN>.<ext>, else None."""
    if table_from_filename(filename) is None:
        return None
    return PurePosixPath(filename).stem.split("__")[1]


def silver_key(file_id: str, filename: str, fmt: str, dt: str) -> str:
    """silver/<table>/dt=<YYYY-MM-DD>/<file_id>.jsonl (txt files: .txt); table _other if unknown."""
    table = table_from_filename(safe_filename(filename)) or OTHER_TABLE
    ext = "txt" if fmt == "txt" else "jsonl"
    return f"{SILVER}{table}/dt={dt}/{file_id}.{ext}"


def quarantine_key(file_id: str, filename: str) -> str:
    return f"{QUARANTINE}{file_id}/{safe_filename(filename)}"

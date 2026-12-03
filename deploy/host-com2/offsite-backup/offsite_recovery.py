"""Restore-side checks for an opaque file kind: SHA-256 and `pg_restore --list`."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

from offsite_common import DUMP_LIST_TIMEOUT, OffsiteError, _sha256


def count_dump_items(listing: str) -> int:
    """Entries in `pg_restore --list` output: every line that is not blank or a ';' comment."""
    return sum(
        1 for line in listing.splitlines()
        if line.strip() and not line.lstrip().startswith(";")
    )


def dump_list(staged: Path) -> dict[str, Any]:
    """`pg_restore --list` on the restored dump, when the tool is installed.

    An absent tool is recorded as SKIPPED, not failed. A present tool must exit 0 and
    list at least one entry.
    """
    binary = shutil.which("pg_restore")
    if binary is None:
        return {"status": "SKIPPED", "items": 0}
    try:
        completed = subprocess.run(
            [binary, "--list", str(staged)], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=DUMP_LIST_TIMEOUT, check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise OffsiteError("dump_list_unavailable") from exc
    if completed.returncode != 0:
        raise OffsiteError(f"dump_list_exit_{completed.returncode}")
    items = count_dump_items(completed.stdout)
    if items < 1:
        raise OffsiteError("dump_list_empty")
    return {"status": "PASS", "items": items}


def _rehearse_file(
    path: Path, evidence: dict[str, Any], row: dict[str, Any], restored: dict[str, Any]
) -> dict[str, Any]:
    """A file kind has no tables to count, so the proof is the restored file's SHA-256.

    When pg_restore is installed its table of contents is read too: a dump whose hash
    matches but whose archive cannot be listed is not a usable backup.
    """
    source_sha = _sha256(path.read_bytes())
    staged = Path(restored["staged"])
    if _sha256(staged.read_bytes()) != source_sha:
        raise OffsiteError("rehearse_source_sha_mismatch")
    listing = dump_list(staged)
    return {
        "service": row["service"], "backup_id": row["backup_id"],
        "source_file": evidence["source_file"], "bytes": restored["bytes"],
        "sha256": source_sha, "dump_list": listing["status"], "dump_items": listing["items"],
        "staged": str(staged),
    }

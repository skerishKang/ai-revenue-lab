#!/usr/bin/env python3
"""#9422: restore check for a stored, encrypted B-only queue snapshot.

This proves a snapshot COULD be restored; it never touches a live queue.

* Run it where the offsite key lives. The standby stores ciphertext only and
  never holds the key, so it cannot run this itself.
* It decrypts the stored archive, validates the manifest, writes the database
  to a NEW read-only file (an existing file is never replaced) and checks the
  integrity, the exact table set, the row counts and the deletion tombstones.
* With a source database it also compares the row hashes table by table, so a
  restore made right after a capture can be proven identical.
* The restored file is a verification artifact. Putting it in front of the
  standby, or merging anything back into the primary, is a separately approved
  step; changes made on the standby are not written back before they are checked.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import io
import json
import os
import re
import sqlite3
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
_NAME = re.compile(r"queue-b-(\d{8}T\d{6}Z)\.cbe1\Z")


_LOADED: list = []


def _snapshot():
    if _LOADED:
        return _LOADED[0]
    spec = importlib.util.spec_from_file_location("_queue_b_snapshot_for_restore", HERE / "queue_b_snapshot.py")
    if spec is None or spec.loader is None:
        raise RuntimeError("snapshot module missing")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    _LOADED.append(module)
    return module


def table_hashes(db: sqlite3.Connection, tables) -> dict[str, str]:
    """A stable per-table digest of every row, independent of row order."""
    result = {}
    for table in tables:
        if table == "sqlite_sequence":
            continue
        rows = sorted(
            json.dumps(list(row), default=repr, sort_keys=True)
            for row in db.execute('SELECT * FROM "' + table.replace('"', '""') + '"')
        )
        result[table] = hashlib.sha256("\n".join(rows).encode("utf-8")).hexdigest()
    return result


def restore_check(stored: Path, out: Path, *, key: bytes, key_id: str,
                  crypto=None, source_db: Path | None = None) -> dict:
    snap = _snapshot()
    match = _NAME.fullmatch(stored.name)
    if match is None:
        raise snap.SnapshotRefused("stored_name_invalid")
    backup_id = match.group(1)
    crypto = crypto or snap._crypto_module()
    if out.exists():
        raise snap.SnapshotRefused("restore_target_exists")
    plain, used = crypto.decrypt_payload(
        stored.read_bytes(), key, snap.SERVICE, backup_id, expected_key_id=key_id)
    if used != key_id:
        raise snap.SnapshotRefused("key_id_mismatch")
    try:
        with zipfile.ZipFile(io.BytesIO(plain)) as archive:
            entries = archive.namelist()
            markers = [x for x in entries if x.startswith("deleted-accounts/")]
            if (len(entries) != len(set(entries))
                    or set(entries) != {snap.DB_ENTRY, "manifest.json", *markers}
                    or any(not snap._MARKER.fullmatch(x[len("deleted-accounts/"):]) for x in markers)):
                raise snap.SnapshotRefused("bundle_entries_invalid")
            manifest = json.loads(archive.read("manifest.json"))
            body = archive.read(snap.DB_ENTRY)
    except (ValueError, KeyError, zipfile.BadZipFile):
        raise snap.SnapshotRefused("bundle_integrity_failed") from None
    if (manifest.get("schema") != snap.SCHEMA or manifest.get("backup_id") != backup_id
            or manifest.get("tombstone_count") != len(markers)):
        raise snap.SnapshotRefused("manifest_invalid")
    out.parent.mkdir(parents=True, exist_ok=True)
    handle = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(handle, "wb") as writer:
        writer.write(body)
        writer.flush()
        os.fsync(writer.fileno())
    restored = sqlite3.connect("file:" + out.resolve().as_posix() + "?mode=ro", uri=True)
    try:
        snap._check(restored)
        if snap._tables(restored) != set(snap.B_TABLES):
            raise snap.SnapshotRefused("table_set_mismatch")
        counts = snap._counts(restored)
        if counts != manifest.get("counts"):
            raise snap.SnapshotRefused("row_count_mismatch")
        hashes = table_hashes(restored, snap.B_TABLES)
    finally:
        restored.close()
    os.chmod(out, 0o400)
    report = {"backup_id": backup_id, "tombstones": len(markers), "counts": counts,
              "integrity": "ok", "table_hashes": hashes}
    if source_db is not None:
        source = sqlite3.connect("file:" + source_db.resolve().as_posix() + "?mode=ro", uri=True)
        try:
            source_hashes = table_hashes(source, snap.B_TABLES)
        finally:
            source.close()
        report["identical_to_source"] = {
            table: source_hashes.get(table) == digest for table, digest in hashes.items()}
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("stored", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--source-db", type=Path)
    args = parser.parse_args(argv)
    snap = _snapshot()
    try:
        crypto = snap._crypto_module()
        key_file = Path(os.environ.get("COM2_OFFSITE_KEY_FILE", ""))
        key_id = os.environ.get("COM2_OFFSITE_KEY_ID", "").strip()
        if not key_file.is_file() or not key_id:
            raise snap.SnapshotRefused("key_material_missing")
        key = crypto.parse_encryption_key(key_file.read_text(encoding="ascii").strip())
        report = restore_check(args.stored, args.out, key=key, key_id=key_id,
                               crypto=crypto, source_db=args.source_db)
    except snap.SnapshotRefused as exc:
        print("QUEUE_B_RESTORE=FAILED reason=" + str(exc), file=sys.stderr)
        return 1
    except Exception:
        print("QUEUE_B_RESTORE=FAILED reason=unexpected", file=sys.stderr)
        return 1
    print("QUEUE_B_RESTORE=OK " + json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

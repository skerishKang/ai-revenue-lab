#!/usr/bin/env python3
"""Daily snapshot of the COM2 Chat SQLite database. Counts and hashes only.

The copy is SQLite's online backup taken inside one read transaction of the
database, and the rows of the four user-facing tables are counted inside that
same transaction. The copy and the counts are therefore the same moment, while
the service keeps writing: in WAL mode a reader never blocks a writer. (The
earlier VACUUM INTO counted the live database only after the copy had ended,
so a message written during the copy failed a good snapshot.)

The copy is written under a hidden ".partial" name that neither the rotation
below nor the offsite upload ever picks up. It is opened again and verified:
integrity_check, the same tables and indexes, and the same row counts as the
snapshot. Only a verified copy is flushed to disk and renamed into place, and
only then does rotation remove older backups. A run that fails at any step
leaves no file that looks like a backup, and the next run clears what a killed
run left behind.
"""
import argparse
import datetime as dt
import os
import sqlite3
from pathlib import Path

TABLES = ("users", "conversations", "messages", "projects")
PARTIAL_PREFIX = ".chat-"
PARTIAL_SUFFIX = ".partial"


class SnapshotFailed(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _counts(connection: sqlite3.Connection) -> dict[str, int]:
    counts = {}
    for table in TABLES:
        try:
            counts[table] = connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        except sqlite3.DatabaseError:
            counts[table] = -1
    return counts


def _schema(connection: sqlite3.Connection) -> list[tuple[str, str]]:
    return [tuple(row) for row in connection.execute(
        "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name")]


def _leftovers(path: Path) -> list[Path]:
    return [path] + [path.with_name(path.name + tail) for tail in ("-journal", "-wal", "-shm")]


def _remove(path: Path) -> None:
    for item in _leftovers(path):
        item.unlink(missing_ok=True)


def _fsync(path: Path, *, directory: bool = False) -> None:
    if directory and os.name == "nt":
        return  # no directory handle to flush there; the host is Linux
    descriptor = os.open(path, os.O_RDONLY if directory else os.O_RDWR)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def take_copy(db_path: Path, partial: Path) -> tuple[dict[str, int], list[tuple[str, str]]]:
    """Copy the database at one moment; return that moment's row counts and schema."""
    source = sqlite3.connect(str(db_path), timeout=20, isolation_level=None)
    try:
        source.execute("PRAGMA query_only = 1")
        source.execute("BEGIN")
        # The first read fixes the snapshot; the backup below reads from it.
        counts = _counts(source)
        schema = _schema(source)
        target = sqlite3.connect(str(partial), isolation_level=None)
        try:
            source.backup(target)
            # One self-contained file, like the VACUUM INTO copies before it.
            target.execute("PRAGMA journal_mode = DELETE")
        finally:
            target.close()
        source.execute("COMMIT")
    finally:
        source.close()
    return counts, schema


def check_copy(partial: Path, counts: dict[str, int], schema: list[tuple[str, str]]) -> str | None:
    """Why the copy is not a good backup of that moment, or None."""
    copy = sqlite3.connect(f"file:{partial.as_posix()}?mode=ro", uri=True)
    try:
        if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            return "integrity"
        if _schema(copy) != schema:
            return "schema"
        if _counts(copy) != counts:
            return "counts"
    finally:
        copy.close()
    return None


def snapshot(db_path: Path, dest_dir: Path, keep: int) -> dict:
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dest_dir.mkdir(parents=True, exist_ok=True)
    for stale in dest_dir.glob(PARTIAL_PREFIX + "*" + PARTIAL_SUFFIX + "*"):
        stale.unlink(missing_ok=True)  # what a killed run left
    target = dest_dir / f"chat-{stamp}.sqlite3"
    partial = dest_dir / f"{PARTIAL_PREFIX}{stamp}.sqlite3{PARTIAL_SUFFIX}"
    try:
        try:
            counts, schema = take_copy(db_path, partial)
        except (sqlite3.Error, OSError) as exc:
            raise SnapshotFailed("copy_failed") from exc
        problem = check_copy(partial, counts, schema)
        if problem is not None:
            raise SnapshotFailed("unverifiable_snapshot")
        _fsync(partial)
        os.replace(partial, target)
        _fsync(dest_dir, directory=True)
    finally:
        _remove(partial)

    backups = sorted(dest_dir.glob("chat-*.sqlite3"))
    removed = 0
    for stale in backups[:-keep] if keep > 0 else []:
        stale.unlink()
        removed += 1
    return {"file": target.name, "counts": counts, "removed": removed}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("--dest", required=True)
    parser.add_argument("--keep", type=int, default=7)
    args = parser.parse_args(argv)
    db_path = Path(args.db)
    if not db_path.is_file():
        print("CHAT_COM2_BACKUP=SKIPPED reason=database_absent", flush=True)
        return 0
    try:
        result = snapshot(db_path, Path(args.dest), args.keep)
    except SnapshotFailed as failure:
        raise SystemExit(f"CHAT_COM2_BACKUP=FAIL reason={failure.reason}")
    rows = " ".join(f"{name}={count}" for name, count in result["counts"].items())
    print(f"CHAT_COM2_BACKUP=PASS file={result['file']} removed={result['removed']} {rows}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""#9422: opt-in encrypted B-only queue snapshot; no plaintext disk artifacts."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote
import hashlib
import importlib.util
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import zipfile

ENABLE = "PADIEM_MESH_QUEUE_B_SNAPSHOT_ENABLED"
SERVICE = "mesh-queue-b"
SCHEMA = "padiem_queue_b_snapshot/v1"
DB_ENTRY = "queue-b.sqlite3"
B_TABLES = (
    "pc_device_links", "pc_helper_registration", "pc_helper_rollout",
    "pc_helper_rollout_outcomes", "pc_install_tokens", "pc_pairing_codes",
    "pc_search_cursor", "queue_copy_snapshot", "queue_schema_applied",
    "sqlite_sequence",
)
MAX_PACKET_BYTES = 64 * 1024 * 1024
MAX_MARKER_BYTES = 1024 * 1024
_MARKER = re.compile(r"[0-9a-f]{64}\.marker\Z")
_BACKUP_ID = re.compile(r"\d{8}T\d{6}Z\Z")


class SnapshotRefused(Exception):
    """Safe, non-sensitive failure code."""


def _quote(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def _tables(db: sqlite3.Connection) -> set[str]:
    return set(row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"))


def _counts(db: sqlite3.Connection) -> dict[str, int]:
    return {
        table: db.execute(
            ("SELECT COUNT(*) FROM sqlite_sequence WHERE name IN (%s)"
             % ",".join("?" for _ in B_TABLES[:-1]))
            if table == "sqlite_sequence" else
            "SELECT COUNT(*) FROM " + _quote(table),
            B_TABLES[:-1] if table == "sqlite_sequence" else (),
        ).fetchone()[0]
        for table in B_TABLES
    }


def _check(db: sqlite3.Connection) -> None:
    if [row[0] for row in db.execute("PRAGMA integrity_check")] != ["ok"]:
        raise SnapshotRefused("integrity_check_failed")


def b_only_sqlite(source_path: Path) -> tuple[bytes, dict[str, int]]:
    """Capture a WAL-consistent online backup, then copy ONLY B tables in memory.

    Never mutate the captured backup: some SQLite builds cannot safely
    re-check it after dropping tables from a WAL-origin snapshot. A separate
    memory-only projection also preserves all B indexes without A data.
    """
    if not source_path.is_file():
        raise SnapshotRefused("source_missing")
    src = sqlite3.connect("file:" + quote(str(source_path), safe="/:") + "?mode=ro",
                          uri=True, timeout=10)
    captured = sqlite3.connect(":memory:")
    projected = sqlite3.connect(":memory:")
    try:
        src.execute("PRAGMA query_only=ON")
        src.backup(captured, pages=256, sleep=0.05)
        _check(captured)
        if not set(B_TABLES).issubset(_tables(captured)):
            raise SnapshotRefused("b_table_missing")
        expected = _counts(captured)

        # Explicit CREATE statements retain column types, keys, constraints
        # and defaults. No A table exists in the projected database.
        names = B_TABLES[:-1]
        placeholders = ",".join("?" for _ in names)
        tables = captured.execute(
            "SELECT name,sql FROM sqlite_master WHERE type='table' "
            "AND name IN (" + placeholders + ") ORDER BY name", names,
        ).fetchall()
        if len(tables) != len(names) or any(not sql for _, sql in tables):
            raise SnapshotRefused("b_schema_missing")
        projected.execute("PRAGMA foreign_keys=OFF")
        for _, sql in tables:
            projected.execute(sql)
        for name in names:
            columns = [
                row[1] for row in captured.execute(
                    "PRAGMA table_xinfo(" + _quote(name) + ")"
                ) if row[6] == 0
            ]
            if not columns:
                raise SnapshotRefused("b_columns_missing")
            column_sql = ",".join(map(_quote, columns))
            binds = ",".join("?" for _ in columns)
            select_sql = "SELECT " + column_sql + " FROM " + _quote(name)
            insert_sql = (
                "INSERT INTO " + _quote(name) + "(" + column_sql + ")"
                " VALUES (" + binds + ")"
            )
            projected.executemany(insert_sql, captured.execute(select_sql))
        if "sqlite_sequence" not in _tables(projected):
            # SQLite forbids creating sqlite_sequence directly. A temporary
            # AUTOINCREMENT table creates that internal table in memory.
            projected.execute(
                "CREATE TABLE __b_sequence_init(id INTEGER PRIMARY KEY AUTOINCREMENT)"
            )
            projected.execute("DROP TABLE __b_sequence_init")
        seq = captured.execute(
            "SELECT name,seq FROM sqlite_sequence WHERE name IN ("
            + placeholders + ")", names,
        ).fetchall()
        projected.execute("DELETE FROM sqlite_sequence")
        projected.executemany(
            "INSERT INTO sqlite_sequence(name,seq) VALUES (?,?)", seq
        )
        for (sql,) in captured.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' "
            "AND tbl_name IN (" + placeholders + ") AND sql IS NOT NULL "
            "ORDER BY name", names,
        ):
            projected.execute(sql)
        projected.commit()
        _check(projected)
        if _tables(projected) != set(B_TABLES) or _counts(projected) != expected:
            raise SnapshotRefused("projection_mismatch")
        body = projected.serialize()
        verify = sqlite3.connect(":memory:")
        try:
            verify.deserialize(body)
            _check(verify)
            if _tables(verify) != set(B_TABLES) or _counts(verify) != expected:
                raise SnapshotRefused("serialize_mismatch")
        finally:
            verify.close()
        return body, expected
    except sqlite3.Error:
        raise SnapshotRefused("sqlite_snapshot_error") from None
    finally:
        projected.close()
        captured.close()
        src.close()

def _markers(folder: Path) -> list[tuple[str, bytes]]:
    """Account deletion tombstones are inside the same encrypted envelope."""
    if not folder.is_dir() or folder.is_symlink():
        raise SnapshotRefused("tombstone_directory_missing")
    items = []
    for path in sorted(folder.iterdir()):
        if path.is_symlink() or not path.is_file() or not _MARKER.fullmatch(path.name):
            raise SnapshotRefused("tombstone_entry_invalid")
        if path.stat().st_size > MAX_MARKER_BYTES:
            raise SnapshotRefused("tombstone_entry_oversize")
        items.append(("deleted-accounts/" + path.name, path.read_bytes()))
    return items


def _crypto_module():
    # Source-tree test and the already installed offsite crypto are supported.
    # The standalone deployed sender has a different parent directory than
    # the source checkout and must not guess a repo root.
    candidates = (
        Path(__file__).resolve().parents[2] / "scripts/ops/com2_backup.py",
        Path("/opt/padiem/offsite-backup/com2_backup.py"),
    )
    path = next((candidate for candidate in candidates if candidate.is_file()), None)
    if path is None:
        raise SnapshotRefused("crypto_module_missing")
    spec = importlib.util.spec_from_file_location("_queue_b_offsite_crypto", path)
    if spec is None or spec.loader is None:
        raise SnapshotRefused("crypto_module_missing")
    obj = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = obj
    spec.loader.exec_module(obj)
    return obj


def _verify_archive(plain: bytes, expected: dict[str, int], marker_count: int) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(plain)) as archive:
            entries = archive.namelist()
            allowed = {DB_ENTRY, "manifest.json"}
            if len(entries) != len(set(entries)) or not allowed.issubset(entries):
                raise SnapshotRefused("bundle_invalid")
            marker_names = [x for x in entries if x.startswith("deleted-accounts/")]
            if len(marker_names) != marker_count or any(
                not _MARKER.fullmatch(x[len("deleted-accounts/"):]) for x in marker_names
            ) or set(entries) != allowed | set(marker_names):
                raise SnapshotRefused("bundle_entries_invalid")
            manifest = json.loads(archive.read("manifest.json"))
            if manifest.get("schema") != SCHEMA or manifest.get("counts") != expected:
                raise SnapshotRefused("bundle_manifest_invalid")
            probe = sqlite3.connect(":memory:")
            try:
                probe.deserialize(archive.read(DB_ENTRY))
                _check(probe)
                if _tables(probe) != set(B_TABLES) or _counts(probe) != expected:
                    raise SnapshotRefused("bundle_rows_invalid")
            finally:
                probe.close()
    except (ValueError, KeyError, zipfile.BadZipFile, sqlite3.Error):
        raise SnapshotRefused("bundle_integrity_failed") from None


def encrypted_packet(db: Path, marker_dir: Path, *,
                     crypto, key: bytes, key_id: str, backup_id: str) -> tuple[bytes, str]:
    if not _BACKUP_ID.fullmatch(backup_id):
        raise SnapshotRefused("backup_id_invalid")
    data, counts = b_only_sqlite(db)
    markers = _markers(marker_dir)
    output = io.BytesIO()
    with zipfile.ZipFile(output, mode="w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr(DB_ENTRY, data)
        archive.writestr("manifest.json", json.dumps(
            {"schema": SCHEMA, "counts": counts, "backup_id": backup_id,
             "tombstone_count": len(markers)}, sort_keys=True))
        for name, value in markers:
            archive.writestr(name, value)
    plain = output.getvalue()
    cipher = crypto.encrypt_payload(plain, key, key_id, SERVICE, backup_id)
    # Authenticated round-trip AND post-encryption SQLite integrity/row counts.
    recovered, used_key_id = crypto.decrypt_payload(
        cipher, key, SERVICE, backup_id, expected_key_id=key_id)
    if recovered != plain or used_key_id != key_id:
        raise SnapshotRefused("encryption_roundtrip_failed")
    _verify_archive(recovered, counts, len(markers))
    digest = hashlib.sha256(cipher).hexdigest()
    header = json.dumps({"schema": SCHEMA, "backup_id": backup_id,
                         "sha256": digest}, separators=(",", ":"), sort_keys=True)
    packet = header.encode("ascii") + b"\n" + cipher
    if len(packet) > MAX_PACKET_BYTES:
        raise SnapshotRefused("snapshot_oversize")
    return packet, digest


def send_if_enabled(env: dict[str, str], *, runner=subprocess.run, crypto=None) -> str:
    """No database, secret, subprocess or network access while disabled."""
    setting = env.get(ENABLE, "")
    if setting in ("", "0"):
        return "QUEUE_B_SNAPSHOT=DISABLED"
    if setting != "1":
        raise SnapshotRefused("enable_setting_invalid")
    crypto = crypto or _crypto_module()
    db = Path(env.get("MESH_QUEUE_DB_PATH") or "/opt/padiem/mesh-queue/queue.sqlite3")
    output = Path(env.get("PADIEM_OUTPUT_STORE_DIR") or str(db.parent / "pc-outputs"))
    key_file = Path(env.get("COM2_OFFSITE_KEY_FILE") or "/etc/padiem/offsite-backup.key")
    key_id = env.get("COM2_OFFSITE_KEY_ID", "").strip()
    ssh_key = Path(env.get("PADIEM_MESH_HEARTBEAT_SSH_KEY") or
                   "/root/.ssh/mesh_heartbeat_ed25519")
    known = Path(env.get("PADIEM_MESH_HEARTBEAT_KNOWN_HOSTS") or "/root/.ssh/known_hosts")
    host = env.get("PADIEM_MESH_ORACLE_HOST", "").strip()
    user = env.get("PADIEM_MESH_ORACLE_USER", "ubuntu").strip()
    if not (key_file.is_file() and ssh_key.is_file() and known.is_file()):
        raise SnapshotRefused("credential_file_missing")
    if not host or not re.fullmatch(r"[a-z_][a-z0-9_-]*", user):
        raise SnapshotRefused("standby_destination_missing")
    if not key_id:
        raise SnapshotRefused("offsite_key_id_missing")
    try:
        secret = crypto.parse_encryption_key(key_file.read_text(encoding="ascii").strip())
        packet, digest = encrypted_packet(
            db, output / "deleted-accounts",
            crypto=crypto, key=secret, key_id=key_id,
            backup_id=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
        )
        answer = runner(
            ["/usr/bin/ssh", "-i", str(ssh_key),
             "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
             "-o", "StrictHostKeyChecking=yes",
             "-o", "UserKnownHostsFile=" + str(known),
             "-o", "ConnectTimeout=10", "-o", "LogLevel=ERROR",
             f"{user}@{host}", "queue-b-snapshot-v1"],
            input=packet, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=45, check=False,
        )
    except (OSError, UnicodeError, ValueError, subprocess.TimeoutExpired):
        raise SnapshotRefused("snapshot_transfer_failed") from None
    if answer.returncode != 0 or (answer.stdout or b"").strip() != (
        b"QUEUE_B_STORED " + digest.encode("ascii")
    ):
        raise SnapshotRefused("receiver_not_verified")
    return "QUEUE_B_SNAPSHOT=OK"


def main() -> int:
    try:
        print(send_if_enabled(dict(os.environ)))
        return 0
    except SnapshotRefused as exc:
        print("QUEUE_B_SNAPSHOT=FAILED reason=" + str(exc), file=sys.stderr)
        return 1
    except Exception:
        print("QUEUE_B_SNAPSHOT=FAILED reason=unexpected", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

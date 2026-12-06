"""#9422: a stored B-only snapshot restores, verifies and never replaces anything."""
from __future__ import annotations

import importlib.util
import sqlite3
import sys
from pathlib import Path

import pytest

OPS = Path(__file__).resolve().parents[1]
KEY = b"\x22" * 32
KEY_ID = "restore-test-key"
BACKUP_ID = "20261206T120000Z"


def module(name):
    spec = importlib.util.spec_from_file_location(name, OPS / (name + ".py"))
    obj = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = obj
    spec.loader.exec_module(obj)
    return obj


snapshot = module("queue_b_snapshot")
receiver = module("queue_b_receiver")
restore = module("queue_b_restore_check")
crypto = snapshot._crypto_module()
pytest.importorskip("cryptography")

A_TABLES = (
    "mesh_device_drives", "mesh_device_helper_ready", "mesh_device_presence",
    "oracle_mesh_dispatch", "oracle_mesh_page_result", "oracle_mesh_result_attempts",
    "queue_background_dispatch", "queue_command_admission", "queue_helper_report_inbox",
)


def build_queue(tmp_path):
    db = tmp_path / "queue.sqlite3"
    con = sqlite3.connect(db)
    for table in snapshot.B_TABLES:
        if table == "sqlite_sequence":
            continue
        if table == "pc_device_links":
            con.execute("CREATE TABLE pc_device_links(id INTEGER PRIMARY KEY AUTOINCREMENT, state TEXT)")
            con.executemany("INSERT INTO pc_device_links(state) VALUES (?)",
                            [("active",), ("revoked",), ("paused",)])
        else:
            con.execute("CREATE TABLE " + table + "(value TEXT)")
            con.execute("INSERT INTO " + table + "(value) VALUES (?)", (table + "-row",))
    for table in A_TABLES:
        con.execute("CREATE TABLE " + table + "(value TEXT)")
        con.execute("INSERT INTO " + table + "(value) VALUES ('in-flight')")
    con.commit()
    con.close()
    markers = tmp_path / "pc-outputs" / "deleted-accounts"
    markers.mkdir(parents=True)
    (markers / ("b" * 64 + ".marker")).write_bytes(b"deleted-account")
    return db, markers


def store(tmp_path, db, markers, *, backup_id=BACKUP_ID):
    packet, _ = snapshot.encrypted_packet(
        db, markers, crypto=crypto, key=KEY, key_id=KEY_ID, backup_id=backup_id)
    receiver.store_packet(packet, tmp_path / "standby")
    return tmp_path / "standby" / f"queue-b-{backup_id}.cbe1"


def test_stored_snapshot_restores_identical_b_tables_and_leaves_a_out(tmp_path):
    db, markers = build_queue(tmp_path)
    stored = store(tmp_path, db, markers)
    out = tmp_path / "verify" / "restored.sqlite3"
    report = restore.restore_check(stored, out, key=KEY, key_id=KEY_ID,
                                   crypto=crypto, source_db=db)
    assert report["integrity"] == "ok"
    assert report["tombstones"] == 1
    assert report["counts"]["pc_device_links"] == 3
    assert report["identical_to_source"], report
    assert all(report["identical_to_source"].values())
    con = sqlite3.connect("file:" + out.resolve().as_posix() + "?mode=ro", uri=True)
    try:
        tables = snapshot._tables(con)
        assert tables == set(snapshot.B_TABLES)
        assert not tables.intersection(A_TABLES)
        assert sorted(r[0] for r in con.execute("SELECT state FROM pc_device_links")) == [
            "active", "paused", "revoked"]
    finally:
        con.close()
    assert not (out.stat().st_mode & 0o222) or sys.platform == "win32"


def test_a_changed_source_is_reported_not_hidden(tmp_path):
    db, markers = build_queue(tmp_path)
    stored = store(tmp_path, db, markers)
    live = sqlite3.connect(db)
    live.execute("UPDATE pc_device_links SET state='revoked' WHERE state='active'")
    live.commit()
    live.close()
    report = restore.restore_check(stored, tmp_path / "r.sqlite3", key=KEY, key_id=KEY_ID,
                                   crypto=crypto, source_db=db)
    assert report["identical_to_source"]["pc_device_links"] is False
    assert report["identical_to_source"]["pc_helper_rollout"] is True


def test_an_existing_restore_target_is_never_replaced(tmp_path):
    db, markers = build_queue(tmp_path)
    stored = store(tmp_path, db, markers)
    out = tmp_path / "taken.sqlite3"
    out.write_bytes(b"precious")
    with pytest.raises(restore._snapshot().SnapshotRefused, match="restore_target_exists"):
        restore.restore_check(stored, out, key=KEY, key_id=KEY_ID, crypto=crypto)
    assert out.read_bytes() == b"precious"


def test_wrong_key_wrong_id_wrong_name_and_tampering_are_refused(tmp_path):
    db, markers = build_queue(tmp_path)
    stored = store(tmp_path, db, markers)
    with pytest.raises(Exception):
        restore.restore_check(stored, tmp_path / "a.sqlite3", key=b"\x33" * 32,
                              key_id=KEY_ID, crypto=crypto)
    with pytest.raises(Exception):
        restore.restore_check(stored, tmp_path / "b.sqlite3", key=KEY,
                              key_id="other-key", crypto=crypto)
    renamed = stored.with_name("queue-b-20261206T120001Z.cbe1")
    renamed.write_bytes(stored.read_bytes())
    with pytest.raises(Exception):
        restore.restore_check(renamed, tmp_path / "c.sqlite3", key=KEY,
                              key_id=KEY_ID, crypto=crypto)
    with pytest.raises(restore._snapshot().SnapshotRefused, match="stored_name_invalid"):
        restore.restore_check(tmp_path / "other.bin", tmp_path / "d.sqlite3",
                              key=KEY, key_id=KEY_ID, crypto=crypto)
    damaged = bytearray(stored.read_bytes())
    damaged[-1] ^= 0xFF
    stored.chmod(0o600)
    stored.write_bytes(bytes(damaged))
    with pytest.raises(Exception):
        restore.restore_check(stored, tmp_path / "e.sqlite3", key=KEY,
                              key_id=KEY_ID, crypto=crypto)
    assert not list(tmp_path.glob("[a-e].sqlite3"))


def test_command_line_reports_ok_and_fails_closed_without_key_material(tmp_path, monkeypatch, capsys):
    db, markers = build_queue(tmp_path)
    stored = store(tmp_path, db, markers)
    monkeypatch.delenv("COM2_OFFSITE_KEY_FILE", raising=False)
    monkeypatch.delenv("COM2_OFFSITE_KEY_ID", raising=False)
    assert restore.main([str(stored), str(tmp_path / "x.sqlite3")]) == 1
    assert "key_material_missing" in capsys.readouterr().err
    assert not (tmp_path / "x.sqlite3").exists()

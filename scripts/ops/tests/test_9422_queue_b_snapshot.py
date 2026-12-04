"""#9422 encrypted B-only snapshots: no live DB, host or secret access."""
from __future__ import annotations

import importlib.util
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import zipfile

import pytest


OPS = Path(__file__).resolve().parents[1]


def module(name):
    spec = importlib.util.spec_from_file_location(name, OPS / (name + ".py"))
    obj = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = obj
    spec.loader.exec_module(obj)
    return obj


snapshot = module("queue_b_snapshot")
receiver = module("queue_b_receiver")
crypto = snapshot._crypto_module()


A = (
    "mesh_device_drives", "mesh_device_helper_ready", "mesh_device_presence",
    "oracle_mesh_dispatch", "oracle_mesh_page_result",
    "oracle_mesh_result_attempts", "queue_background_dispatch",
    "queue_command_admission", "queue_helper_report_inbox",
)


def fixture(tmp_path):
    db = tmp_path / "queue.sqlite3"
    connection = sqlite3.connect(db)
    for table in snapshot.B_TABLES:
        if table == "sqlite_sequence":
            continue
        if table == "pc_device_links":
            connection.execute(
                "CREATE TABLE pc_device_links("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, state TEXT)"
            )
            connection.execute("INSERT INTO pc_device_links(state) VALUES ('active')")
        else:
            connection.execute("CREATE TABLE " + table + "(value TEXT)")
            connection.execute("INSERT INTO " + table + "(value) VALUES (?)", ("sample",))
    for table in A:
        connection.execute("CREATE TABLE " + table + "(value TEXT)")
        connection.execute("INSERT INTO " + table + "(value) VALUES ('temporary')")
    connection.commit()
    connection.close()
    markers = tmp_path / "pc-outputs" / "deleted-accounts"
    markers.mkdir(parents=True)
    (markers / ("a" * 64 + ".marker")).write_bytes(b"delete-marker-secret")
    return db, markers


def test_flag_is_off_before_any_db_key_or_network(tmp_path):
    def forbidden(*args, **kwargs):
        raise AssertionError("disabled snapshot accessed transport")
    assert snapshot.send_if_enabled({}, runner=forbidden) == "QUEUE_B_SNAPSHOT=DISABLED"
    assert snapshot.send_if_enabled({snapshot.ENABLE: "0"}, runner=forbidden) == (
        "QUEUE_B_SNAPSHOT=DISABLED"
    )
    with pytest.raises(snapshot.SnapshotRefused, match="enable_setting_invalid"):
        snapshot.send_if_enabled({snapshot.ENABLE: "yes"}, runner=forbidden)
    assert list(tmp_path.iterdir()) == []


def test_snapshot_contains_exactly_b_and_deletion_tombstones(tmp_path):
    pytest.importorskip("cryptography")
    db, markers = fixture(tmp_path)
    key = b"\x11" * 32
    packet, digest = snapshot.encrypted_packet(
        db, markers, crypto=crypto, key=key,
        key_id="test-key", backup_id="20261204T120000Z",
    )
    _, cipher, parsed = receiver.unpack_packet(packet)
    assert parsed == digest
    assert cipher.startswith(receiver.MAGIC)
    plaintext, _ = crypto.decrypt_payload(
        cipher, key, snapshot.SERVICE, "20261204T120000Z",
        expected_key_id="test-key",
    )
    with zipfile.ZipFile(io.BytesIO(plaintext)) as bundle:
        con = sqlite3.connect(":memory:")
        try:
            con.deserialize(bundle.read(snapshot.DB_ENTRY))
            tables = snapshot._tables(con)
            assert tables == set(snapshot.B_TABLES)
            assert not tables.intersection(A)
            assert list(con.execute("PRAGMA integrity_check")) == [("ok",)]
            assert snapshot._counts(con)["pc_device_links"] == 1
            assert snapshot._counts(con)["sqlite_sequence"] == 1
            assert snapshot._counts(con)["queue_schema_applied"] == 1
        finally:
            con.close()
        assert bundle.read("deleted-accounts/" + "a" * 64 + ".marker") == (
            b"delete-marker-secret"
        )
        assert json.loads(bundle.read("manifest.json"))["tombstone_count"] == 1
    assert not list(tmp_path.rglob("*.cbe1"))
    assert not list(tmp_path.rglob("*.zip"))



def test_live_wal_rows_are_included_consistently(tmp_path):
    """The online backup API includes committed, uncheckpointed WAL rows."""
    db, _markers = fixture(tmp_path)
    writer = sqlite3.connect(db)
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute(
            "INSERT INTO pc_helper_rollout(value) VALUES (?)",
            ("committed-in-wal",),
        )
        writer.commit()
        assert Path(str(db) + "-wal").is_file()
        data, counts = snapshot.b_only_sqlite(db)
        assert counts["pc_helper_rollout"] == 2
        restore = sqlite3.connect(":memory:")
        try:
            restore.deserialize(data)
            assert snapshot._counts(restore)["pc_helper_rollout"] == 2
        finally:
            restore.close()
    finally:
        writer.close()

def test_corrupt_source_never_reaches_sender(tmp_path):
    db, markers = fixture(tmp_path)
    connection = sqlite3.connect(db)
    connection.execute("DROP TABLE pc_install_tokens")
    connection.commit()
    connection.close()
    with pytest.raises(snapshot.SnapshotRefused, match="b_table_missing"):
        snapshot.encrypted_packet(
            db, markers, crypto=crypto, key=b"\x11" * 32,
            key_id="test-key", backup_id="20261204T120001Z",
        )


def test_integrity_failure_does_not_encrypt_or_send(tmp_path, monkeypatch):
    db, markers = fixture(tmp_path)
    sent = []
    monkeypatch.setattr(snapshot, "_check",
                        lambda db: (_ for _ in ()).throw(
                            snapshot.SnapshotRefused("integrity_check_failed")
                        ))
    with pytest.raises(snapshot.SnapshotRefused, match="integrity_check_failed"):
        snapshot.encrypted_packet(
            db, markers, crypto=crypto, key=b"\x11" * 32,
            key_id="test-key", backup_id="20261204T120002Z",
        )
    assert not sent


def test_sender_reuses_heartbeat_identity_and_receiver_ack(tmp_path):
    pytest.importorskip("cryptography")
    db, markers = fixture(tmp_path)
    key_file = tmp_path / "key"
    key_file.write_text("11" * 32)
    key = tmp_path / "existing-heartbeat-key"
    key.write_bytes(b"synthetic")
    known = tmp_path / "known_hosts"
    known.write_bytes(b"synthetic")
    seen = []
    def run(argv, **kwargs):
        seen.append((argv, kwargs))
        digest = receiver.unpack_packet(kwargs["input"])[2]
        return subprocess.CompletedProcess(argv, 0,
                                           stdout=("QUEUE_B_STORED " + digest).encode())
    env = {
        snapshot.ENABLE: "1",
        "MESH_QUEUE_DB_PATH": str(db),
        "PADIEM_OUTPUT_STORE_DIR": str(markers.parent),
        "COM2_OFFSITE_KEY_FILE": str(key_file),
        "COM2_OFFSITE_KEY_ID": "test-key",
        "PADIEM_MESH_HEARTBEAT_SSH_KEY": str(key),
        "PADIEM_MESH_HEARTBEAT_KNOWN_HOSTS": str(known),
        "PADIEM_MESH_ORACLE_HOST": "standby.example.test",
        "PADIEM_MESH_ORACLE_USER": "standby",
    }
    assert snapshot.send_if_enabled(env, runner=run, crypto=crypto) == "QUEUE_B_SNAPSHOT=OK"
    assert len(seen) == 1
    args, kw = seen[0]
    assert args[-1] == "queue-b-snapshot-v1"
    assert args[args.index("-i") + 1] == str(key)
    assert kw["stderr"] == subprocess.DEVNULL
    assert b"delete-marker-secret" not in kw["input"]
    assert b"active" not in kw["input"]



def test_integrity_refusal_makes_zero_ssh_calls(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    db, markers = fixture(tmp_path)
    secret = tmp_path / "key"
    secret.write_text("11" * 32)
    ssh_key = tmp_path / "existing-heartbeat-key"
    ssh_key.write_bytes(b"synthetic")
    known = tmp_path / "known_hosts"
    known.write_bytes(b"synthetic")
    calls = []
    def forbidden(*args, **kwargs):
        calls.append(True)
        raise AssertionError("corrupt snapshots must not reach SSH")
    env = {
        snapshot.ENABLE: "1",
        "MESH_QUEUE_DB_PATH": str(db),
        "PADIEM_OUTPUT_STORE_DIR": str(markers.parent),
        "COM2_OFFSITE_KEY_FILE": str(secret),
        "COM2_OFFSITE_KEY_ID": "test-key",
        "PADIEM_MESH_HEARTBEAT_SSH_KEY": str(ssh_key),
        "PADIEM_MESH_HEARTBEAT_KNOWN_HOSTS": str(known),
        "PADIEM_MESH_ORACLE_HOST": "standby.example.test",
        "PADIEM_MESH_ORACLE_USER": "standby",
    }
    monkeypatch.setattr(snapshot, "_check",
                        lambda _: (_ for _ in ()).throw(
                            snapshot.SnapshotRefused("integrity_check_failed")))
    with pytest.raises(snapshot.SnapshotRefused, match="integrity_check_failed"):
        snapshot.send_if_enabled(env, runner=forbidden, crypto=crypto)
    assert calls == []

def test_standby_stores_only_ciphertext_and_prevents_overwrite(tmp_path):
    pytest.importorskip("cryptography")
    db, markers = fixture(tmp_path)
    packet, digest = snapshot.encrypted_packet(
        db, markers, crypto=crypto, key=b"\x22" * 32,
        key_id="test-key", backup_id="20261204T120003Z",
    )
    destination = tmp_path / "standby"
    assert receiver.store_packet(packet, destination) == "QUEUE_B_STORED " + digest
    paths = list(destination.iterdir())
    assert len(paths) == 1 and paths[0].suffix == ".cbe1"
    stored = paths[0].read_bytes()
    assert stored.startswith(receiver.MAGIC)
    assert b"delete-marker-secret" not in stored
    assert receiver.store_packet(packet, destination) == "QUEUE_B_STORED " + digest
    with pytest.raises(receiver.ReceiverRefused, match="transit_checksum_mismatch"):
        receiver.store_packet(packet + b"corrupt", destination)
    assert stored == paths[0].read_bytes()

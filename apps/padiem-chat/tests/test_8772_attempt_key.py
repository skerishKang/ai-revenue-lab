"""#8772 follow-up: the attempt key is the same on every host.

A refresh keys its attempt on the updater source digest, the key the auto lane
already uses. Any other command keys on command_identity(), which replaces each
gzip payload by the hash of the script it carries. gzip bytes depend on the host's
zlib, so the old key (the hash of the whole command text) differed from host to
host: a stopped row written by one host blocked the same template everywhere else.
"""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import sqlite3

from app import pc_helper_update
from app.d1_sqlite import SqliteD1
from app.pc_helper_maintenance import MaintenanceAttemptStore, attempt_key
from app.pc_helper_registration import SOURCE_SHA256, command_identity, registration_command

#: The same value on Windows Python 3.11 (zlib 1.2.12), Windows Python 3.13 (zlib 1.3.1)
#: and Linux Python 3.12 (zlib 1.3) for the repository's refresh command.
#: #9496: recomputed on purpose when the fixed command gained the check that the existing updater task belongs
#: to SYSTEM, and again when the pinned updater (UPDATER_SHA256) began to read its install record as UTF-8, when it began to restore a broken one
#: and when it began to go by the owner's choice for a paired release, and to give an earlier installer's helper task its
#: minute; it is the same value on Python 3.11 and 3.13.
PINNED_IDENTITY = "9cc6c56e41e2a4d759f92a639bcddc0b9faee184cef210e1c3fc47c9d62d0e9e"
DEVICE = "8772" + "x" * 60
OTHER_DEVICE = "8772" + "y" * 60
_TABLE = (
    "CREATE TABLE pc_helper_auto_attempts (device_id TEXT NOT NULL, source_sha256 TEXT NOT NULL, "
    "attempts INTEGER NOT NULL DEFAULT 0, stopped INTEGER NOT NULL DEFAULT 0, last_reason TEXT, "
    "updated_at TEXT NOT NULL, PRIMARY KEY (device_id, source_sha256))"
)


def _store_with_rows(rows):
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute(_TABLE)
    for device, key, stopped, reason in rows:
        conn.execute(
            "INSERT INTO pc_helper_auto_attempts (device_id, source_sha256, attempts, stopped, "
            "last_reason, updated_at) VALUES (?,?,1,?,?,'2026-11-30T19:02:01.316Z')",
            (device, key, stopped, reason))
    return MaintenanceAttemptStore(SqliteD1(conn))


def _reservable(store, device, key):
    return asyncio.run(store.reservable(device_id=device, source_sha256=key))


def test_a_refresh_keys_on_the_updater_source_digest():
    assert SOURCE_SHA256 == hashlib.sha256(pc_helper_update.helper_update_script().encode("utf-8")).hexdigest()
    assert attempt_key("refresh", registration_command()) == SOURCE_SHA256


def test_the_identity_of_the_refresh_command_is_pinned_across_hosts():
    assert command_identity(registration_command()) == PINNED_IDENTITY


def test_the_same_template_gives_the_same_key_every_time():
    first = command_identity(registration_command())
    assert command_identity(registration_command()) == first
    assert attempt_key("install", registration_command()) == attempt_key("install", registration_command())


def test_the_command_has_no_host_dependent_bytes(monkeypatch):
    # #9293: the refresh command carries no compressed script any more, only the pinned SHA-256 and its address, so
    # another host's zlib cannot change a single byte of it.
    original = registration_command()
    real_compress = gzip.compress
    monkeypatch.setattr(gzip, "compress", lambda data, *args, **kwargs: real_compress(data, compresslevel=1, mtime=0))
    other_host = registration_command()
    assert other_host == original
    assert command_identity(other_host) == command_identity(original)


def test_a_changed_pin_changes_the_key(monkeypatch):
    from app import pc_helper_maintenance, pc_helper_registration
    before = command_identity(registration_command())
    monkeypatch.setattr(pc_helper_update, "UPDATER_SHA256", "1" * 64)
    monkeypatch.setattr(pc_helper_registration, "SOURCE_SHA256", "1" * 64)
    monkeypatch.setattr(pc_helper_maintenance, "SOURCE_SHA256", "1" * 64)
    assert command_identity(registration_command()) != before
    assert attempt_key("refresh", registration_command()) == "1" * 64


def test_a_stopped_row_under_the_old_key_does_not_block_the_new_key():
    old_key = hashlib.sha256(registration_command().encode("utf-8")).hexdigest()
    store = _store_with_rows([(DEVICE, old_key, 1, "stopped_contact_or_unknown")])
    assert _reservable(store, DEVICE, attempt_key("refresh", registration_command())) is True


def test_a_stopped_row_under_the_new_key_still_blocks_that_device():
    key = attempt_key("refresh", registration_command())
    store = _store_with_rows([(DEVICE, key, 1, "stopped_contact_or_unknown")])
    assert _reservable(store, DEVICE, key) is False
    assert _reservable(store, OTHER_DEVICE, key) is True

"""#9124 - the server's SYSTEM job judgment on a PC's helper readiness.

Runs the real store on SQLite through the production D1 adapter, with the two readiness migrations.
The judgment is stored beside the readiness, never sent back, and is unsupported when absent, not a
true boolean, or older than the one-hour readiness window. No import from another test module.
"""
from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.d1_sqlite import SqliteD1
from app.mesh_device_drive_store import D1MeshDeviceDriveStore
from app.pc_system_job_capability import SYSTEM_JOB_KEY, system_job_support_sql

ROOT = Path(__file__).resolve().parents[1]
DEVICE = "dev_" + "d" * 24
READY = {"task_present": True, "install_dir_present": True, "pipe_open": True,
         "interactive_session": True, "helper_build": "9f2acb5916c0"}


def _run(coroutine):
    return asyncio.run(asyncio.wait_for(coroutine, 15))


@pytest.fixture
def store():
    connection = sqlite3.connect(":memory:", isolation_level=None)
    connection.row_factory = sqlite3.Row
    for name in ("127_mesh_device_helper_ready.sql", "133_pc_helper_versions.sql"):
        connection.executescript((ROOT / "migrations" / name).read_text(encoding="utf-8"))
    try:
        yield connection, D1MeshDeviceDriveStore(SqliteD1(connection))
    finally:
        connection.close()


def _stamp(moment):
    return moment.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _write(store_pair, state, moment=None):
    _connection, store = store_pair
    received = moment or datetime.now(timezone.utc)
    return _run(store.upsert_helper_ready(device_id=DEVICE, state=state, received_at=received))


def _judged(connection):
    """The SQL predicate other readers will use, evaluated on the stored row."""
    row = connection.execute(
        "SELECT (CASE WHEN " + system_job_support_sql("d") + " THEN 1 ELSE 0 END) AS ok "
        "FROM (SELECT ? AS device_id) AS d", (DEVICE,)).fetchone()
    return bool(row["ok"])


def _stored(connection):
    import json
    return json.loads(connection.execute(
        "SELECT state_json FROM mesh_device_helper_ready WHERE device_id=?", (DEVICE,)).fetchone()[0])


def test_a_report_without_the_key_is_stored_unsupported(store):
    connection, _ = store
    assert _write(store, dict(READY)) is True
    assert _stored(connection)[SYSTEM_JOB_KEY] is False
    assert _judged(connection) is False


def test_a_true_observation_is_stored_supported_and_read_back_without_the_judgment(store):
    connection, instance = store
    state = {**READY, "system_helper_present": True}
    assert _write(store, state) is True
    assert _stored(connection)[SYSTEM_JOB_KEY] is True
    assert _judged(connection) is True
    loaded = _run(instance.load_helper_ready(device_id=DEVICE))
    assert loaded["state"] == state
    assert SYSTEM_JOB_KEY not in loaded["state"]


def test_a_false_observation_is_unsupported(store):
    connection, _ = store
    assert _write(store, {**READY, "system_helper_present": False}) is True
    assert _judged(connection) is False


def test_a_later_report_without_the_key_withdraws_the_judgment(store):
    connection, _ = store
    _write(store, {**READY, "system_helper_present": True})
    assert _judged(connection) is True
    _write(store, dict(READY))
    assert _judged(connection) is False


def test_an_old_report_is_unsupported_at_read_time_but_still_shows(store):
    connection, instance = store
    assert _write(store, {**READY, "system_helper_present": True},
                  moment=datetime.now(timezone.utc) - timedelta(hours=2)) is True
    assert _judged(connection) is False
    assert _run(instance.load_helper_ready(device_id=DEVICE))["state"]["helper_build"] == READY["helper_build"]


def test_a_fresh_report_just_inside_the_window_is_supported(store):
    connection, _ = store
    assert _write(store, {**READY, "system_helper_present": True},
                  moment=datetime.now(timezone.utc) - timedelta(minutes=30)) is True
    assert _judged(connection) is True


def test_no_row_is_unsupported(store):
    connection, _ = store
    assert _judged(connection) is False


def test_the_predicate_only_takes_the_two_known_aliases():
    assert "candidate.device_id" in system_job_support_sql()
    with pytest.raises(ValueError):
        system_job_support_sql("other")

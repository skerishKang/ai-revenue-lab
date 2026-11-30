"""#9124 - the queue can read the server's SYSTEM job judgment, and nothing claims with it yet.

The predicate runs on the queue's own readiness table. A stored supported judgment with a fresh
receipt is true; absent, unsupported, or older than the readiness window is false. No import from
another test module; every call is bounded.
"""
from __future__ import annotations

import json
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CHAT = ROOT.parents[1] / "apps" / "padiem-chat"
sys.path.insert(0, str(CHAT))
sys.path.insert(0, str(ROOT))

from app.d1_sqlite import SqliteD1  # noqa: E402,F401
from app.pc_system_job_capability import SYSTEM_JOB_KEY, system_job_support_sql  # noqa: E402
from schema import apply  # noqa: E402

DEVICE = "dev_" + "d" * 24


def _stamp(moment):
    return moment.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


@pytest.fixture
def queue():
    db = sqlite3.connect(":memory:", isolation_level=None)
    db.row_factory = sqlite3.Row
    apply(db)
    try:
        yield db
    finally:
        db.close()


def _row(db, state, moment):
    db.execute("DELETE FROM mesh_device_helper_ready WHERE device_id=?", (DEVICE,))
    db.execute("INSERT INTO mesh_device_helper_ready (device_id, state_json, received_at) VALUES (?,?,?)",
               (DEVICE, json.dumps(state), _stamp(moment)))


def _readable(db):
    row = db.execute(
        "SELECT (CASE WHEN " + system_job_support_sql("d") + " THEN 1 ELSE 0 END) AS ok "
        "FROM (SELECT ? AS device_id) AS d", (DEVICE,)).fetchone()
    return bool(row["ok"])


NOW = datetime.now(timezone.utc)


def test_a_fresh_supported_judgment_is_readable_by_the_queue(queue):
    _row(queue, {"helper_build": "9f2acb5916c0", SYSTEM_JOB_KEY: True}, NOW)
    assert _readable(queue) is True


@pytest.mark.parametrize("state", [{"helper_build": "9f2acb5916c0"}, {SYSTEM_JOB_KEY: False}, {SYSTEM_JOB_KEY: "true"}])
def test_absent_false_or_odd_judgments_are_not_readable_as_supported(queue, state):
    _row(queue, state, NOW)
    assert _readable(queue) is False


def test_an_old_supported_judgment_is_not_readable_as_supported(queue):
    _row(queue, {SYSTEM_JOB_KEY: True}, NOW - timedelta(hours=2))
    assert _readable(queue) is False


def test_no_row_is_not_supported(queue):
    assert _readable(queue) is False

"""Parallel user PC claims; legacy/SYSTEM keep serial slots."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import sys

import pytest

QUEUE = Path(__file__).resolve().parents[1]
CHAT = QUEUE.parents[1] / "apps" / "padiem-chat"
sys.path[:0] = [str(CHAT), str(QUEUE)]
from app.d1_sqlite import SqliteD1  # noqa: E402
from app.pc_queue_line import line_fields  # noqa: E402
from app.pc_user_parallel_capability import supports_per_job  # noqa: E402
from background_history import QueueHistoryStore  # noqa: E402
from schema import apply  # noqa: E402

def _iso(t):
    return t.isoformat(timespec="milliseconds").replace("+00:00", "Z")

def _run(task):
    return asyncio.run(asyncio.wait_for(task, 10))

@pytest.fixture
def queue():
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.row_factory = sqlite3.Row
    apply(conn)
    try:
        yield conn, QueueHistoryStore(SqliteD1(conn))
    finally:
        conn.close()

def _ready(db, *, version="0.3.0-rc2", age_hours=0):
    stamp = _iso(datetime.now(timezone.utc) - timedelta(hours=age_hours))
    db.execute("INSERT INTO mesh_device_helper_ready "
               "(device_id,state_json,received_at,helper_sha256,helper_version) "
               "VALUES (?,?,?,?,?)",
               ("device-a", json.dumps({"helper_status_present": True,
                                         "supports_per_job": supports_per_job(version)}),
                stamp, "a" * 64, version))

def _stage(db, number, *, user=True, device="device-a", node="node-a", seconds_ago=5):
    now = datetime.now(timezone.utc)
    ident = "dsp_" + format(number, "032x")
    fields = (
        "dispatch_id,user_id,run_id,command_id,tool_request_ref,request_id,"
        "revision_ref,evidence_ref,request_fingerprint,account_ref,workspace_ref,"
        "device_id,binding_ref,node_ref,root_ref,path_relative,file_path,"
        "kind,command_text,state,expires_at,created_at,read_only,user_mode"
    )
    values = (
        ident, "owner", "run" + str(number), "cmd" + str(number),
        "tool" + str(number), "req" + str(number), "rev" + str(number),
        "evid" + str(number), "finger" + str(number), "acct", "ws",
        device, "binding", node, "C:", "demo", "C:/demo",
        "command", "echo demo", "pending", _iso(now + timedelta(minutes=10)),
        _iso(now - timedelta(seconds=seconds_ago)), 0, int(user),
    )
    db.execute("INSERT INTO oracle_mesh_dispatch (" + fields + ") VALUES (" +
               ",".join("?" for _ in values) + ")", values)
    db.execute("INSERT INTO queue_background_dispatch "
               "(dispatch_id,background,job_operation_json) VALUES (?,?,?)",
               (ident, 1, json.dumps({"op": "shell", "detached": False})))
    return ident

def _claim(store, key):
    return _run(store.claim_oracle_mesh_dispatch(
        dispatch_id=key, nonce_sha256="nonce-" + key))

def _line(store, key):
    return _run(store.oracle_mesh_device_line(
        user_id="owner", device_id="device-a", dispatch_id=key))

def test_two_rc2_user_jobs_can_be_claimed_before_either_finishes(queue):
    db, store = queue
    _ready(db)
    a, b = _stage(db, 1, seconds_ago=6), _stage(db, 2)
    assert _claim(store, a) and _claim(store, b)
    answer = _line(store, b)
    assert len(answer["line"]) == 2
    assert all(entry["parallel"] for entry in answer["line"])
    for key in (a, b):
        fields = line_fields(_line(store, key), key, status="running")
        assert fields["queue_position"] == 0 and fields["ahead"] == []
        assert fields["queued_seconds"] is not None

@pytest.mark.parametrize("version,age", [(None, 0), ("0.3.0-rc1", 0), ("0.3.0-rc2", 2)])
def test_old_unknown_and_stale_helpers_stay_serial(queue, version, age):
    db, store = queue
    if version:
        _ready(db, version=version, age_hours=age)
    a, b = _stage(db, 3, seconds_ago=6), _stage(db, 4)
    assert _claim(store, a) and not _claim(store, b)
    fields = line_fields(_line(store, b), b, status="queued")
    assert fields["queue_position"] == 1 and len(fields["ahead"]) == 1

def test_system_blocks_new_user_and_new_user_blocks_system(queue):
    db, store = queue
    _ready(db)
    system, user = _stage(db, 5, user=False), _stage(db, 6)
    assert _claim(store, system) and not _claim(store, user)
    assert line_fields(_line(store, user), user, status="queued")["queue_position"] == 1

def test_user_claim_prevents_system_claim(queue):
    db, store = queue
    _ready(db)
    user, system = _stage(db, 7), _stage(db, 8, user=False)
    assert _claim(store, user) and not _claim(store, system)

@pytest.mark.parametrize("version,parallel", [
    ("0.3.0-rc1", False),
    ("0.3.0-rc2", True),
    ("0.3.0", True),
    ("0.3.1", True),
    ("0.4.0", True),
    ("1.0.0", True),
    ("0.3.0-rc3", True),
    ("0.2.9", False),
    ("0.3.1-beta", False),
    ("0.3.1junk", False),
    ("garbage", False),
])
def test_numeric_release_comparison_controls_real_claims(queue, version, parallel):
    db, store = queue
    _ready(db, version=version)
    first, second = _stage(db, 91), _stage(db, 92)
    assert _claim(store, first)
    assert _claim(store, second) is parallel


def test_server_computes_and_hides_per_job_flag_in_helper_ready(queue):
    from app.mesh_device_drive_store import D1MeshDeviceDriveStore
    db, _ = queue
    store = D1MeshDeviceDriveStore(SqliteD1(db))
    digest = "a" * 64
    for version in ("0.3.0-rc1", "0.3.0-rc2", "0.3.0", "1.0.0"):
        state = {
            "task_present": True, "install_dir_present": True,
            "pipe_open": True, "interactive_session": True,
            "helper_build": digest[:12], "helper_sha256": digest,
            "helper_version": version, "helper_status_present": True,
        }
        assert _run(store.upsert_helper_ready(
            device_id="device-a", state=state, received_at=datetime.now(timezone.utc)))
        raw = json.loads(db.execute(
            "SELECT state_json FROM mesh_device_helper_ready WHERE device_id='device-a'"
        ).fetchone()[0])
        assert raw["supports_per_job"] is supports_per_job(version)
        loaded = _run(store.load_helper_ready(device_id="device-a"))
        assert loaded["state"] == state
        assert "supports_per_job" not in loaded["state"]


def test_more_than_eight_verified_users_are_not_capped(queue):
    db, store = queue
    _ready(db)
    keys = [_stage(db, 20 + i) for i in range(12)]
    assert all(_claim(store, key) for key in keys)
    assert line_fields(_line(store, keys[-1]), keys[-1], status="running")["ahead"] == []

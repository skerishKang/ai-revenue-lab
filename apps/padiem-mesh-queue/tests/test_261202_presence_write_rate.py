"""#261202: the queue stands still every half minute because of the presence beat.

Every poll of every executor worker carries a presence beat, and each recorded beat was one
database commit. The queue process runs its SQL on the serving thread, so the write-ahead log
(checkpointed with an fsync after about a megabyte) filled every half minute and the whole
process waited on the disk for 0.4 s to several seconds while sixteen workers and the Chat
store door queued behind it. These tests drive the real queue app and the real poll route with
sixteen workers and count what reaches the log, then check that a reader on the same loop is
no longer held up by the beats.
"""
from __future__ import annotations

import asyncio
import json
import pathlib
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

QUEUE = pathlib.Path(__file__).resolve().parents[1]
_REPO = QUEUE.parents[1]
for _root in (_REPO / "apps" / "padiem-chat", QUEUE, _REPO / "apps" / "korean-ai-code-agent" / "src"):
    if str(_root) not in sys.path:
        sys.path.insert(0, str(_root))

import pytest  # noqa: E402

from app import oracle_mesh_presence as presence  # noqa: E402
from app.claw_local_access_source import MESH_PRESENCE_MAX_AGE_SECONDS  # noqa: E402
from app.d1_sqlite import SqliteD1  # noqa: E402
from app.mesh_device_presence_store import (  # noqa: E402
    PRESENCE_REWRITE_SECONDS, D1MeshDevicePresenceStore,
)
from app.oracle_mesh_read_return_routes import oracle_mesh_read_poll  # noqa: E402
from schema import apply, open_queue  # noqa: E402
from service import create_app  # noqa: E402

SECRET = "queue-channel-secret-value-261202"
DEVICES = ["pc-device-%d" % n for n in range(1, 5)]
OWNERSHIP = [
    {"account_ref": "acct-%d" % n, "device_id": device, "node_ref": "node-%d" % n,
     "root_ref": "C:", "path_relative": "p.txt", "file_path": "C:/p.txt", "command_exec": True}
    for n, device in enumerate(DEVICES, start=1)
]
WORKERS = 16
STEP = 7.5  # one poll per worker about every 7.5 s: the five second wait plus the round trip
START = datetime(2026, 12, 2, 0, 0, 0, tzinfo=timezone.utc)


class Clock:
    def __init__(self):
        self.seconds = 0.0

    def wall(self):
        # Each reading is a different instant, as it is on a real clock: a receipt written
        # twice with the very same stamp is a no-op page write and would hide the cost.
        self.seconds += 0.001
        return START + timedelta(seconds=self.seconds)


class FakeDateTime(datetime):
    clock = None

    @classmethod
    def now(cls, tz=None):
        return cls.clock.wall() if tz is None else cls.clock.wall().astimezone(tz)


class Headers(dict):
    def get(self, key, default=None):
        return super().get(str(key).lower(), default)


class Request:
    def __init__(self, state, payload):
        self.app = SimpleNamespace(state=state)
        self.headers = Headers({"content-type": "application/json", "x-oracle-mesh-secret": SECRET})
        self._body = json.dumps(payload).encode("utf-8")

    async def body(self):
        return self._body


def _queue(tmp_path, *, rewrite=True):
    connection, database = open_queue(str(tmp_path / "queue.sqlite3"))
    app = create_app(connection=database, channel_secret=SECRET,
                     ownership_map=json.dumps(OWNERSHIP), mode="mesh")
    if not rewrite:
        app.state.mesh_device_presence_store = D1MeshDevicePresenceStore(database)
    return connection, database, app.state


def _frames_in_log(connection):
    """The write-ahead log frames since the last checkpoint reset (one per commit here)."""
    return connection.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()[1]


def _beat(connected):
    return {"presence": [{"device_id": device, "connected": bool(connected.get(device, True))}
                         for device in DEVICES]}


async def _storm(state, clock, seconds, *, connected=None, after_tick=None, yield_each_poll=False):
    for _ in range(int(seconds / STEP)):
        clock.seconds += STEP
        for _worker in range(WORKERS):
            response = await oracle_mesh_read_poll(Request(state, _beat(connected or {})))
            assert response.status_code == 200
            if yield_each_poll:
                await asyncio.sleep(0)
        if after_tick is not None:
            await after_tick()


@pytest.fixture
def clock(monkeypatch):
    holder = Clock()
    FakeDateTime.clock = holder
    monkeypatch.setattr(presence, "datetime", FakeDateTime)
    return holder


def test_sixteen_workers_and_four_pcs_commit_a_receipt_per_pc_every_ten_seconds(tmp_path, clock):
    connection, database, state = _queue(tmp_path)
    connection.execute("PRAGMA wal_autocheckpoint = 0")  # count, do not checkpoint
    _frames_in_log(connection)
    seconds = 600
    asyncio.run(_storm(state, clock, seconds))
    frames = _frames_in_log(connection)
    # Before: one commit per entry per poll, 16 x 80 x 4 = 5,120 frames in these ten minutes,
    # which is twenty checkpoints at the production setting of 256 frames, each an fsync.
    assert frames <= len(DEVICES) * (seconds // PRESENCE_REWRITE_SECONDS + 1), frames
    assert frames < 256, "ten minutes of beats must not reach one checkpoint"


def test_a_receipt_is_never_older_than_the_rewrite_window_plus_a_poll(tmp_path, clock):
    connection, database, state = _queue(tmp_path)
    store = state.mesh_device_presence_store
    ages = []

    async def check():
        for device in DEVICES:
            row = await store.load(device)
            stored = datetime.fromisoformat(row["received_at"].replace("Z", "+00:00"))
            ages.append((clock.wall() - stored).total_seconds())

    asyncio.run(_storm(state, clock, 300, after_tick=check))
    assert ages and max(ages) <= PRESENCE_REWRITE_SECONDS + STEP
    assert max(ages) < MESH_PRESENCE_MAX_AGE_SECONDS / 10


def test_a_change_is_written_at_once_inside_the_window(tmp_path, clock):
    connection, database, state = _queue(tmp_path)
    store = state.mesh_device_presence_store

    async def scenario():
        await _storm(state, clock, 30)
        assert (await store.load(DEVICES[0]))["connected"] is True
        # The PC drops 2 s after the last write window opened: the very next beat says so.
        clock.seconds += 1.0
        await oracle_mesh_read_poll(Request(state, _beat({DEVICES[0]: False})))
        assert (await store.load(DEVICES[0]))["connected"] is False
        clock.seconds += 1.0
        await oracle_mesh_read_poll(Request(state, _beat({})))
        assert (await store.load(DEVICES[0]))["connected"] is True

    asyncio.run(scenario())


def test_a_reader_on_the_same_loop_is_not_held_up_by_the_beats(tmp_path, clock):
    connection, database, state = _queue(tmp_path)
    cost = 0.01

    def slow_commit():
        time.sleep(cost)  # what a commit and its share of the checkpoint cost on a slow disk
        return 0

    connection.create_function("slow_commit", 0, slow_commit)
    for event in ("INSERT", "UPDATE"):
        connection.execute(
            "CREATE TRIGGER presence_cost_%s AFTER %s ON mesh_device_presence "
            "BEGIN SELECT slow_commit(); END" % (event.lower(), event))
    delays = []
    finished = False

    async def reader():
        while not finished:
            asked = time.perf_counter()
            await asyncio.sleep(0)
            delays.append(time.perf_counter() - asked)

    async def run():
        nonlocal finished
        task = asyncio.create_task(reader())
        await _storm(state, clock, 120, yield_each_poll=True)
        finished = True
        await task

    asyncio.run(run())
    held_up = [d for d in delays if d > cost * 2]
    # Each recorded beat of four PCs costs four commits (40 ms here). Before, every poll
    # recorded one; now only the first poll after each window does.
    assert len(delays) >= WORKERS * 16
    assert len(held_up) / len(delays) < 0.15, (len(held_up), len(delays))


# -- the store itself ------------------------------------------------------------------------

def _store(rewrite=10.0):
    connection = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
    connection.row_factory = sqlite3.Row
    apply(connection)
    database = SqliteD1(connection)
    writes = []
    connection.set_trace_callback(
        lambda sql: writes.append(sql) if sql.startswith("INSERT INTO mesh_device_presence") else None)
    return D1MeshDevicePresenceStore(database, rewrite_after_seconds=rewrite), writes


def _at(seconds):
    return START + timedelta(seconds=seconds)


def _put(store, seconds, *, connected=True, generation=None, source="mesh", refs=("acct-1",)):
    return asyncio.run(store.upsert(
        device_id="pc-device-1", connected=connected, received_at=_at(seconds),
        credential_generation=generation, source=source, account_refs=list(refs)))


def test_a_repeat_inside_the_window_is_answered_without_a_commit():
    store, writes = _store()
    assert _put(store, 0) is True
    assert _put(store, 4) is True and _put(store, 9.9) is True
    assert len(writes) == 1
    assert asyncio.run(store.load("pc-device-1"))["received_at"] == "2026-12-02T00:00:00Z"
    assert _put(store, 10) is True
    assert len(writes) == 2


@pytest.mark.parametrize("change", [
    {"connected": False}, {"generation": 3, "source": "broker"}, {"refs": ("acct-1", "acct-2")},
    {"source": "broker", "generation": 2},
])
def test_any_change_is_written_at_once(change):
    store, writes = _store()
    _put(store, 0)
    assert _put(store, 1, **change) is True
    assert len(writes) == 2


def test_a_receipt_dated_before_the_last_one_is_still_written():
    store, writes = _store()
    _put(store, 100)
    _put(store, 50)
    assert len(writes) == 2


def test_without_a_window_every_upsert_is_a_commit_as_before():
    store, writes = _store(rewrite=None)
    for second in range(5):
        _put(store, second)
    assert len(writes) == 5


def test_a_failed_write_is_not_remembered_as_written():
    store, writes = _store()
    original = store._run

    async def broken(*args, **kwargs):
        raise RuntimeError("disk")

    store._run = broken
    with pytest.raises(RuntimeError):
        _put(store, 0)
    store._run = original
    assert _put(store, 1) is True
    assert len(writes) == 1


def test_the_queue_service_records_presence_with_the_window(tmp_path):
    connection, database, state = _queue(tmp_path)
    assert state.mesh_device_presence_store._rewrite_after == PRESENCE_REWRITE_SECONDS
    assert 0 < PRESENCE_REWRITE_SECONDS <= MESH_PRESENCE_MAX_AGE_SECONDS / 6

"""#261202: a reader's need for a helper report becomes one read of that PC, through the real queue.

The queue app with its SQLite tables, the Chat store proxy, the ask/wait module, the executor's loop, the
helper command source and the reader are the production code. Only the PC (the command port and
the private read port, which a helper report must never use) and the clock are fakes. Nobody probes: every read below starts with a reader's ask,
and a round in which nobody asked sends the PC nothing.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx

from app.mesh_device_drive_routes import (
    MESH_DEVICE_DRIVE_TARGETS_PATH, TARGETS_WAIT_MAX_SECONDS,
)
from app.mesh_device_drive_store import (
    HELPER_REQUEST_RETRY_SECONDS, HELPER_REQUEST_TTL_SECONDS, HELPER_REUSE_SECONDS,
)
from app.pc_helper_evidence import ensure_helper_report, ensure_helper_reports
from app.queue_store_proxy import QueueBackedDriveStore, QueueStoreClient
from kagent.local_agent_mesh_drive_reporter import MeshDriveReporter, TARGETS_WAIT_SECONDS
from kagent.local_agent_mesh_evidence import helper_reader
from kagent.local_agent_mesh_helper_command import HELPER_FILES_MARKER, HELPER_MARKER
from test_mesh_device_drives import CHANNEL, DEVICE, OTHER, SERVICE, app_and_db, link, post

SHA = "a" * 64
STATUS = json.dumps({"status": "installed", "sha256": SHA, "version": "0.3.0-rc5",
                     "parser_sha256": "b" * 64, "release_manifest_sha256": "d" * 64,
                     "update_result": "current"}).encode()
FLAGS = {"task_present": True, "install_dir_present": True, "pipe_open": True, "interactive_session": True}


class FakePc:
    """Everything the executor sends a PC lands here; a test counts it."""

    def __init__(self):
        self.commands = []
        self.reads = []

    def run_command(self, *, node_ref, command, timeout_seconds=None, reap_idle_on_timeout=True):
        self.commands.append(node_ref)
        files = {"status": base64.b64encode(STATUS).decode(), "updater_source_sha256": "c" * 64,
                 "updater_task_present": True}
        out = (HELPER_MARKER + base64.b64encode(json.dumps(FLAGS).encode()).decode() + "\r\n"
               + HELPER_FILES_MARKER + base64.b64encode(json.dumps(files).encode()).decode())
        return SimpleNamespace(termination="exited", exit_code=0, output=("hi\r\n" + out + "\r\n").encode())

    def read_bytes(self, *, node_ref, file_path, timeout_seconds, max_bytes):
        # The agent's file transfer. A helper report never uses it: a test that sees an entry here fails.
        self.reads.append((node_ref, file_path))
        raise AssertionError("a helper report fetched a file through the agent")


def rig(*, wait_seconds=0):
    app, db = app_and_db()
    link(db)
    link(db, OTHER)
    pc = FakePc()

    def channel(path, body):
        response = asyncio.run(post(app, body, channel=CHANNEL, path=path))
        return response.status_code, response.json()

    executor = SimpleNamespace(
        _post=channel, _read_port=SimpleNamespace(read_bytes=pc.read_bytes),
        _command_port=SimpleNamespace(run_command=pc.run_command, _sysinfo_port=None),
        _console_lock=lambda node: contextlib.nullcontext(), _claim_gate=None)
    clock = [0.0]
    reporter = MeshDriveReporter(
        post=channel, source=lambda ids: [], on_demand=True, clock=lambda: clock[0],
        helper_read=helper_reader(executor, print_line=lambda line: None), wait_seconds=wait_seconds)

    def factory(**kwargs):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), **kwargs)

    proxy = QueueBackedDriveStore(QueueStoreClient(
        origin="https://queue.invalid", service_secret=SERVICE, client_factory=factory))
    state = SimpleNamespace(mesh_device_drive_store=proxy)
    base = datetime.now(timezone.utc)
    store = app.state.mesh_device_drive_store

    def at(seconds):
        clock[0] = seconds
        store._now = lambda: base + timedelta(seconds=seconds)

    at(0.0)
    return app, db, pc, reporter, proxy, state, at


def arun(coroutine):
    return asyncio.run(coroutine)


def count_reports(db):
    return db.execute("SELECT count(*) FROM mesh_device_helper_ready").fetchone()[0]


def test_nobody_asking_means_no_command_and_no_file_read_however_many_rounds_pass():
    app, db, pc, reporter, proxy, state, at = rig(wait_seconds=0)
    for second in range(0, 600, 5):
        at(float(second))
        assert reporter.tick() == 0
    assert pc.commands == [] and pc.reads == []
    assert count_reports(db) == 0


def test_one_ask_is_one_read_and_the_report_is_reused_for_the_whole_window():
    app, db, pc, reporter, proxy, state, at = rig()
    assert arun(ensure_helper_report(state, DEVICE, wait=False)) is False  # asked, not there yet
    reporter.tick()
    assert len(pc.commands) == 1 and count_reports(db) == 1
    assert pc.reads == [], "one command, and no file fetched through the agent"
    row = arun(proxy.load_helper_ready(device_id=DEVICE, include_versions=True))
    assert row["helper_sha256"] == SHA and row["state"]["pipe_open"] is True
    assert row["state"]["release_manifest_sha256"] == "d" * 64
    assert row["state"]["updater_source_sha256"] == "c" * 64 and row["state"]["updater_task_present"] is True
    # Readers keep looking every five seconds for the whole window: nothing more is read.
    for second in range(5, HELPER_REUSE_SECONDS, 5):
        at(float(second))
        assert arun(ensure_helper_report(state, DEVICE, wait=False)) is True
        assert reporter.tick() == 0
    assert len(pc.commands) == 1
    # Past the window the next look is a new ask and a new single read.
    at(float(HELPER_REUSE_SECONDS) + 1)  # the report was stamped a moment after the rig's start
    assert arun(ensure_helper_report(state, DEVICE, wait=False)) is False
    reporter.tick()
    assert len(pc.commands) == 2


def test_many_requests_for_one_pc_at_the_same_moment_are_one_ask_and_one_read():
    app, db, pc, reporter, proxy, state, at = rig()

    async def together():
        return await asyncio.gather(*[ensure_helper_report(state, DEVICE, wait=False) for _ in range(20)])

    assert arun(together()) == [False] * 20
    assert arun(proxy.requested_helper_devices()) == [DEVICE]
    for _ in range(3):
        reporter.tick()
    assert len(pc.commands) == 1 and len(pc.commands) == count_reports(db)


def test_several_pcs_asked_together_are_each_read_once_and_a_pc_nobody_asked_about_is_left_alone():
    app, db, pc, reporter, proxy, state, at = rig()
    arun(ensure_helper_reports(state, [DEVICE, OTHER, DEVICE], wait=False))
    reporter.tick()
    assert sorted(pc.commands) == sorted([DEVICE, OTHER])
    assert count_reports(db) == 2
    app2, db2, pc2, reporter2, proxy2, state2, at2 = rig()
    arun(ensure_helper_report(state2, DEVICE, wait=False))
    reporter2.tick()
    assert pc2.commands == [DEVICE]


def test_a_pc_that_does_not_answer_is_not_asked_again_until_the_retry_window_is_over():
    app, db, pc, reporter, proxy, state, at = rig()
    assert arun(ensure_helper_report(state, DEVICE, wait=False)) is False
    # The executor is down: the ask is forgotten after its lifetime and nothing reads the PC.
    at(float(HELPER_REQUEST_TTL_SECONDS + 1))
    assert arun(proxy.requested_helper_devices()) == []
    started = time.monotonic()
    assert arun(ensure_helper_report(state, DEVICE, wait=True)) is False  # backoff: no wait at all
    assert time.monotonic() - started < 2
    at(float(HELPER_REQUEST_RETRY_SECONDS + 1))
    assert arun(ensure_helper_report(state, DEVICE, wait=False)) is False
    assert arun(proxy.requested_helper_devices()) == [DEVICE]
    assert pc.commands == [] and pc.reads == []


def test_the_targets_answer_lists_the_waiting_pcs_and_a_report_takes_them_off():
    app, db, pc, reporter, proxy, state, at = rig()

    def targets():
        return arun(post(app, {}, channel=CHANNEL, path=MESH_DEVICE_DRIVE_TARGETS_PATH)).json()

    arun(ensure_helper_report(state, DEVICE, wait=False))
    answer = targets()
    assert answer["requested_helper"] == [DEVICE] and answer["requested"] == []
    reporter.tick()
    assert "requested_helper" not in targets(), "nobody waiting: the answer has its old shape"


def test_the_wait_is_bounded_validated_and_ends_as_soon_as_somebody_asks():
    app, db, pc, reporter, proxy, state, at = rig()

    async def call(body):
        return await post(app, body, channel=CHANNEL, path=MESH_DEVICE_DRIVE_TARGETS_PATH)

    async def run():
        for bad in (TARGETS_WAIT_MAX_SECONDS + 1, -1, True, "1", 1.5):
            assert (await call({"wait_seconds": bad})).status_code == 400
        assert (await call({"other": 1})).status_code == 400
        # Nobody asks: the call holds for the wait and answers with nothing.
        started = time.monotonic()
        answer = (await call({"wait_seconds": 1})).json()
        assert 0.9 <= time.monotonic() - started < 3 and "requested_helper" not in answer
        # Somebody asks half a second in: the call answers then, not at the end of the wait.
        async def ask_later():
            await asyncio.sleep(0.4)
            await proxy.request_helper_refresh(device_id=DEVICE)

        started = time.monotonic()
        got, _ = await asyncio.gather(call({"wait_seconds": TARGETS_WAIT_MAX_SECONDS}), ask_later())
        assert time.monotonic() - started < 3
        assert got.json()["requested_helper"] == [DEVICE]

    asyncio.run(run())
    assert 0 < TARGETS_WAIT_SECONDS <= TARGETS_WAIT_MAX_SECONDS

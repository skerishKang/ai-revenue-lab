"""The helper's own report against the real doors: asked for, told at once, stored, read (#9124).

The helper's code is the real one; the Chat routes, the direct door, the queue RPC and the SQLite file
are the real ones too. Only the PC's folders are a test's.
"""
from __future__ import annotations

import asyncio
import json
import secrets
import time

from test_261224_helper_status_door import NODE, SHA, _run, make_gate, opened, stored  # noqa: F401
from test_9124_helper_direct_e2e import helper  # puts the helper's package on the path

from app import pc_device_key_wire as wire
from app.pc_device_key_wire import JOBS_TAKE_PATH
from app.pc_helper_registration import SOURCE_SHA256
from app.pc_updater_self_heal import evidence
from app.queue_store_proxy import QueueBackedDriveStore
from claw_connect import helper_status_report as report
from claw_connect.helper_device_key import DeviceKey
from claw_connect.helper_door_client import DoorAnswer, HelperDoorClient
from padiem_ai_core import pc_helper_ready as ready

DRIVES = [{"path": "C:/", "name": "", "kind": "fixed", "free_bytes": 5, "total_bytes": 9}]


def test_the_helper_speaks_the_status_door_in_the_servers_words():
    assert (report.STATUS_PATH, report.STATUS_SIGNATURE_DOMAIN) == (wire.STATUS_PATH, wire.STATUS_SIGNATURE_DOMAIN)
    at, nonce, digest = "1765000000", secrets.token_hex(16), "d" * 64
    assert report.status_message(at, nonce, digest) == wire.status_message(at, nonce, digest)
    assert report.UPDATE_RESULTS == ready.HELPER_UPDATE_RESULTS
    assert report.FAILED_STEPS == ready.HELPER_FAILED_STEPS
    assert report.REGISTRATION_ERRORS == ready.REGISTRATION_ERRORS


class Pc:
    """One PC: the real take and the real report, carried in process onto the test's loop."""

    def __init__(self, gate, private, tmp_path):
        self.gate, self.loop = gate, asyncio.get_running_loop()
        gate.queue.state.pc_helper_status_store.asked_along(gate.queue.state.pc_helper_job_store)
        gate.queue.state.mesh_device_drive_store._now = lambda: gate.now
        self.places = report.Places(data=tmp_path / "data", windows=tmp_path / "windows", shares=tmp_path / "s.json")
        self.places.install.mkdir(parents=True)
        self.places.record.write_text(json.dumps(
            {"status": "installed", "sha256": SHA, "version": "0.3.0-rc15"}), encoding="utf-8")
        key = DeviceKey(node=NODE, seed=private.private_bytes_raw())
        door = HelperDoorClient(key=key, post=self.post, clock=lambda: gate.now.timestamp())
        self.jobs = helper.JobsDoor(door=door, key=key, take_post=self.post, report_post=self.post)
        self.tell = report.StatusReport(key=key, door=door, post=self.post, places=self.places,
                                        drives=lambda: DRIVES, start=lambda work: work())
        self.told = []

    def post(self, path, headers, body):
        answer = asyncio.run_coroutine_threadsafe(
            self.gate.post_door(headers, body, path=path), self.loop).result(timeout=30)
        if path != JOBS_TAKE_PATH:
            self.told.append((path, answer.status_code))
        return DoorAnswer(answer.status_code, {k.lower(): v for k, v in answer.headers.items()}, answer.content)

    async def round(self):
        """One turn of the helper's loop: take, then hand over what the server said."""
        def turn():
            word = self.jobs.take()[0]
            self.tell(self.jobs.status_wanted)
            return word

        return await asyncio.to_thread(turn)


def scenario(body):
    def test(make_gate, tmp_path):
        async def run():
            gate, private = await opened(make_gate)
            try:
                await body(gate, Pc(gate, private, tmp_path), QueueBackedDriveStore(gate.client))
            finally:
                await gate.client.aclose()
        _run(run())
    return test


@scenario
async def test_a_waiting_helper_is_told_at_once_and_the_reader_finds_the_answer(gate, pc, store):
    first = asyncio.create_task(pc.round())
    for _ in range(200):
        if len(gate.queue.state.pc_helper_job_store.waiting):
            break
        await asyncio.sleep(0.01)
    asked = time.monotonic()
    assert await store.request_drive_refresh(device_id=NODE) is True
    assert await first == "again"
    assert time.monotonic() - asked < helper.HELD_TAKE / 2
    row, drives = await stored(gate)
    # The first answer also brought the report every helper makes when it starts.
    assert row["helper_version"] == "0.3.0-rc15" and row["state"]["reported_by"] == "helper"
    assert drives["drives"] == DRIVES
    assert await store.requested_drive_devices() == []


@scenario
async def test_an_ask_made_while_nobody_waits_is_said_on_the_next_take_without_its_wait(gate, pc, store):
    assert await store.request_helper_refresh(device_id=NODE) == "asked"
    started = time.monotonic()
    assert await pc.round() == "again"
    assert time.monotonic() - started < helper.HELD_TAKE / 2
    assert await store.request_helper_refresh(device_id=NODE) == "fresh"


@scenario
async def test_a_helper_that_cannot_answer_is_told_early_only_once(gate, pc, store):
    jobs = gate.queue.state.pc_helper_job_store
    waits = []
    held = jobs._held

    async def quick(*arguments):
        waits.append(arguments[-1])
        return False

    jobs._held = quick
    pc.tell = lambda wanted: pc.told.append(wanted)
    assert await store.request_drive_refresh(device_id=NODE) is True
    assert await pc.round() == "again" and waits == []
    assert await pc.round() == "empty" and len(waits) == 1
    assert pc.told == [["drives"], ["drives"]]
    jobs._held = held


@scenario
async def test_a_shut_status_door_says_nothing_and_is_told_nothing(gate, pc, store):
    gate.chat.state.pc_helper_status_enabled = False
    jobs = gate.queue.state.pc_helper_job_store

    async def quick(*_arguments):
        return False

    jobs._held = quick
    assert await pc.round() == "empty"
    assert pc.jobs.status_wanted is None and pc.told == []


@scenario
async def test_what_the_helper_may_not_look_at_never_starts_a_repair(gate, pc, store):
    pc.places.updater.parent.mkdir()
    pc.places.updater.write_bytes(b"another updater")
    look, tasks = report.there, report.task_there
    report.there = lambda path: None if "PadiemHelperUpdater" in str(path) else look(path)
    report.task_there = lambda _name, windows: None
    try:
        await store.request_helper_refresh(device_id=NODE)
        await pc.round()
    finally:
        report.there, report.task_there = look, tasks
    row, _drives = await stored(gate)
    assert row["state"]["task_present"] is None
    assert not {"updater_task_present", "updater_source_present", "updater_source_sha256"} & set(row["state"])
    assert evidence(row, NODE) == "unreadable"
    assert evidence({**row, "state": {**row["state"], "updater_source_sha256": SOURCE_SHA256,
                                      "updater_task_present": True}}, NODE) == "current"

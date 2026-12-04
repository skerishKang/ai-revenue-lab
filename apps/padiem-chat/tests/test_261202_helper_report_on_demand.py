"""#261202: with no round keeping the helper report fresh, each reader still gets one when it looks.

The real drive store (the one that keeps the helper report and the asks for it), the real pairing store and
the real readers (parser choice, minimum version limit, installer lookup) run here. The executor is a small
coroutine that reads the list of PCs somebody is waiting on and reports each once, exactly what the real
executor loop does; nothing else ever writes a helper report, which is the probe switch being off.
"""
from __future__ import annotations

import asyncio
import hashlib
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app import pc_helper_evidence as evidence
from app import pc_helper_rollout as rollout
from app import pc_helper_version_routes as versions
from app.d1_sqlite import SqliteD1
from app.mesh_device_drive_store import (
    HELPER_REQUEST_RETRY_SECONDS, HELPER_REQUEST_TTL_SECONDS, HELPER_REUSE_SECONDS,
    D1MeshDeviceDriveStore,
)
from app.pc_device_pairing_store import D1PcPairingStore
from app.pc_document_parser_ready import paired_document_parser_ready
from app.pc_helper_evidence import ask_for_drive_list, ensure_helper_report
from app.pc_helper_update_routes import command_update_denial
from _support.ops_audit_helpers import database

SHA = "a" * 64
PARSER = "b" * 64
OLD_SHA = "c" * 64
PC = "node//synthetic-pc-one"
STAMP = "2026-11-22T00:00:00Z"
OFFER = {
    "version": "0.3.0-rc1", "sha256": SHA, "parser_sha256": PARSER,
    "parser_download_url": "https://downloads.padiem.net/pc-helper/0.3.0-rc1/padiem-document-parser.exe",
    "release_manifest_sha256": "d" * 64,
    "release_manifest_url": "https://downloads.padiem.net/pc-helper/0.3.0-rc1/pc-helper-manifest.json",
}
MANIFEST = {**OFFER, "download_url": "https://downloads.padiem.net/pc-helper/0.3.0-rc1/padiem-user-helper.exe",
            "min_supported_version": "0.3.0-rc1"}


def ready(**extra):
    return {"task_present": True, "install_dir_present": True, "pipe_open": True,
            "interactive_session": True, "helper_build": SHA[:12], "helper_sha256": SHA,
            "helper_version": "0.3.0-rc1", "helper_status_present": True, "parser_sha256": PARSER,
            "release_manifest_sha256": OFFER["release_manifest_sha256"], **extra}


class World:
    """The stores, and an executor that answers asks. No round of any kind writes a report."""

    def __init__(self, observed=None):
        self.db, _feedback = database(full=True)
        self.drive = D1MeshDeviceDriveStore(SqliteD1(self.db))
        self.pairing = D1PcPairingStore(SqliteD1(self.db))
        self.state = SimpleNamespace(mesh_device_drive_store=self.drive, pc_device_pairing_store=self.pairing)
        self.observed = observed if observed is not None else ready()
        self.reads = []
        self._stop = False

    async def executor(self):
        while not self._stop:
            for device in await self.drive.requested_helper_devices():
                self.reads.append(device)
                await self.drive.upsert_helper_ready(
                    device_id=device, state=self.observed, received_at=datetime.now(timezone.utc))
            await asyncio.sleep(0.02)

    def stop(self):
        self._stop = True


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(evidence, "HELPER_WAIT_SECONDS", 1.0)
    monkeypatch.setattr(evidence, "_LOOK_SECONDS", 0.02)


def run_with_executor(world, body):
    async def go():
        task = asyncio.ensure_future(world.executor())
        try:
            return await body()
        finally:
            world.stop()
            await task
    return asyncio.run(go())


# -- the store's asks -------------------------------------------------------------------------

def store_at(world, base):
    clock = [0.0]
    world.drive._now = lambda: base + timedelta(seconds=clock[0])
    return clock


def test_the_store_says_fresh_asked_or_backoff_and_forgets_an_answered_ask():
    world = World()
    base = datetime.now(timezone.utc)
    clock = store_at(world, base)
    drive = world.drive

    async def report(at):
        return await drive.upsert_helper_ready(device_id=PC, state=ready(), received_at=base + timedelta(seconds=at))

    async def go():
        assert await drive.request_helper_refresh(device_id=PC) == "asked"
        assert await drive.request_helper_refresh(device_id=PC) == "asked"  # joins the outstanding ask
        assert await drive.requested_helper_devices() == [PC]
        # Nobody answers: the ask lives its lifetime, then the PC is left alone for the retry window.
        clock[0] = HELPER_REQUEST_TTL_SECONDS + 1
        assert await drive.requested_helper_devices() == []
        assert await drive.request_helper_refresh(device_id=PC) == "backoff"
        clock[0] = HELPER_REQUEST_RETRY_SECONDS + 1
        assert await drive.request_helper_refresh(device_id=PC) == "asked"
        # A report answers it, and the report is reused for exactly the window.
        assert await report(clock[0]) is True
        assert await drive.requested_helper_devices() == []
        clock[0] += HELPER_REUSE_SECONDS - 1
        assert await drive.request_helper_refresh(device_id=PC) == "fresh"
        clock[0] += 2
        assert await drive.request_helper_refresh(device_id=PC) == "asked"

    asyncio.run(go())


def test_the_table_of_asks_is_bounded():
    world = World()

    async def go():
        for index in range(300):
            await world.drive.request_helper_refresh(device_id="node//pc-%d" % index)
        assert len(await world.drive.requested_helper_devices()) <= 256

    asyncio.run(go())


# -- ask and wait -----------------------------------------------------------------------------

def test_a_reader_that_waits_gets_the_report_and_the_pc_is_read_once(quick):
    world = World()

    async def body():
        assert await ensure_helper_report(world.state, PC) is True
        assert await ensure_helper_report(world.state, PC) is True  # reused
        return None

    run_with_executor(world, body)
    assert world.reads == [PC]


def test_many_readers_waiting_on_one_pc_share_one_ask_one_poll_and_one_read(quick, monkeypatch):
    world = World()
    polls = []
    real = evidence._until_newer

    async def counted(*args, **kwargs):
        polls.append(1)
        return await real(*args, **kwargs)

    monkeypatch.setattr(evidence, "_until_newer", counted)

    async def body():
        return await asyncio.gather(*[ensure_helper_report(world.state, PC) for _ in range(12)])

    results = run_with_executor(world, body)
    assert results == [True] * 12
    assert world.reads == [PC] and len(polls) == 1


def test_a_screen_asks_and_moves_on_and_the_next_look_has_the_report(quick):
    world = World()

    async def body():
        started = time.monotonic()
        assert await ensure_helper_report(world.state, PC, wait=False) is False
        assert time.monotonic() - started < 0.5
        await asyncio.sleep(0.2)  # the executor reads the PC meanwhile
        assert await ensure_helper_report(world.state, PC, wait=False) is True

    run_with_executor(world, body)
    assert world.reads == [PC]


def test_no_executor_means_one_short_wait_and_then_no_wait_at_all(quick):
    world = World()

    async def go():
        started = time.monotonic()
        assert await ensure_helper_report(world.state, PC) is False
        assert 0.9 <= time.monotonic() - started < 3
        started = time.monotonic()
        assert await ensure_helper_report(world.state, PC) is False  # backoff: nothing asked, nobody waits
        assert time.monotonic() - started < 0.5

    asyncio.run(go())


def test_a_pc_that_is_not_connected_is_never_asked(quick):
    world = World()
    stamp = datetime.now(timezone.utc).isoformat()
    world.state.mesh_device_presence_store = SimpleNamespace(load=lambda device_id: _async({
        "device_id": device_id, "connected": False, "received_at": stamp, "credential_generation": None,
        "source": "mesh", "account_refs": None}))

    async def go():
        assert await ensure_helper_report(world.state, PC) is False
        assert await world.drive.requested_helper_devices() == []

    asyncio.run(go())


async def _async(value):
    return value


def test_a_store_that_cannot_ask_or_fails_changes_nothing_and_never_raises(quick):
    async def go():
        assert await ensure_helper_report(SimpleNamespace(), PC) is False
        assert await ensure_helper_report(SimpleNamespace(mesh_device_drive_store=SimpleNamespace(
            load_helper_ready=lambda **kw: _async(None))), PC) is False

        class Broken:
            async def request_helper_refresh(self, **kw):
                raise RuntimeError("synthetic")

            async def load_helper_ready(self, **kw):
                return None

        assert await ensure_helper_report(SimpleNamespace(mesh_device_drive_store=Broken()), PC) is False

    asyncio.run(go())


def test_a_drive_list_is_asked_for_only_when_it_is_missing_or_old():
    asked = []

    class Store:
        async def request_drive_refresh(self, *, device_id):
            asked.append(device_id)
            return True

    fresh = {"received_at": (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat().replace("+00:00", "Z")}
    old = {"received_at": (datetime.now(timezone.utc) - timedelta(seconds=700)).isoformat().replace("+00:00", "Z")}

    async def go():
        await ask_for_drive_list(Store(), PC, fresh)
        assert asked == []
        await ask_for_drive_list(Store(), PC, old)
        await ask_for_drive_list(Store(), PC, None)
        await ask_for_drive_list(Store(), PC, {"received_at": "garbage"})
        await ask_for_drive_list(SimpleNamespace(), PC, None)  # a store that cannot ask: nothing
        assert asked == [PC, PC, PC]

    asyncio.run(go())


# -- the readers, with the probe switch off ---------------------------------------------------

@pytest.fixture
def paired_release(monkeypatch):
    async def selected(*args, **kwargs):
        return OFFER

    async def document_offers(*args, **kwargs):
        return OFFER, None

    monkeypatch.setattr(versions, "helper_manifest", lambda state: MANIFEST)
    monkeypatch.setattr(rollout, "device_offer", selected)
    monkeypatch.setattr(rollout, "device_document_offers", document_offers)


def test_a_document_read_goes_to_the_fixed_parser_when_the_pc_reports_ready_on_demand(quick, paired_release):
    world = World()

    async def body():
        assert await paired_document_parser_ready(world.state, device_id=PC) is True
        assert await paired_document_parser_ready(world.state, device_id=PC) is True
        assert await world.drive.requested_helper_devices() == []

    run_with_executor(world, body)
    assert world.reads == [PC], "the second look used the report"


def without(key):
    return {name: value for name, value in ready().items() if name != key}


@pytest.mark.parametrize("observed", [
    ready(pipe_open=False), ready(pipe_open=None), without("parser_sha256"),
    ready(helper_sha256=OLD_SHA, helper_build=OLD_SHA[:12]),
])
def test_it_still_falls_back_to_the_old_path_when_the_report_says_the_parser_cannot_be_used(
        quick, paired_release, observed):
    world = World(observed=observed)

    async def body():
        assert await paired_document_parser_ready(world.state, device_id=PC) is False

    run_with_executor(world, body)


def test_old_report_without_manifest_is_refreshed_once_for_document_read(quick, paired_release):
    world = World()

    async def body():
        assert await world.drive.upsert_helper_ready(
            device_id=PC, state=without("release_manifest_sha256"),
            received_at=datetime.now(timezone.utc))
        assert await world.drive.request_helper_refresh(device_id=PC) == "fresh"
        assert await paired_document_parser_ready(world.state, device_id=PC) is True
        assert await paired_document_parser_ready(world.state, device_id=PC) is True

    run_with_executor(world, body)
    assert world.reads == [PC]


def test_with_nobody_answering_the_document_read_takes_the_old_path_after_one_short_wait(quick, paired_release):
    world = World()

    async def go():
        started = time.monotonic()
        assert await paired_document_parser_ready(world.state, device_id=PC) is False
        assert time.monotonic() - started < 3

    asyncio.run(go())


def update_world(observed):
    world = World(observed=observed)

    async def offered(state, candidate, **kwargs):
        return {**MANIFEST, "version": "0.3.0-rc2", "sha256": "e" * 64}

    return world, offered


def denial(world, monkeypatch):
    async def offered(state, candidate, **kwargs):
        return {**MANIFEST, "version": "0.3.0-rc2", "sha256": "e" * 64}

    monkeypatch.setattr(versions, "helper_manifest", lambda state: MANIFEST)
    monkeypatch.setattr(rollout, "device_offer", offered)

    async def go():
        return await command_update_denial(
            world.state, device_id=PC, command="whoami", user_mode=True, helper_update_control=False,
            now=datetime.now(timezone.utc))
    return go


def test_a_helper_below_the_minimum_version_is_refused_on_the_evidence_read_for_that_command(quick, monkeypatch):
    world = World(observed=ready(helper_version="0.2.0", helper_sha256=OLD_SHA, helper_build=OLD_SHA[:12]))
    go = denial(world, monkeypatch)

    async def body():
        return await go()

    result = run_with_executor(world, body)
    assert result == (409, "pc_helper_update_required", "업데이트 후 사용할 수 있어요")
    assert world.reads == [PC]


def test_a_current_helper_is_not_refused_and_a_pc_nobody_can_read_is_not_limited_as_before(quick, monkeypatch):
    world = World()
    go = denial(world, monkeypatch)

    async def body():
        return await go()

    assert run_with_executor(world, body) is None
    silent = World()
    go2 = denial(silent, monkeypatch)
    assert asyncio.run(go2()) is None  # unknown evidence never limits a command


# -- the installer lookup -----------------------------------------------------------------------

GUID = "0123456789abcdef0123456789abcdef"


def plan():
    stable = {"version": "0.3.0-rc1", "sha256": OLD_SHA, "download_url": MANIFEST["download_url"],
              "min_supported_version": "0.0.1"}
    target = {**stable, "version": "0.3.0-rc2", "sha256": "e" * 64}
    return {"initialized": True, "revision": 1, "stage": "internal", "percent": 10,
            "stable": stable, "target": target}


def test_a_staged_rollout_finds_the_installer_pc_from_a_report_read_for_the_lookup(quick, monkeypatch):
    ref = hashlib.sha256(GUID.encode()).hexdigest()
    world = World(observed=ready(helper_install_ref_sha256=ref))
    managed = "node//managed-fixture"
    world.db.execute(
        "INSERT INTO pc_device_links (link_id,user_id,mesh_node_id,state,created_at,updated_at,managed_at) "
        "VALUES ('1','usr_" + "a" * 32 + "',?,'active',?,?,?)", (managed, STAMP, STAMP, STAMP))

    async def load_plan(state, candidate):
        return plan()

    monkeypatch.setattr(rollout, "load_plan", load_plan)

    async def body():
        return await rollout.device_offer(world.state, {}, device_id=GUID, install_id=True)

    offered = run_with_executor(world, body)
    assert offered["sha256"] == "e" * 64, "the managed PC is in the internal stage"
    assert world.reads == [managed]
    # With nobody to read the PC, the lookup finds nothing and the stable release is offered, as before.
    silent = World(observed=ready(helper_install_ref_sha256=ref))
    silent.db.execute(
        "INSERT INTO pc_device_links (link_id,user_id,mesh_node_id,state,created_at,updated_at,managed_at) "
        "VALUES ('1','usr_" + "a" * 32 + "',?,'active',?,?,?)", (managed, STAMP, STAMP, STAMP))
    assert asyncio.run(rollout.device_offer(silent.state, {}, device_id=GUID, install_id=True))["sha256"] == OLD_SHA


def test_an_installer_that_is_not_an_install_id_reads_no_pc(quick, monkeypatch):
    world = World()

    async def load_plan(state, candidate):
        return plan()

    monkeypatch.setattr(rollout, "load_plan", load_plan)

    async def body():
        await rollout.device_offer(world.state, {}, device_id=PC, install_id=True)
        await rollout.device_offer(world.state, {}, device_id="not-a-guid", install_id=True)

    run_with_executor(world, body)
    assert world.reads == []

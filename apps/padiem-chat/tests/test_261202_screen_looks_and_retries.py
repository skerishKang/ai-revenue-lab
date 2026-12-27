"""#261202: a screen that stays open reads no PC, a stored "pipe closed" is judged again, and a failed registration can be tried again.

The real drive store, the real readers and the real registration and update routes run here. The executor is a small coroutine
that answers each ask the way the executor loop does; nothing else writes a helper report.
"""
from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from starlette.responses import JSONResponse

from app import pc_device_pairing_routes as pairing
from app import pc_helper_evidence as evidence
from app import pc_helper_registration_routes as registration
from app import pc_helper_rollout as rollout
from app import pc_helper_update_routes as updates
from app import pc_helper_version_routes as versions
from app.d1_sqlite import SqliteD1
from app.mesh_device_drive_store import D1MeshDeviceDriveStore
from app.pc_document_parser_ready import paired_document_parser_ready
from app.pc_helper_registration import SOURCE_SHA256, registration_command
from _support.ops_audit_helpers import OTHER, database, payload, request

SHA = "a" * 64
PARSER = "b" * 64
OLD_SHA = "c" * 64
PC = "node//synthetic-pc-one"
LINK = "link-one"
NOW = datetime(2026, 11, 22, 1, 0, tzinfo=timezone.utc)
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
    """The real stores, and an executor that answers every ask once. The store's clock is the test's."""

    def __init__(self, observed=None):
        self.db, self.feedback = database(full=True)
        self.drive = D1MeshDeviceDriveStore(SqliteD1(self.db))
        self.state = SimpleNamespace(mesh_device_drive_store=self.drive)
        self.observed = observed if observed is not None else ready()
        self.reads = []
        self.clock = 0.0
        self.base = datetime.now(timezone.utc)
        self._stop = False
        self.drive._now = lambda: self.base + timedelta(seconds=self.clock)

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


@pytest.fixture
def paired_release(monkeypatch):
    async def selected(*args, **kwargs):
        return OFFER

    async def document_offers(*args, **kwargs):
        return OFFER, None

    monkeypatch.setattr(versions, "helper_manifest", lambda state: MANIFEST)
    monkeypatch.setattr(rollout, "device_offer", selected)
    monkeypatch.setattr(rollout, "device_document_offers", document_offers)


def run_with_executor(world, body):
    async def go():
        task = asyncio.ensure_future(world.executor())
        try:
            return await body()
        finally:
            world.stop()
            await task
    return asyncio.run(go())


# -- a screen that stays open ----------------------------------------------------------------------

class PairingStub:
    def __init__(self):
        self.row = {"link_id": LINK, "mesh_node_id": PC, "label": "Work PC", "auto_helper_update": 0,
                    "helper_update_dismissed_version": None}

    async def list_helper_update_preferences(self, *, user_id):
        return [self.row] if user_id == "alice" else []


@pytest.fixture
def listing(monkeypatch):
    world = World()
    state = SimpleNamespace(mesh_device_drive_store=world.drive, pc_device_pairing_store=PairingStub())

    async def presence(_store, *, device_id, now):
        return {"online": True, "last_seen_at": None}

    async def version(_state, *, device_id, now):
        return {"helper_version": "0.3.0-rc1", "latest_version": "0.3.0-rc1",
                "update_available": False, "update_required": False}

    monkeypatch.setattr(pairing, "_presence_view", presence)
    monkeypatch.setattr(updates, "load_update_view", version)
    monkeypatch.setattr(updates, "current_user_id", lambda _request: "alice")

    def request_for(look):
        headers = {"x-padiem-look": "1"} if look else {}
        return SimpleNamespace(app=SimpleNamespace(state=state), headers=headers, path_params={}, user="alice")

    return world, request_for


def test_a_screen_left_open_for_ten_minutes_reads_the_pc_once(quick, listing):
    world, request_for = listing

    async def body():
        # the person opens the screen: one read
        response = await updates.list_updates(request_for(look=True))
        assert response.status_code == 200
        await asyncio.sleep(0.2)
        assert world.reads == [PC]
        # the same screen asks again every minute for ten minutes, without anybody looking
        for minute in range(1, 11):
            world.clock = 60.0 * minute
            response = await updates.list_updates(request_for(look=False))
            assert response.status_code == 200
            await asyncio.sleep(0.05)
        assert world.reads == [PC], "the repeat requests read no PC"
        assert await world.drive.requested_helper_devices() == []
        # the person looks again, later: exactly one new read
        world.clock = 661.0
        await updates.list_updates(request_for(look=True))
        await asyncio.sleep(0.2)
        assert world.reads == [PC, PC]

    run_with_executor(world, body)


def test_a_repeat_request_still_shows_what_is_stored(quick, listing):
    world, request_for = listing

    async def body():
        await updates.list_updates(request_for(look=True))
        await asyncio.sleep(0.2)
        world.clock = 600.0
        response = await updates.list_updates(request_for(look=False))
        assert json.loads(response.body)["devices"][0]["online"] is True
        assert world.reads == [PC]

    run_with_executor(world, body)


# -- a stored "pipe closed" is judged again inside the window ------------------------------------

def test_a_stored_pipe_closed_is_judged_again_and_the_helper_now_listening_is_used(quick, paired_release):
    world = World()

    async def body():
        await world.drive.upsert_helper_ready(
            device_id=PC, state=ready(pipe_open=False), received_at=datetime.now(timezone.utc))
        world.observed = ready()  # the helper has just started and now listens
        world.clock = 30.0       # still inside the reuse window
        assert await paired_document_parser_ready(world.state, device_id=PC) is True
        assert await paired_document_parser_ready(world.state, device_id=PC) is True
        assert await world.drive.requested_helper_devices() == []

    run_with_executor(world, body)
    assert world.reads == [PC], "one new read for the closed report, and the second look used it"


def test_a_pipe_that_stays_closed_is_asked_once_per_retry_window_not_once_per_request(quick, paired_release):
    world = World()

    async def go():
        await world.drive.upsert_helper_ready(
            device_id=PC, state=ready(pipe_open=False), received_at=datetime.now(timezone.utc))
        world.clock = 30.0
        assert await paired_document_parser_ready(world.state, device_id=PC) is False  # nobody answers
        assert await world.drive.requested_helper_devices() == [PC]
        world.clock = 40.0      # the first ask is still outstanding, and the PC is in its retry window
        started = time.monotonic()
        assert await paired_document_parser_ready(world.state, device_id=PC) is False
        assert time.monotonic() - started < 0.5, "no second wait"
        # no second ask: the outstanding one still dates from the first request
        assert world.drive._helper_requests[PC] == world.base + timedelta(seconds=30)
        assert await world.drive.requested_helper_devices() == [PC]

    asyncio.run(go())


# -- a failed registration can be tried again ----------------------------------------------------

class Pairing:
    async def list_active_device_ids(self):
        return [PC]

    async def list_helper_update_preferences(self, *, user_id):
        assert user_id == OTHER
        return [{"link_id": LINK, "mesh_node_id": PC}]


class History:
    def __init__(self):
        self.dispatches = {}
        self.receipts = {}

    async def get_oracle_mesh_dispatch_for_owner(self, *, user_id, dispatch_id):
        assert user_id == OTHER
        return self.dispatches[dispatch_id]

    async def get_claw_run(self, uid, run_id):
        return {"run_id": run_id}


OLD_READY = {"task_present": True, "install_dir_present": True, "pipe_open": True,
             "interactive_session": True, "helper_build": OLD_SHA[:12], "helper_sha256": OLD_SHA,
             "helper_status_present": True, "updater_source_present": True,
             "updater_source_sha256": OLD_SHA, "updater_task_present": True}


def test_a_failed_registration_is_tried_again_once_and_a_running_or_unknown_one_is_never_sent_again(monkeypatch):
    async def run():
        db, feedback = database(full=True)
        try:
            store = D1MeshDeviceDriveStore(SqliteD1(db))
            store._now = lambda: NOW
            await store.upsert_helper_ready(device_id=PC, state=OLD_READY, received_at=NOW)
            history = History()
            sent = []

            @asynccontextmanager
            async def owner(app, uid):
                assert uid == OTHER
                yield SimpleNamespace(session_id="session-fixture", tenant_id="tenant")

            async def workspace(req, uid, session):
                return "workspace"

            async def allowed(req, *, uid, device_id):
                return uid == OTHER

            async def target(req, *, session, uid, link, owner_ref=None):
                return {"node_ref": link["mesh_node_id"]}, None

            async def stage(req, **kwargs):
                return ("run", "conversation")

            async def dispatch(req, **kwargs):
                assert kwargs["command"] == registration_command() and kwargs["user_mode"] is False
                dispatch_id = "dsp_%d" % (len(sent) + 1)
                sent.append(dispatch_id)
                history.dispatches[dispatch_id] = {"dispatch_id": dispatch_id, "state": "pending",
                                                   "exit_code": None, "run_id": "run"}
                return JSONResponse({"dispatch": {"dispatch_id": dispatch_id, "device_id": PC,
                                                  "user_mode": False}})

            async def original(req, *, uid, dispatch, run_row):
                return history.receipts.get(dispatch["dispatch_id"], "")

            monkeypatch.setattr(registration, "maintenance_owner_context", owner)
            monkeypatch.setattr(registration, "_dispatch_workspace_id", workspace)
            monkeypatch.setattr(registration, "_pc_system_mode_allowed", allowed)
            monkeypatch.setattr(registration, "_dispatch_target", target)
            monkeypatch.setattr(registration, "_stage_run", stage)
            monkeypatch.setattr(registration, "dispatch_oracle_mesh_command_intent", dispatch)
            monkeypatch.setattr(registration, "_read_original", original)
            monkeypatch.setattr(registration, "_now", lambda: NOW)

            async def press(body):
                req = request(feedback, user=OTHER, body=body, method="POST", path=registration.PATH)
                req.app.state.pc_device_pairing_store = Pairing()
                req.app.state.mesh_device_drive_store = store
                req.app.state.history_store = history
                return payload(await registration.admin_refresh_updaters(req))

            rows = lambda_rows = lambda: db.execute("SELECT COUNT(*) FROM pc_helper_registration").fetchone()[0]

            # 1. the first press sends one attempt
            first = await press({"dry_run": False, "source_sha256": SOURCE_SHA256})
            assert first["devices"][0]["action"] == "queued" and sent == ["dsp_1"]

            # 2. the attempt ends with a failure the PC reported: the preview now offers the same release again
            history.dispatches["dsp_1"].update(state="done", exit_code=0)
            history.receipts["dsp_1"] = "PADIEM_HELPER_REFRESH:failed:registration_failed"
            preview = await press({"dry_run": True})
            assert preview["devices"][0]["action"] == "refresh"
            assert preview["devices"][0]["reason"] == "retry_after_failure"
            assert sent == ["dsp_1"], "a preview sends nothing"

            # 3. pressing it sends one new attempt, on the same release row
            again = await press({"dry_run": False, "source_sha256": SOURCE_SHA256})
            assert again["devices"][0]["action"] == "queued" and sent == ["dsp_1", "dsp_2"]
            assert rows() == 1

            # 4. pressing again while that attempt is running sends nothing
            during = await press({"dry_run": False, "source_sha256": SOURCE_SHA256})
            assert during["devices"][0]["action"] == "queued" and sent == ["dsp_1", "dsp_2"]

            # 5. an attempt whose result is not known is shown as it is and never sent again
            history.dispatches["dsp_2"].update(state="failed", exit_code=1)
            unknown = await press({"dry_run": False, "source_sha256": SOURCE_SHA256})
            assert unknown["devices"][0]["action"] == "failed"
            assert unknown["devices"][0]["reason"] == "dispatch_failed"
            assert sent == ["dsp_1", "dsp_2"]
        finally:
            db.close()

    asyncio.run(run())

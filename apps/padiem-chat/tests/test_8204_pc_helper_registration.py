"""The post-deploy operator action uses the same managed-owner command authority."""
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from starlette.responses import JSONResponse
from app import pc_helper_registration_routes as routes
from app.d1_sqlite import SqliteD1
from app.mesh_device_drive_store import D1MeshDeviceDriveStore
from app.pc_helper_registration import MAX_AGE, SOURCE_SHA256, parse_receipt, plan_registration, registration_command
from kagent.local_agent_mesh_drive_inventory import DRIVE_REFRESH_SECONDS
from _support.ops_audit_helpers import OTHER, OWNER, database, payload, request
from padiem_ai_core.pc_helper_ready import validate_helper_ready, HelperReadyError

NOW = datetime(2026, 11, 22, 1, 0, tzinfo=timezone.utc)
OLD = "a" * 64
READY = {"task_present": True, "install_dir_present": True, "pipe_open": True,
         "interactive_session": True, "helper_build": OLD[:12], "helper_sha256": OLD,
         "helper_status_present": True, "updater_source_present": True,
         "updater_source_sha256": OLD, "updater_task_present": True}
DEVICES = ["node//current", "node//old", "node//missing", "node//denied", "node//unknown"]


@pytest.mark.parametrize("change,allowed,elapsed,expected", [
    ({"updater_source_sha256": SOURCE_SHA256}, True, 0, ("skipped", "already_current")),
    ({"updater_source_sha256": SOURCE_SHA256, "self_heal_task_present": True}, True, 0, ("skipped", "already_current")),
    ({"updater_source_sha256": SOURCE_SHA256, "self_heal_task_present": False}, True, 0, ("skipped", "already_current")),
    ({"self_heal_task_present": False}, True, 0, ("refresh", "source_changed")),
    ({}, True, 0, ("refresh", "source_changed")),
    ({"helper_status_present": False}, True, 0, ("install", "status_missing")),
    ({"helper_sha256": None, "helper_build": None}, True, 0, ("install", "release_unknown")),
    ({"helper_status_present": None}, True, 0, ("failed", "status_unknown")),
    ({}, False, 0, ("reinstall_required", "system_denied")),
    ({}, True, 181, ("failed", "observation_stale")),
    ({"updater_source_sha256": None}, True, 0, ("failed", "digest_unverified")),
    ({"updater_source_present": False, "updater_source_sha256": None}, True, 0, ("refresh", "source_changed")),
])
def test_plan(change, allowed, elapsed, expected):
    row = {"received_at": (NOW - timedelta(seconds=elapsed)).isoformat(), "state": {**READY, **change}}
    answer = plan_registration(row, system_allowed=allowed, now=NOW)
    assert (answer["action"], answer["reason"]) == expected


def test_bounded_observation_and_receipt():
    assert validate_helper_ready(READY)["updater_source_sha256"] == OLD
    for extra in ({"updater_source_sha256": "private path"}, {"updater_source_present": False},
                  {"helper_status_present": 1}):
        with pytest.raises(HelperReadyError):
            validate_helper_ready({**READY, **extra})
    assert validate_helper_ready({**READY, "self_heal_task_present": True})["self_heal_task_present"] is True
    assert "self_heal_task_present" not in validate_helper_ready(READY)
    with pytest.raises(HelperReadyError):
        validate_helper_ready({**READY, "self_heal_task_present": 1})
    assert parse_receipt("PADIEM_HELPER_REFRESH:updated:registered") == {"action": "updated", "reason": "registered"}
    assert parse_receipt("PADIEM_HELPER_REFRESH:updated:watcher_python_missing")["reason"] == "watcher_python_missing"
    assert parse_receipt("PADIEM_HELPER_REFRESH:failed:watcher_unregistered")["reason"] == "watcher_unregistered"
    assert parse_receipt("PADIEM_HELPER_REFRESH:failed:private_path")["reason"] == "receipt_unverified"
    assert parse_receipt("PADIEM_HELPER_REFRESH:updated:registered\nPADIEM_HELPER_REFRESH:skipped:already_current")["action"] == "failed"


def test_dry_run_no_writes_and_permission_and_one_dispatch(monkeypatch):
    async def run():
        db, feedback = database(full=True)
        try:
            store = D1MeshDeviceDriveStore(SqliteD1(db))
            store._now = lambda: NOW
            store._helper_asked = {device: NOW for device in DEVICES}
            for device, update in zip(DEVICES[:4], ({"updater_source_sha256": SOURCE_SHA256}, {},
                {"helper_status_present": False}, {})):
                await store.upsert_helper_ready(device_id=device, state={**READY, **update}, received_at=NOW)
            class Pairing:
                async def list_active_device_ids(self): return DEVICES
                async def list_helper_update_preferences(self, *, user_id):
                    assert user_id == OTHER
                    return [{"link_id": str(i), "mesh_node_id": device} for i, device in enumerate(DEVICES)]
            calls = []

            @asynccontextmanager
            async def owner(app, uid):
                assert uid == OTHER
                yield SimpleNamespace(session_id="session-fixture", tenant_id="tenant")

            async def workspace(req, uid, session): return "workspace"
            async def allowed(req, *, uid, device_id): return uid == OTHER and device_id != DEVICES[3]
            async def target(req, *, session, uid, link, owner_ref=None):
                return {"node_ref": link["mesh_node_id"]}, None
            async def stage(req, **kwargs): calls.append("stage"); return ("run", "conv")
            async def dispatch(req, **kwargs):
                calls.append(kwargs)
                assert kwargs["command"] == registration_command()
                assert kwargs["user_mode"] is False
                assert kwargs["wire"]["device_id"] == DEVICES[1]
                return JSONResponse({"dispatch": {"dispatch_id": "dsp_fixture", "device_id": DEVICES[1], "user_mode": False}})
            class History:
                done = False
                async def get_oracle_mesh_dispatch_for_owner(self, *, user_id, dispatch_id):
                    assert user_id == OTHER and dispatch_id == "dsp_fixture"
                    return {"state": "done" if self.done else "pending", "exit_code": 0, "run_id": "run"}
                async def get_claw_run(self, uid, run_id): return {"run_id": run_id}
            history = History()
            async def original(*args, **kwargs): return "PADIEM_HELPER_REFRESH:updated:registered"
            monkeypatch.setattr(routes, "maintenance_owner_context", owner)
            monkeypatch.setattr(routes, "_dispatch_workspace_id", workspace)
            monkeypatch.setattr(routes, "_pc_system_mode_allowed", allowed)
            monkeypatch.setattr(routes, "_dispatch_target", target)
            monkeypatch.setattr(routes, "_stage_run", stage)
            monkeypatch.setattr(routes, "dispatch_oracle_mesh_command_intent", dispatch)
            monkeypatch.setattr(routes, "_read_original", original)
            monkeypatch.setattr(routes, "_now", lambda: NOW)
            async def call(user, body):
                req = request(feedback, user=user, body=body, method="POST", path=routes.PATH)
                req.app.state.pc_device_pairing_store = Pairing()
                req.app.state.mesh_device_drive_store = store
                req.app.state.history_store = history
                return await routes.admin_refresh_updaters(req)
            assert (await call(None, {"dry_run": True})).status_code == 401
            assert (await call(OWNER, {"dry_run": False, "source_sha256": SOURCE_SHA256})).status_code == 403
            assert (await call(OTHER, {"dry_run": False, "source_sha256": OLD})).status_code == 409
            assert (await call(OTHER, {"dry_run": True, "command": "anything"})).status_code == 400
            count = lambda: db.execute("SELECT COUNT(*) FROM pc_helper_registration").fetchone()[0]
            # #9528: the preview needs no owner session; the write uses the
            # server-known paired owner, so a request app without the Broker
            # enrollment CSRF port fails only when that owner is unresolved.
            @asynccontextmanager
            async def no_owner(app, uid):
                raise ValueError("maintenance_owner_unresolved")
                yield  # pragma: no cover
            monkeypatch.setattr(routes, "maintenance_owner_context", no_owner)
            assert (await call(OTHER, {"dry_run": True})).status_code == 200
            refused = await call(OTHER, {"dry_run": False, "source_sha256": SOURCE_SHA256})
            assert refused.status_code == 401 and payload(refused)["error"] == "canonical_session_required"
            assert not calls and count() == 0
            monkeypatch.setattr(routes, "maintenance_owner_context", owner)

            dry = payload(await call(OTHER, {"dry_run": True}))
            # #8359 F6: a missing helper plans "install"; the operator button never runs it.
            assert [x["action"] for x in dry["devices"]] == ["skipped", "refresh", "install", "reinstall_required", "failed"]
            assert dry["devices"][2]["reason"] == "status_missing"
            assert dry["source_sha256"] == SOURCE_SHA256 and count() == 0 and not calls
            actual = payload(await call(OTHER, {"dry_run": False, "source_sha256": SOURCE_SHA256}))
            assert actual["devices"][1]["action"] == "queued" and count() == 1 and len(calls) == 2
            again = payload(await call(OTHER, {"dry_run": False, "source_sha256": SOURCE_SHA256}))
            assert again["devices"][1]["action"] == "queued" and count() == 1 and len(calls) == 2
            history.done = True
            done = payload(await call(OTHER, {"dry_run": True}))
            assert done["devices"][1]["action"] == "updated" and len(calls) == 2
        finally:
            db.close()
    asyncio.run(run())


def test_stale_window_outlasts_the_helper_status_round():
    # #8385: the readiness report rides every drive round, so two missed
    # rounds still leave a fresh observation inside the refresh window.
    assert MAX_AGE.total_seconds() > DRIVE_REFRESH_SECONDS * 2


def test_refresh_command_registers_updater_only_no_watcher():
    """#8895: a helper refresh never registers or checks a watcher task."""
    import re

    from app.pc_helper_update import render_helper_updater_command, updater_download_url

    command = registration_command()
    updater = render_helper_updater_command()
    assert command.count(updater) == 1
    assert "if($same -and $task){" in command
    assert "if(-not($same -and $task)){" + updater in command
    assert "PadiemPcSelfHeal" not in command
    assert "self_heal" not in command
    assert "$watcher" not in command and "$py=" not in command
    for marker in ("skipped:already_current", "failed:updater_running",
                   "failed:digest_unverified", "updated:registered",
                   "failed:registration_failed"):
        assert command.count("PADIEM_HELPER_REFRESH:" + marker) == 1
    assert "PADIEM_HELPER_REFRESH:failed:watcher_unregistered" not in command
    assert "PADIEM_HELPER_REFRESH:updated:watcher_python_missing" not in command
    # #9293: the one address in the command is the pinned update.ps1 on the release host.
    assert set(re.findall(r"https?://[^'\s]+", command)) == {updater_download_url()}
    # Retain parser support for receipts already dispatched before #8895.
    for old in ("updated:watcher_python_missing", "failed:watcher_unregistered"):
        assert parse_receipt("PADIEM_HELPER_REFRESH:" + old)["reason"] == old.split(":")[1]


def test_dispatched_terminal_attempt_records_reason_and_then_takes_over():
    """#8359 배포 후 관찰: 디스패치를 받은 시도도 끝나면 reason이 남아야 한다."""

    async def run():
        db, _ = database(full=True)
        try:
            store = D1MeshDeviceDriveStore(SqliteD1(db))
            device = "node//dispatched"
            observed = "e" * 64
            first, second = "a" * 64, "b" * 64
            assert await store.reserve_updater_registration(
                device_id=device, sha256=observed, actor=OWNER, attempt_id=first, now=NOW)
            await store.record_updater_registration(
                device_id=device, sha256=observed, attempt_id=first, dispatch_id="disp-1")
            row = await store.load_updater_registration(device_id=device, sha256=observed)
            assert row["dispatch_id"] == "disp-1" and row["reason"] is None
            await store.record_updater_registration(
                device_id=device, sha256=observed, attempt_id=first, reason="registration_failed")
            row = await store.load_updater_registration(device_id=device, sha256=observed)
            assert row["reason"] == "registration_failed"
            assert await store.reserve_updater_registration(
                device_id=device, sha256=observed, actor=OTHER, attempt_id=second, now=NOW)
            row = await store.load_updater_registration(device_id=device, sha256=observed)
            assert row["attempt_id"] == second and row["reason"] is None
        finally:
            db.close()

    asyncio.run(run())


def test_reservation_is_taken_over_only_after_a_terminal_attempt():
    """#8359 후속3: 끝난 시도는 새 원본의 시도가 이어받고, 진행 중은 막는다."""

    async def run():
        db, _ = database(full=True)
        try:
            store = D1MeshDeviceDriveStore(SqliteD1(db))
            device = "node//takeover"
            observed = "d" * 64
            first, second, third = "a" * 64, "b" * 64, "c" * 64
            assert await store.reserve_updater_registration(
                device_id=device, sha256=observed, actor=OWNER, attempt_id=first, now=NOW)
            await store.record_updater_registration(
                device_id=device, sha256=observed, attempt_id=first, reason="stopped")
            assert (await store.load_updater_registration(
                device_id=device, sha256=observed))["reason"] == "stopped"

            assert await store.reserve_updater_registration(
                device_id=device, sha256=observed, actor=OTHER, attempt_id=second, now=NOW)
            row = await store.load_updater_registration(device_id=device, sha256=observed)
            assert row["attempt_id"] == second and row["actor_user_id"] == OTHER
            assert row["dispatch_id"] is None and row["reason"] is None

            await store.record_updater_registration(
                device_id=device, sha256=observed, attempt_id=second, dispatch_id="disp-1")
            assert not await store.reserve_updater_registration(
                device_id=device, sha256=observed, actor=OTHER, attempt_id=third, now=NOW)
            assert (await store.load_updater_registration(
                device_id=device, sha256=observed))["attempt_id"] == second
        finally:
            db.close()

    asyncio.run(run())

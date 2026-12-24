"""#9496: the updater self-heal lane end to end on the Chat host, with a real SQLite journal.

A fake queue answers the passive reads and a fake history store records the one dispatch row.
Nothing here touches a PC: the dispatch row is the whole outcome the server can produce.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import oracle_mesh_dispatch as mesh_dispatch
from app import oracle_mesh_read_return_routes as routes
from app import pc_helper_maintenance_host as host
from app import pc_helper_registration_routes as registration_routes
from app.d1_sqlite import SqliteD1
from app.ops_alert_store import D1OpsAlertStore
from app.ops_audit_store import OpsAuditStore
from app.pc_helper_auto_update import AUTO_UPDATE_SWITCH, SELF_HEAL_SWITCH
from app.pc_helper_install import install_command
from app.pc_helper_registration import SOURCE_SHA256, registration_command
from app.pc_updater_self_heal import MAX_ATTEMPTS, RETRY_AFTER, attempt_key

NOW = datetime(2026, 12, 6, 9, 0, tzinfo=timezone.utc)
DEVICE = "node//plain-fixture"
MANAGED = "node//managed-fixture"
UID = "usr_owner"
SUB = "sub_" + "a" * 32
TENANT = "tenant_" + "b" * 32
OLD = "c" * 64
HEAL = {SELF_HEAL_SWITCH: "1"}
SCOPE = {"owner_subject_id": SUB, "account_ref": "account-fixture", "workspace_ref": "workspace-fixture"}
MAP = [{"account_ref": "account-placeholder", "device_id": "placeholder-device",
        "node_ref": "node//placeholder", "root_ref": "pcroot_placeholder",
        "path_relative": "placeholder.txt", "file_path": "C:/placeholder.txt", "command_exec": False}]
#: A link as a freshly connected PC has it: no approved folder at all.
LINK = {"link_id": "pcl_plain", "user_id": UID, "mesh_node_id": DEVICE, "label": "PC", "state": "active",
        "paused_at": None, "roots": []}
PREF = {"link_id": "pcl_plain", "mesh_node_id": DEVICE, "label": "PC", "auto_helper_update": 1,
        "helper_update_dismissed_version": None}
REFRESH_UPDATED = "PADIEM_HELPER_REFRESH:updated:registered"
REFRESH_FAILED = "PADIEM_HELPER_REFRESH:failed:registration_failed"


class Queue:
    """Only existing proxy-shaped reads; ``asked`` proves the PC is never asked for a report."""

    def __init__(self):
        self.links = [dict(LINK)]
        self.accounts = [UID]
        self.preferences = {UID: [dict(PREF)]}
        self.managed = False
        self.managed_ids = []
        self.registration = {}
        self.asked = []
        self.calls = {"scope": 0, "report": 0, "resolve": 0}
        self.report = True
        self.report_at = None  # None: a report that arrived just now
        self.online = True
        self.now = NOW
        self.state = {"helper_status_present": True, "helper_sha256": "b" * 64, "helper_version": "0.3.0-rc2",
                      "updater_source_present": True, "updater_source_sha256": OLD, "updater_task_present": True}

    async def list_managed_device_ids(self):
        return list(self.managed_ids)

    async def list_active_device_ids(self):
        return [DEVICE]

    async def resolve_helper_rollout_device(self, **kw):
        self.calls["resolve"] += 1
        return {"device_id": DEVICE, "managed": self.managed}

    async def device_scope(self, **kw):
        self.calls["scope"] += 1
        return {"device_id": DEVICE, "account_refs": list(self.accounts)} if self.accounts else None

    async def links_for_owner(self, *, user_id):
        return [dict(link) for link in self.links if link["user_id"] == user_id]

    async def list_helper_update_preferences(self, *, user_id):
        active = {(link["link_id"], link["mesh_node_id"]) for link in self.links
                  if link["user_id"] == user_id and link["state"] == "active"
                  and link["paused_at"] is None}
        return [dict(row) for row in self.preferences.get(user_id, [])
                if (row["link_id"], row["mesh_node_id"]) in active]

    async def is_managed_link(self, **kw):
        return False

    async def load(self, **kw):
        # #10235 one Mesh-only online rule: a valid receipt names the mesh
        # source with no Broker credential generation, matching the real store.
        return {"device_id": DEVICE, "connected": self.online,
                "source": "mesh", "credential_generation": None,
                "received_at": self.now.isoformat()}

    async def load_helper_ready(self, **kw):
        self.calls["report"] += 1
        if not self.report:
            return None
        return {"device_id": DEVICE, "received_at": (self.report_at or self.now).isoformat(),
                "state": dict(self.state)}

    async def request_helper_refresh(self, **kw):
        self.asked.append(kw)
        return "asked"

    async def reserve_updater_registration(self, *, device_id, sha256, actor, attempt_id, now):
        row = self.registration.get((device_id, sha256))
        if row is None:
            self.registration[(device_id, sha256)] = {"actor_user_id": actor, "attempt_id": attempt_id,
                                                      "dispatch_id": None, "reason": None}
            return True
        if row["attempt_id"] == attempt_id:
            return True
        if row["reason"] is None:
            return False
        self.registration[(device_id, sha256)] = {"actor_user_id": actor, "attempt_id": attempt_id,
                                                  "dispatch_id": None, "reason": None}
        return True

    async def load_updater_registration(self, *, device_id, sha256):
        return self.registration.get((device_id, sha256))

    async def record_updater_registration(self, *, device_id, sha256, attempt_id, **result):
        row = self.registration.get((device_id, sha256))
        if not row or row["attempt_id"] != attempt_id:
            return
        if result.get("reason") is not None:
            row["reason"] = row["reason"] or result["reason"]
        elif not row["dispatch_id"] and not row["reason"]:
            row.update(result)


class History:
    def __init__(self):
        self.runs = {}
        self.rows = []
        self.done = False
        self.exit_code = 0
        self.termination = "exited"
        self.failed_create = False

    async def ensure_claw_automation_conversation(self, **kw):
        return "chat_" + "a" * 32

    async def record_chat_pc_drive_run(self, **kw):
        self.runs[kw["run_id"]] = kw

    async def get_claw_run(self, uid, run):
        return self.runs.get(run)

    async def get_local_task_correlation(self, *args):
        return None

    async def create_oracle_mesh_dispatch(self, **kw):
        if self.failed_create:
            raise RuntimeError("lost response")
        self.rows.append({**kw, "dispatch_id": "dispatch-%d" % (len(self.rows) + 1)})
        return {"dispatch_id": self.rows[-1]["dispatch_id"], "state": "pending", "expires_at": kw["expires_at"]}

    async def get_oracle_mesh_dispatch_for_owner(self, *, user_id, dispatch_id):
        row = next(item for item in self.rows if item["dispatch_id"] == dispatch_id)
        return {"run_id": row["run_id"], "state": "done" if self.done else "pending", "dispatch_id": dispatch_id,
                "exit_code": self.exit_code, "termination": self.termination}


@pytest.fixture
def rig(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    migrations = Path(__file__).resolve().parents[1] / "migrations"
    for num in (128, 130, 131, 132, 137, 139, 143):
        conn.executescript(next(migrations.glob(str(num) + "_*.sql")).read_text())
    db = SqliteD1(conn)
    queue, history = Queue(), History()
    store = host.HostMaintenanceStore(db)
    state = SimpleNamespace(
        pc_device_pairing_store=queue, mesh_device_presence_store=queue, mesh_device_drive_store=queue,
        history_store=history, ops_audit_store=OpsAuditStore(db), ops_alert_store=D1OpsAlertStore(db),
        control_plane_identity_authority=SimpleNamespace(resolve_connector_owner_scope=lambda: None),
        oracle_mesh_return_source=routes.OracleMeshReturnSource(MAP, "s" * 32, routes.EXECUTION_MODE_MESH),
        pc_maintenance_store=store)
    app = SimpleNamespace(state=state)
    session = SimpleNamespace(session_id="session-fixture", tenant_id=TENANT,
                              subject=SimpleNamespace(subject_id=SUB))
    flags = {"session": True, "scope": True, "subject": SUB, "b54_subject": SUB,
             "receipt": REFRESH_UPDATED, "reads": [], "owners": {UID}, "owner_calls": 0}

    @asynccontextmanager
    async def owner(app, uid):
        assert uid in flags["owners"]
        flags["owner_calls"] += 1
        if not flags["session"]:
            raise ValueError("maintenance_owner_unresolved")
        yield session

    async def read(identity, method, **kw):
        flags["reads"].append(method)
        assert method == "owner_scope"
        return {**SCOPE, "owner_subject_id": flags["subject"]} if flags["scope"] else None

    async def original(*args, **kw):
        return flags["receipt"]

    monkeypatch.setattr(host, "maintenance_owner_context", owner)
    monkeypatch.setattr(host, "mode_connector_read", read)
    monkeypatch.setattr(mesh_dispatch, "mode_connector_read", read)
    monkeypatch.setattr(host, "_now", lambda: queue.now)
    monkeypatch.setattr("app.mcp_gateway_shell._read_original", original)
    yield app, queue, history, flags, store, conn
    conn.close()


def _rounds(app, store, queue, count, *, env=HEAL, step=timedelta(seconds=60)):
    async def go():
        for _ in range(count):
            await host.maintenance_round(app, env, store)
            queue.now += step
    asyncio.run(go())


def _audit(conn):
    return [(row["action"], json.loads(row["detail_json"]))
            for row in conn.execute("SELECT action, detail_json FROM ops_audit_log ORDER BY rowid")]


def _finish_with(history, queue, receipt, flags):
    flags["receipt"] = receipt
    history.done = True


def test_the_switch_off_sends_nothing_and_asks_nothing(rig, caplog):
    app, queue, history, flags, store, conn = rig
    for env in ({}, {AUTO_UPDATE_SWITCH: "1"}, {SELF_HEAL_SWITCH: "0"}):
        _rounds(app, store, queue, 2, env=env)
    assert not history.rows and not history.runs and not flags["reads"] and not queue.asked
    assert conn.execute("SELECT count(*) FROM pc_helper_auto_attempts").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM pc_helper_maintenance_jobs").fetchone()[0] == 0
    assert _audit(conn) == []
    # The ordinary round still lists the PC as not managed, exactly as before the lane existed.
    assert any("managed=no" in r.getMessage() and "outcome=not_managed" in r.getMessage() for r in caplog.records)


def test_an_unmanaged_pc_gets_the_one_fixed_command_and_its_own_receipt_proves_it(rig):
    app, queue, history, flags, store, conn = rig
    _rounds(app, store, queue, 1)
    assert len(history.rows) == 1
    row = history.rows[0]
    assert row["command_text"] == registration_command()
    assert row["user_mode"] is False and row["kind"] == "command" and row["user_id"] == UID
    assert row["device_id"] == row["node_ref"] == DEVICE
    assert history.runs[row["run_id"]]["action"] == "pc_maintenance"
    # The link has no approved folder, and no report was asked for.
    assert LINK["roots"] == [] and queue.asked == []
    history.done = True
    _rounds(app, store, queue, 3)
    assert len(history.rows) == 1
    job = conn.execute("SELECT action, status, outcome, source_sha256, registration_sha256 "
                       "FROM pc_helper_maintenance_jobs").fetchone()
    assert (job["action"], job["status"], job["outcome"]) == ("refresh", "terminal", "verified")
    assert job["source_sha256"] == attempt_key(1) and job["registration_sha256"] == SOURCE_SHA256
    audit = _audit(conn)
    assert [name for name, _ in audit] == [
        "helper_self_heal_evidence_defect", "helper_self_heal_selected", "helper_self_heal_dispatched",
        "helper_self_heal_verified"]
    for _, detail in audit:
        assert detail["lane"] == "updater_self_heal" and detail["source_sha256"] == SOURCE_SHA256
        assert detail["attempt"] == 1
    assert conn.execute("SELECT count(*) FROM ops_alert_outbox").fetchone()[0] == 0
    # Settled: another round for the same PC and pin sends nothing.
    _rounds(app, store, queue, 2, step=timedelta(minutes=20))
    assert len(history.rows) == 1


def test_a_pc_that_never_reported_is_sent_to_once_and_a_current_pc_never(rig):
    app, queue, history, flags, store, conn = rig
    queue.report = False
    _rounds(app, store, queue, 1)
    assert len(history.rows) == 1 and queue.asked == []
    history.done = True
    _rounds(app, store, queue, 3)
    assert conn.execute("SELECT outcome FROM pc_helper_maintenance_jobs").fetchone()[0] == "verified"
    _rounds(app, store, queue, 3, step=timedelta(hours=2))
    assert len(history.rows) == 1  # a proven repair is not repeated for an unknown report
    queue.state.update(updater_source_sha256=SOURCE_SHA256)
    queue.report = True
    _rounds(app, store, queue, 2, step=timedelta(hours=2))
    assert len(history.rows) == 1


def test_a_helper_that_cannot_read_the_updater_is_not_a_reason_to_send(rig):
    # #9124: the helper reports as the signed-in user. What it may not look at is not known, and
    # not known from it says nothing about the updater; a fact it did read still decides.
    app, queue, history, flags, store, conn = rig
    queue.state = {"helper_status_present": True, "helper_sha256": "b" * 64, "helper_version": "0.3.0-rc15",
                   "reported_by": "helper"}
    _rounds(app, store, queue, 3, step=timedelta(hours=2))
    assert history.rows == [] and queue.asked == []
    assert app.state.pc_self_heal_waiting[DEVICE] == "updater_unreadable"
    queue.state.update(updater_source_present=True, updater_source_sha256=SOURCE_SHA256)
    _rounds(app, store, queue, 2, step=timedelta(hours=2))
    assert history.rows == []  # the pinned file, and a task it could not see
    queue.state.update(updater_source_sha256=OLD)
    _rounds(app, store, queue, 1)
    assert len(history.rows) == 1


def test_a_report_that_says_current_or_not_installed_sends_nothing(rig):
    app, queue, history, flags, store, conn = rig
    queue.state.update(updater_source_sha256=SOURCE_SHA256)
    _rounds(app, store, queue, 2)
    queue.state.update(updater_source_sha256=OLD, helper_status_present=False)
    _rounds(app, store, queue, 2)
    assert not history.rows and not history.runs and not flags["reads"]


@pytest.mark.parametrize("case", ["offline", "auto_off", "shared", "no_link", "paused", "scope_foreign",
                                  "owner_session", "managed_pc"])
def test_every_missing_authority_fact_keeps_the_pc_waiting(rig, case):
    app, queue, history, flags, store, conn = rig
    if case == "offline":
        queue.online = False
    elif case == "auto_off":
        queue.preferences[UID][0]["auto_helper_update"] = 0
    elif case == "shared":
        queue.accounts = [UID, "usr_second"]
    elif case == "no_link":
        queue.links = []
    elif case == "paused":
        queue.links[0]["paused_at"] = NOW.isoformat()
    elif case == "scope_foreign":
        flags["subject"] = "sub_" + "f" * 32
    elif case == "owner_session":
        flags["session"] = False
    else:
        queue.managed = True
    _rounds(app, store, queue, 2)
    assert not history.rows
    assert conn.execute("SELECT count(*) FROM pc_helper_maintenance_jobs").fetchone()[0] == 0
    assert queue.asked == []


def test_a_managed_pc_is_left_to_the_managed_lane_and_the_probe_off_round_never_asks(rig, caplog):
    app, queue, history, flags, store, conn = rig
    queue.managed = True
    queue.managed_ids = [DEVICE]
    # Self-heal alone, probe off: the managed lane is idle and sends nothing to a managed PC.
    _rounds(app, store, queue, 2, env={**HEAL, AUTO_UPDATE_SWITCH: "1"})
    assert not history.rows and queue.asked == []
    assert any("outcome=managed_lane_off" in r.getMessage() for r in caplog.records)


def test_the_round_exists_for_the_self_heal_switch_alone(rig):
    assert host.maintenance_timer_wanted({}) is False
    assert host.maintenance_timer_wanted({AUTO_UPDATE_SWITCH: "1"}) is False
    assert host.maintenance_timer_wanted(HEAL) is True
    assert host.maintenance_timer_wanted({AUTO_UPDATE_SWITCH: "1", "MESH_QUEUE_PC_PROBE": "on"}) is True


def test_the_general_system_policy_still_refuses_the_same_pc_while_self_heal_is_on(rig, monkeypatch):
    app, queue, history, flags, store, conn = rig
    from app import mcp_gateway_execution as execution
    from app import platform_admin_authority

    async def admin(**kw):
        return True

    monkeypatch.setattr(platform_admin_authority, "platform_authority_for",
                        lambda request: SimpleNamespace(is_global_model_admin=admin))
    request = SimpleNamespace(app=app)
    # Even an administrator gets no SYSTEM command for a PC without the managed mark ...
    assert asyncio.run(execution._pc_system_mode_allowed(request, uid=UID, device_id=DEVICE)) is False
    monkeypatch.setattr(registration_routes, "_pc_system_mode_allowed", execution._pc_system_mode_allowed)
    # ... and the manual refresh route still answers system_denied without dispatching anything.
    # #9531 후속: 실행 단계의 거절은 설치 판정이 아니라 실패다(화면은 이유를 그대로 적는다).
    verdict = asyncio.run(registration_routes._execute(
        request, owner=(None, UID, TENANT), device=DEVICE, link=dict(LINK),
        plan={"action": "refresh", "reason": "source_changed"}, now=NOW))
    assert verdict == {"action": "failed", "reason": "system_denied"}
    _rounds(app, store, queue, 1)  # self-heal runs for this PC, through its own narrow gate
    assert len(history.rows) == 1 and history.rows[0]["command_text"] == registration_command()


def test_manual_registration_dispatches_without_b62_session(rig, monkeypatch):
    app, queue, history, flags, store, conn = rig
    session = SimpleNamespace(session_id="session-fixture", tenant_id=TENANT,
                              subject=SimpleNamespace(subject_id=SUB))
    target = {"node_ref": DEVICE, "device_id": DEVICE, "link_id": LINK["link_id"]}

    async def allowed(request, *, uid, device_id):
        return True

    async def target_for(request, **kwargs):
        return target, None

    async def stage(request, *, uid, workspace_id, note):
        run = "run_" + "b" * 32
        await history.record_chat_pc_drive_run(user_id=uid, run_id=run, workspace_id=workspace_id,
                                                user_text="x", conversation_id="chat_" + "b" * 32)
        return run, "chat_" + "b" * 32

    monkeypatch.setattr(registration_routes, "maintenance_owner_context", host.maintenance_owner_context)
    monkeypatch.setattr(registration_routes, "_pc_system_mode_allowed", allowed)
    monkeypatch.setattr(registration_routes, "_dispatch_target", target_for)
    monkeypatch.setattr(registration_routes, "_stage_run", stage)
    request = SimpleNamespace(app=app, headers={}, cookies={}, state=SimpleNamespace())
    verdict = asyncio.run(registration_routes._execute(
        request, owner=(session, UID, TENANT), device=DEVICE, link=dict(LINK),
        plan={"action": "refresh", "reason": "source_changed"}, now=NOW))
    assert verdict == {"action": "queued", "reason": "awaiting_receipt"}
    assert len(history.rows) == 1 and history.rows[0]["command_text"] == registration_command()


def test_manual_registration_refuses_link_revoked_before_write(rig, monkeypatch):
    app, queue, history, flags, store, conn = rig
    session = SimpleNamespace(session_id="session-fixture", tenant_id=TENANT,
                              subject=SimpleNamespace(subject_id=SUB))
    target = {"node_ref": DEVICE, "device_id": DEVICE, "link_id": LINK["link_id"]}

    async def allowed(request, *, uid, device_id):
        return True

    async def target_for(request, **kwargs):
        return target, None

    async def stage(request, *, uid, workspace_id, note):
        run = "run_" + "b" * 32
        await history.record_chat_pc_drive_run(user_id=uid, run_id=run, workspace_id=workspace_id,
                                               user_text="x", conversation_id="chat_" + "b" * 32)
        return run, "chat_" + "b" * 32

    async def revoke_at_boundary(*args, **kwargs):
        queue.links = []
        return None

    monkeypatch.setattr(mesh_dispatch, "final_link_denial", revoke_at_boundary)
    monkeypatch.setattr(registration_routes, "maintenance_owner_context", host.maintenance_owner_context)
    monkeypatch.setattr(registration_routes, "_pc_system_mode_allowed", allowed)
    monkeypatch.setattr(registration_routes, "_dispatch_target", target_for)
    monkeypatch.setattr(registration_routes, "_stage_run", stage)
    request = SimpleNamespace(app=app, headers={}, cookies={}, state=SimpleNamespace())
    verdict = asyncio.run(registration_routes._execute(
        request, owner=(session, UID, TENANT), device=DEVICE, link=dict(LINK),
        plan={"action": "refresh", "reason": "source_changed"}, now=NOW))
    assert verdict == {"action": "failed", "reason": "dispatch_refused"}
    assert not history.rows


def _dispatch_direct(app, queue, history, command, **over):
    session = SimpleNamespace(session_id="session-fixture", tenant_id=TENANT,
                              subject=SimpleNamespace(subject_id=SUB))
    run = "run_" + "a" * 32
    asyncio.run(history.record_chat_pc_drive_run(
        user_id=UID, run_id=run, workspace_id=TENANT, user_text="x", conversation_id="chat_" + "a" * 32))

    async def before():
        return True

    args = dict(command=command, wire={"run_id": run, "device_id": DEVICE, "confirmed": True},
                trusted_owner=(session, UID, TENANT),
                files_target={"node_ref": DEVICE, "device_id": DEVICE, "link_id": "pcl_plain"},
                user_mode=False, ttl_seconds=300, maintenance_before_write=before, updater_self_heal=True)
    args.update(over)
    request = SimpleNamespace(app=app, headers={}, cookies={}, state=SimpleNamespace())
    return asyncio.run(routes.dispatch_oracle_mesh_command_intent(request, **args))


def test_dispatch_refuses_mismatched_canonical_subject_or_missing_active_link(rig, monkeypatch):
    app, queue, history, flags, store, conn = rig
    from app import pc_work_context
    from padiem_control_plane import b54_identity_bridge

    async def b62(request, owner_id):
        return TENANT, SimpleNamespace(session_id="session-fixture", tenant_id=TENANT,
                                       subject=SimpleNamespace(subject_id=SUB))

    async def b54(authority, owner_id):
        return SimpleNamespace(auth_session=SimpleNamespace(
            session_id="session-fixture", tenant_id=TENANT,
            subject=SimpleNamespace(subject_id=flags["b54_subject"])))

    async def read(identity, method, **kw):
        return {**SCOPE, "owner_subject_id": flags["subject"]}

    monkeypatch.setattr(pc_work_context, "_resolve_owner_session", b62)
    monkeypatch.setattr(b54_identity_bridge, "resolve_current_b54_canonical_session", b54)
    monkeypatch.setattr(pc_work_context, "mode_connector_read", read)
    user = {"maintenance_before_write": None, "updater_self_heal": False}
    flags["b54_subject"] = "sub_" + "f" * 32
    assert _dispatch_direct(app, queue, history, registration_command(), **user).status_code != 200
    assert not history.rows
    flags["b54_subject"] = SUB
    queue.links = []
    assert _dispatch_direct(app, queue, history, registration_command(), **user).status_code != 200
    assert not history.rows


def test_the_dispatch_gate_admits_only_the_pinned_refresh_and_refuses_everything_else(rig, monkeypatch):
    app, queue, history, flags, store, conn = rig
    manifest = {"version": "0.3.0-rc6", "sha256": "a" * 64,
                "download_url": "https://downloads.padiem.net/pc-helper/0.3.0-rc6/padiem-user-helper.exe",
                "min_supported_version": "0.3.0-rc1"}
    fixed = registration_command()
    for refused in (fixed + " ", fixed + ";Get-Process", fixed.replace(SOURCE_SHA256, "e" * 64),
                    "Get-Process", "whoami", install_command(manifest), ""):
        result = _dispatch_direct(app, queue, history, refused)
        assert result.status_code in (403, 422), refused[:40]
    assert not history.rows
    # The SYSTEM-only, owner-only, five-minute, confirmed shape is part of the gate.
    session = SimpleNamespace(session_id="session-fixture", tenant_id=TENANT,
                              subject=SimpleNamespace(subject_id=SUB))

    async def verified(request):
        return session, None

    async def workspace(request, uid, owner_session):
        return TENANT

    monkeypatch.setattr(mesh_dispatch, "_verified_owner_request", verified)
    monkeypatch.setattr(mesh_dispatch, "current_user_id", lambda request: UID)
    monkeypatch.setattr(mesh_dispatch, "_dispatch_workspace_id", workspace)
    for over in ({"user_mode": True}, {"ttl_seconds": 301}, {"ttl_seconds": None}, {"background": True},
                 {"read_only": True}, {"trusted_owner": None}, {"files_target": None},
                 {"maintenance_before_write": None}, {"helper_update_control": True},
                 {"wire": {"run_id": "run_" + "a" * 32, "device_id": DEVICE}}):
        result = _dispatch_direct(app, queue, history, fixed, **over)
        assert result.status_code != 200, over
    assert not history.rows
    ok = _dispatch_direct(app, queue, history, fixed)
    assert ok.status_code == 200 and len(history.rows) == 1
    assert history.rows[0]["command_text"] == fixed and history.rows[0]["user_mode"] is False


def test_the_install_command_is_not_part_of_the_self_heal_exception(rig):
    app, queue, history, flags, store, conn = rig
    manifest = {"version": "0.3.0-rc6", "sha256": "a" * 64,
                "download_url": "https://downloads.padiem.net/pc-helper/0.3.0-rc6/padiem-user-helper.exe",
                "min_supported_version": "0.3.0-rc1"}
    app.state.pc_pairing_user_helper_url = manifest["download_url"]
    app.state.pc_pairing_user_helper_sha256 = manifest["sha256"]
    command = install_command(manifest)
    # Without the self-heal marker the managed lane's own gate takes the install command ...
    assert _dispatch_direct(app, queue, history, command, updater_self_heal=False).status_code == 200
    assert len(history.rows) == 1 and history.rows[0]["command_text"] == command
    # ... with it, the install command is refused, whatever else holds.
    assert _dispatch_direct(app, queue, history, command).status_code == 403
    assert len(history.rows) == 1


def test_a_failure_is_shown_with_its_reason_and_tried_again_on_a_later_round(rig, monkeypatch):
    app, queue, history, flags, store, conn = rig
    queue.report_at = NOW  # nobody looks again: the stored report stays the one from before the repairs
    _rounds(app, store, queue, 1)
    _finish_with(history, queue, REFRESH_FAILED, flags)
    _rounds(app, store, queue, 3)
    job = conn.execute("SELECT status, outcome FROM pc_helper_maintenance_jobs").fetchone()
    assert (job["status"], job["outcome"]) == ("terminal", "registration_failed")
    assert len(history.rows) == 1  # inside the retry spacing: nothing more is sent
    monkeypatch.setenv(SELF_HEAL_SWITCH, "1")
    request = SimpleNamespace(app=app)
    observation = asyncio.run(queue.load_helper_ready())
    shown = asyncio.run(registration_routes.registration_view(
        request, device=DEVICE, row=observation, now=queue.now, allowed=False))
    assert shown == {"action": "failed", "reason": "registration_failed", "retry": "scheduled"}
    audit = _audit(conn)
    assert ("helper_self_heal_registration_failed", {"outcome": "registration_failed", "lane": "updater_self_heal",
                                                      "source_sha256": SOURCE_SHA256, "attempt": 1}) in audit
    assert conn.execute("SELECT count(*) FROM ops_alert_outbox").fetchone()[0] == 0  # a retry is not an incident
    # The next period: a second attempt under its own key, then success.
    history.done = False
    flags["receipt"] = REFRESH_UPDATED
    queue.now += RETRY_AFTER
    _rounds(app, store, queue, 1)
    assert len(history.rows) == 2 and history.rows[1]["command_text"] == registration_command()
    history.done = True
    _rounds(app, store, queue, 3)
    outcomes = [row[0] for row in conn.execute(
        "SELECT outcome FROM pc_helper_maintenance_jobs ORDER BY created_at")]
    assert outcomes == ["registration_failed", "verified"]
    assert {row[0] for row in conn.execute("SELECT source_sha256 FROM pc_helper_maintenance_jobs")} == {
        attempt_key(1), attempt_key(2)}
    shown = asyncio.run(registration_routes.registration_view(
        request, device=DEVICE, row=observation, now=queue.now, allowed=False))
    assert shown == {"action": "updated", "reason": "registered"}


def test_the_budget_ends_after_the_last_attempt_and_alerts_once(rig, monkeypatch):
    app, queue, history, flags, store, conn = rig
    flags["receipt"] = REFRESH_FAILED
    for _ in range(MAX_ATTEMPTS + 2):
        history.done = False
        _rounds(app, store, queue, 1)
        history.done = True
        _rounds(app, store, queue, 3)
        queue.now += RETRY_AFTER
    assert len(history.rows) == MAX_ATTEMPTS
    _rounds(app, store, queue, 3, step=timedelta(hours=3))
    assert len(history.rows) == MAX_ATTEMPTS
    alerts = [row[0] for row in conn.execute("SELECT label FROM ops_alert_outbox")]
    assert len(alerts) == 1
    monkeypatch.setenv(SELF_HEAL_SWITCH, "1")
    observation = asyncio.run(queue.load_helper_ready())
    shown = asyncio.run(registration_routes.registration_view(
        SimpleNamespace(app=app), device=DEVICE, row=observation, now=queue.now, allowed=False))
    assert shown == {"action": "failed", "reason": "registration_failed", "retry": "exhausted"}


def test_a_pc_that_must_be_reinstalled_is_not_retried_and_is_reported_once(rig):
    app, queue, history, flags, store, conn = rig
    flags["receipt"] = "PADIEM_HELPER_REFRESH:reinstall_required:status_missing"
    _rounds(app, store, queue, 1)
    history.done = True
    _rounds(app, store, queue, 3)
    _rounds(app, store, queue, 3, step=timedelta(hours=3))
    assert len(history.rows) == 1
    assert conn.execute("SELECT outcome FROM pc_helper_maintenance_jobs").fetchone()[0] == "status_missing"
    assert conn.execute("SELECT count(*) FROM ops_alert_outbox").fetchone()[0] == 1


def test_an_unconfirmed_dispatch_is_a_failure_that_is_retried_later(rig):
    app, queue, history, flags, store, conn = rig
    history.failed_create = True
    _rounds(app, store, queue, 3)
    assert not history.rows
    row = conn.execute("SELECT status, outcome FROM pc_helper_maintenance_jobs").fetchone()
    assert (row["status"], row["outcome"]) == ("terminal", "dispatch_unconfirmed")
    history.failed_create = False
    _rounds(app, store, queue, 1)
    assert not history.rows  # inside the retry spacing nothing is sent again
    queue.now += RETRY_AFTER
    _rounds(app, store, queue, 1)
    assert len(history.rows) == 1 and history.rows[0]["command_text"] == registration_command()
    assert [r[0] for r in conn.execute("SELECT source_sha256 FROM pc_helper_maintenance_jobs ORDER BY created_at")
            ] == [attempt_key(1), attempt_key(2)]


def test_the_admin_column_keeps_the_old_wording_while_the_switch_is_off(rig, monkeypatch):
    app, queue, history, flags, store, conn = rig
    monkeypatch.delenv(SELF_HEAL_SWITCH, raising=False)
    observation = asyncio.run(queue.load_helper_ready())
    shown = asyncio.run(registration_routes.registration_view(
        SimpleNamespace(app=app), device=DEVICE, row=observation, now=queue.now, allowed=False))
    assert shown == {"action": "reinstall_required", "reason": "system_denied"}
    monkeypatch.setenv(SELF_HEAL_SWITCH, "1")
    shown = asyncio.run(registration_routes.registration_view(
        SimpleNamespace(app=app), device=DEVICE, row=observation, now=queue.now, allowed=False))
    assert shown == {"action": "pending", "reason": "self_heal_pending"}
    queue.online = False
    _rounds(app, store, queue, 1)
    shown = asyncio.run(registration_routes.registration_view(
        SimpleNamespace(app=app), device=DEVICE, row=observation, now=queue.now, allowed=False))
    assert shown == {"action": "pending", "reason": "offline"}


def test_a_defect_in_a_report_taken_after_a_proven_repair_is_repaired_again_within_the_budget(rig, monkeypatch):
    app, queue, history, flags, store, conn = rig
    queue.report_at = NOW
    _rounds(app, store, queue, 1)
    history.done = True
    _rounds(app, store, queue, 3)
    assert conn.execute("SELECT outcome FROM pc_helper_maintenance_jobs").fetchone()[0] == "verified"
    monkeypatch.setenv(SELF_HEAL_SWITCH, "1")
    # The report is refreshed after the proof and shows the task gone again.
    queue.report_at = None
    queue.state.update(updater_task_present=False)
    shown = asyncio.run(registration_routes.registration_view(
        SimpleNamespace(app=app), device=DEVICE, row=asyncio.run(queue.load_helper_ready()),
        now=queue.now, allowed=False))
    assert shown == {"action": "pending", "reason": "self_heal_pending"}
    history.done = False
    queue.now += RETRY_AFTER
    _rounds(app, store, queue, 1)
    assert len(history.rows) == 2 and history.rows[1]["command_text"] == registration_command()


def test_self_heal_never_resolves_its_target_from_the_deployment_map(rig):
    app, queue, history, flags, store, conn = rig
    row = {"account_ref": SCOPE["account_ref"], "device_id": DEVICE, "node_ref": DEVICE,
           "root_ref": "pcroot_fixture", "path_relative": "x.txt", "file_path": "C:/x.txt", "command_exec": True}
    app.state.oracle_mesh_return_source = routes.OracleMeshReturnSource([row], "s" * 32, routes.EXECUTION_MODE_MESH)
    fixed = registration_command()
    # The same call without the self-heal marker is something the deployment map would admit ...
    assert _dispatch_direct(app, queue, history, fixed, files_target=None, updater_self_heal=False).status_code == 200
    assert len(history.rows) == 1
    # ... with it, the target must be the owner's own link: the map cannot stand in.
    assert _dispatch_direct(app, queue, history, fixed, files_target=None).status_code == 403
    assert len(history.rows) == 1


def test_an_unresolved_owner_session_is_looked_up_once_an_hour_not_every_round(rig):
    app, queue, history, flags, store, conn = rig
    flags["session"] = False
    _rounds(app, store, queue, 3, step=timedelta(minutes=15))
    assert flags["owner_calls"] == 1 and not history.rows
    queue.now += RETRY_AFTER
    _rounds(app, store, queue, 1)
    assert flags["owner_calls"] == 2 and not history.rows
    flags["session"] = True
    queue.now += RETRY_AFTER
    _rounds(app, store, queue, 1)
    assert flags["owner_calls"] > 2 and len(history.rows) == 1  # the dispatch re-reads the session itself


def _lines(caplog, outcome):
    return [r.getMessage() for r in caplog.records
            if r.getMessage().startswith("pc_maintenance_candidate ") and "outcome=" + outcome + " " in r.getMessage() + " "]


def _hourly_clock(monkeypatch, queue):
    """The once-per-hour log throttle follows the rig's own clock."""
    monkeypatch.setattr(host, "time", SimpleNamespace(monotonic=lambda: (queue.now - NOW).total_seconds()))


def _reads(queue):
    return sum(queue.calls.values())


@pytest.mark.parametrize(("case", "outcome"), [
    ("shared", "owner_ambiguous"), ("no_owner", "owner_missing"), ("no_link", "link_missing"),
    ("auto_off", "owner_auto_update_off"), ("current", "already_current"), ("not_installed", "helper_not_installed"),
    ("setting_missing", "owner_setting_missing"),
])
def test_a_verdict_that_stays_true_is_checked_once_an_hour_and_logged_once(rig, monkeypatch, caplog, case, outcome):
    app, queue, history, flags, store, conn = rig
    _hourly_clock(monkeypatch, queue)
    if case == "shared":
        queue.accounts = [UID, "usr_second"]
    elif case == "no_owner":
        queue.accounts = []
    elif case == "no_link":
        queue.links = []
    elif case == "auto_off":
        queue.preferences[UID][0]["auto_helper_update"] = 0
    elif case == "current":
        queue.state.update(updater_source_sha256=SOURCE_SHA256)
    elif case == "not_installed":
        queue.state.update(helper_status_present=False)
    else:
        queue.preferences = {}
    _rounds(app, store, queue, 1)
    first = _reads(queue)
    assert first > 0 and len(_lines(caplog, outcome)) == 1
    _rounds(app, store, queue, 40)  # forty more minutes of minute-long rounds
    assert _reads(queue) == first and len(_lines(caplog, outcome)) == 1
    assert not history.rows
    queue.now += timedelta(minutes=30)  # past the hour: looked at, and said, once more
    _rounds(app, store, queue, 1)
    assert _reads(queue) > first and len(_lines(caplog, outcome)) == 2


def test_a_held_pc_is_looked_at_again_after_the_hour_and_healed_when_the_verdict_changed(rig, monkeypatch):
    app, queue, history, flags, store, conn = rig
    _hourly_clock(monkeypatch, queue)
    queue.accounts = [UID, "usr_second"]
    _rounds(app, store, queue, 5)
    assert not history.rows
    queue.accounts = [UID]  # the second account unlinked the PC: nothing is retried before the hour is over
    _rounds(app, store, queue, 5)
    assert not history.rows
    queue.now += timedelta(hours=1)
    _rounds(app, store, queue, 1)
    assert len(history.rows) == 1 and history.rows[0]["command_text"] == registration_command()


def test_an_offline_pc_is_not_held_it_is_healed_on_the_round_after_it_returns(rig, monkeypatch, caplog):
    app, queue, history, flags, store, conn = rig
    _hourly_clock(monkeypatch, queue)
    queue.online = False
    _rounds(app, store, queue, 6)
    assert queue.calls["scope"] >= 6 and not history.rows  # looked at on every round
    assert len(_lines(caplog, "offline")) == 1  # but said once an hour
    queue.online = True
    _rounds(app, store, queue, 1)
    assert len(history.rows) == 1


def test_the_retry_wait_ends_at_the_moment_the_budget_allows_not_an_hour_after_the_last_look(rig, monkeypatch):
    app, queue, history, flags, store, conn = rig
    _hourly_clock(monkeypatch, queue)
    flags["receipt"] = REFRESH_FAILED
    _rounds(app, store, queue, 1)
    history.done = True
    _rounds(app, store, queue, 3)
    settled = conn.execute("SELECT updated_at FROM pc_helper_auto_attempts").fetchone()[0]
    assert len(history.rows) == 1
    history.done = False
    flags["receipt"] = REFRESH_UPDATED
    queue.now = datetime.fromisoformat(settled.replace("Z", "+00:00")) + RETRY_AFTER - timedelta(seconds=1)
    _rounds(app, store, queue, 1, step=timedelta(seconds=0))
    assert len(history.rows) == 1
    queue.now += timedelta(seconds=1)
    _rounds(app, store, queue, 1)
    assert len(history.rows) == 2


def test_a_settled_attempt_returns_the_round_to_its_idle_cadence(rig):
    app, queue, history, flags, store, conn = rig
    flags["receipt"] = REFRESH_FAILED
    _rounds(app, store, queue, 1)
    assert asyncio.run(store.in_flight()) is True and asyncio.run(host.next_delay(store)) == host.INTERVAL
    history.done = True
    _rounds(app, store, queue, 3)
    assert asyncio.run(store.in_flight()) is False
    assert asyncio.run(host.next_delay(store)) == host.IDLE_INTERVAL

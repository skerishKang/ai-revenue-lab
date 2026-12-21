from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

from app import oracle_mesh_dispatch as mesh_dispatch
from app import oracle_mesh_engine_auth as mesh_engine_auth
from app import oracle_mesh_read_return_routes as routes
from app import pc_helper_maintenance_host as host
from app.d1_sqlite import SqliteD1
from app.ops_alert_store import D1OpsAlertStore
from app.ops_audit_store import OpsAuditStore

NOW = datetime(2026, 11, 23, tzinfo=timezone.utc)
DEVICE = "node//managed-fixture"
UID = "usr_owner"
OTHER_UID = "usr_other"
ADMIN = "usr_admin"
#: The real target resolver; the rig below replaces the module attribute.
REAL_TARGET = routes._engine_pc_files_target
SUB = "sub_" + "a" * 32
TENANT = "tenant_" + "b" * 32
RELEASE = {"version": "0.3.0-rc2", "sha256": "a" * 64,
           "download_url": "https://downloads.padiem.net/pc-helper/0.3.0-rc2/padiem-user-helper.exe",
           "min_supported_version": "0.3.0-rc1"}
LINK = {"mesh_node_id": DEVICE, "state": "active", "paused_at": None,
        "managed_at": NOW.isoformat(), "managed_by": "usr_admin", "user_id": UID,
        "link_id": "pcl_fixture"}
ENV = {"PADIEM_PC_HELPER_AUTO_UPDATE_ENABLED": "1"}
SCOPE = {"owner_subject_id": SUB, "account_ref": "account-fixture", "workspace_ref": "workspace-fixture"}
#: The deployment ownership map as production holds it: one stale file-lane
#: placeholder that names neither this account nor this PC. The maintenance
#: path must work without it and must never read a pair from it.
MAP = [{"account_ref": "account-placeholder", "device_id": "placeholder-device",
        "node_ref": "node//placeholder", "root_ref": "pcroot_placeholder",
        "path_relative": "placeholder.txt", "file_path": "C:/placeholder.txt",
        "command_exec": False}]
#: The link owner's own #8204 setting row, as the owner-scoped list returns it.
PREFERENCE = {"link_id": LINK["link_id"], "mesh_node_id": DEVICE, "label": "PC",
              "auto_helper_update": 1, "helper_update_dismissed_version": None}


class Queue:
    """No PC execution; only existing proxy-shaped methods."""
    def __init__(self):
        self.links = [LINK]
        self.preferences = {UID: [dict(PREFERENCE)]}
        self.registration = {}
        self.state = {"helper_status_present": True, "helper_sha256": "b" * 64,
                      "helper_version": "0.3.0-rc1", "updater_source_present": True,
                      "updater_source_sha256": "c" * 64, "updater_task_present": True,
                      "self_heal_task_present": True}
        self.now = NOW
        self.online = True
        self.resolved = DEVICE

    async def list_managed_device_ids(self):
        return [DEVICE]

    async def list_active_device_ids(self):
        return [DEVICE, "node//general-fixture"]

    async def resolve_helper_rollout_device(self, **kw):
        return {"device_id": self.resolved, "managed": True}

    async def managed_owner_for_device(self, **kw):
        return self.links

    async def list_helper_update_preferences(self, *, user_id):
        # Owner-scoped, like the real store: another account's rows never appear.
        return [dict(row) for row in self.preferences.get(user_id, [])]

    async def load(self, **kw):
        # #10235 one Mesh-only online rule: a valid receipt names the mesh
        # source with no Broker credential generation, matching the real store.
        return {"device_id": DEVICE, "connected": self.online,
                "source": "mesh", "credential_generation": None,
                "received_at": self.now.isoformat()}

    async def load_helper_ready(self, **kw):
        return {"device_id": DEVICE, "received_at": self.now.isoformat(), "state": self.state}

    async def reserve_updater_registration(self, *, device_id, sha256, actor, attempt_id, now):
        key = (device_id, sha256)
        self.registration.setdefault(key, {"actor_user_id": actor, "attempt_id": attempt_id,
                                           "dispatch_id": None, "reason": None})
        return self.registration[key]["attempt_id"] == attempt_id

    async def load_updater_registration(self, *, device_id, sha256):
        return self.registration.get((device_id, sha256))

    async def record_updater_registration(self, *, device_id, sha256, attempt_id, **result):
        row = self.registration.get((device_id, sha256))
        if not row or row["attempt_id"] != attempt_id:
            return
        if result.get("reason") is not None:
            # A terminal verdict may follow a dispatch; reason is writable once.
            if row["reason"] is None:
                row["reason"] = result["reason"]
            return
        if not row["dispatch_id"] and not row["reason"]:
            row.update(result)


class History:
    def __init__(self):
        self.runs = {}
        self.rows = []
        self.failed = False
        self.done = False
        self.before_create = None

    async def ensure_claw_automation_conversation(self, **kw):
        return "chat_" + "a" * 32

    async def record_chat_pc_drive_run(self, **kw):
        self.runs[kw["run_id"]] = kw

    async def get_claw_run(self, uid, run):
        return self.runs.get(run)

    async def get_local_task_correlation(self, *args):
        return None

    async def create_oracle_mesh_dispatch(self, **kw):
        self.rows.append(kw)
        if self.failed:
            raise RuntimeError("lost response")
        return {"dispatch_id": "dispatch-fixture", "state": "pending", "expires_at": kw["expires_at"]}

    async def get_oracle_mesh_dispatch_for_owner(self, **kw):
        return {"run_id": self.rows[-1]["run_id"], "state": "done" if self.done else "pending",
                "exit_code": getattr(self, "exit_code", 0), "termination": getattr(self, "termination", "exited"),
                "dispatch_id": "dispatch-fixture"}


@pytest.fixture
def rig(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    migrations = Path(__file__).resolve().parents[2] / "migrations"
    for num in (128, 130, 131, 132, 137, 139, 143):
        conn.executescript(next(migrations.glob(str(num) + "_*.sql")).read_text())
    db = SqliteD1(conn)
    queue, history = Queue(), History()
    state = SimpleNamespace(
        pc_device_pairing_store=queue, mesh_device_presence_store=queue, mesh_device_drive_store=queue,
        history_store=history, ops_audit_store=OpsAuditStore(db), ops_alert_store=D1OpsAlertStore(db),
        control_plane_identity_authority=SimpleNamespace(resolve_connector_owner_scope=lambda: None),
        oracle_mesh_return_source=routes.OracleMeshReturnSource(
            MAP, "s" * 32, routes.EXECUTION_MODE_MESH),
        pc_pairing_user_helper_url=RELEASE["download_url"], pc_pairing_user_helper_sha256=RELEASE["sha256"])
    app = SimpleNamespace(state=state)
    session = SimpleNamespace(session_id="session-fixture", tenant_id=TENANT,
                              subject=SimpleNamespace(subject_id=SUB))
    flags = {"session": True, "scope": True, "admin": True, "precontact": False, "stage": "internal",
             "target": DEVICE, "revoked_after_run": False, "owners": {UID}}

    @asynccontextmanager
    async def owner(app, uid):
        assert uid in flags["owners"]
        if not flags["session"] or (flags["revoked_after_run"] and history.runs):
            raise ValueError("maintenance_owner_unresolved")
        yield session

    flags["reads"] = []

    async def read(identity, method, **kw):
        flags["reads"].append(method)
        # 2026-11-24 decision: maintenance asks only for the owner scope. A
        # native connector enrollment consent read would be a regression.
        assert method == "owner_scope", "maintenance must not read enrollment consent"
        return SCOPE if flags["scope"] else None

    async def route_read(*args, **kwargs):
        if flags["precontact"]:
            raise RuntimeError("authority unavailable before row creation")
        return await read(*args, **kwargs)

    async def target(*args, **kw):
        return {"authorized": True, **SCOPE,
                "target": {"node_ref": flags["target"], "device_id": flags["target"],
                           "link_id": LINK["link_id"]}}, None

    async def admin(**kw):
        return flags["admin"]

    async def rollout(state, candidate):
        return {"initialized": True, "stage": flags["stage"], "percent": 10,
                "stable": {**candidate, "version": "0.3.0-rc1"}, "target": candidate}

    monkeypatch.setattr(host, "maintenance_owner_context", owner)
    monkeypatch.setattr(host, "mode_connector_read", read)
    monkeypatch.setattr(routes, "mode_connector_read", route_read)
    monkeypatch.setattr(mesh_dispatch, "mode_connector_read", route_read)
    monkeypatch.setattr(mesh_engine_auth, "mode_connector_read", route_read)
    monkeypatch.setattr(routes, "_engine_pc_files_target", target)
    monkeypatch.setattr(host, "platform_authority_for", lambda req: SimpleNamespace(is_global_model_admin=admin))
    monkeypatch.setattr(host, "load_plan", rollout)
    monkeypatch.setattr(host, "_now", lambda: queue.now)
    monkeypatch.setattr(host, "helper_manifest", lambda state: RELEASE)
    monkeypatch.setattr("app.pc_helper_version_routes.helper_manifest", lambda state: RELEASE)
    store = host.HostMaintenanceStore(db)
    yield app, queue, history, flags, store, conn
    conn.close()

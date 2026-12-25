import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pytest
from starlette.responses import JSONResponse

from app import pc_helper_update_routes as routes
from app import pc_file_exchange_routes as files
from app import oracle_mesh_read_return_routes as mesh

DISPATCH = "dsp_" + "a" * 32
RAN = {"state": "done", "exit_code": 0}
NOW = datetime(2026, 11, 21, tzinfo=timezone.utc)
LINK = "link-a"
DEVICE = "node//pc-a"


class Store:
    def __init__(self):
        self.row = {"link_id": LINK, "mesh_node_id": DEVICE, "label": "Work PC",
                    "auto_helper_update": 1, "helper_update_dismissed_version": None}
        self.writes = []
        self.owners = ["alice"]

    async def list_helper_update_preferences(self, *, user_id):
        return [self.row] if user_id == "alice" else []

    async def device_scope(self, *, device_id):
        assert device_id == DEVICE
        return {"account_refs": self.owners}

    async def set_helper_update_preference(self, *, user_id, link_id, **kw):
        assert (user_id, link_id) == ("alice", LINK)
        self.writes.append(kw)
        if "auto" in kw:
            self.row["auto_helper_update"] = int(kw["auto"])
        else:
            self.row["helper_update_dismissed_version"] = kw["dismissed_version"]
        return True


class History:
    """The PC's side of a staged command: the rows its reads answer, the last one again and again."""

    def __init__(self, *rows):
        self.rows, self.reads, self.readers = list(rows) or [RAN], 0, []

    async def get_oracle_mesh_dispatch_for_owner(self, *, user_id, dispatch_id):
        assert dispatch_id == DISPATCH
        self.readers.append(user_id)
        self.reads += 1
        row = self.rows.pop(0) if self.rows[1:] else self.rows[0]
        if isinstance(row, Exception):
            raise row
        return row


def staged(seconds=600):
    """What the dispatcher answers for one queued command."""
    until = datetime.now(timezone.utc) + timedelta(seconds=seconds)
    return {"dispatch_id": DISPATCH, "state": "pending", "expires_at": until.isoformat().replace("+00:00", "Z")}


def body(result):
    return json.loads(result.body)


@pytest.fixture
def setup(monkeypatch):
    store = Store()
    sent = []
    req = NS(app=NS(state=NS(pc_device_pairing_store=store, history_store=History())), path_params={"link_id": LINK},
             user="alice", payload={}, online=True, latest="0.4.0", required=False, seconds=600)
    monkeypatch.setattr(routes, "current_user_id", lambda r: r.user)
    monkeypatch.setattr(routes, "_now", lambda: NOW)

    async def get_body(r):
        return r.payload

    async def presence(_store, *, device_id, now):
        assert now == NOW and device_id == DEVICE
        return {"online": req.online}

    async def version(_state, *, device_id, now):
        assert now == NOW and device_id == DEVICE
        return {"helper_version": "0.3.0", "latest_version": req.latest,
                "update_available": True, "update_required": req.required}

    async def owner(r):
        return NS(tenant_id="tenant"), r.user, "workspace"

    async def target(*_args, **kwargs):
        assert kwargs["link"]["mesh_node_id"] == DEVICE
        return {"node_ref": DEVICE, "device_id": DEVICE}, None

    async def stage(*_args, **_kwargs):
        return ("run", "conversation")

    async def dispatch(_request, **kw):
        sent.append(kw)
        return JSONResponse({"ok": True, "dispatch": staged(req.seconds)})

    from app import pc_device_pairing_routes as pairing
    monkeypatch.setattr(routes, "_body", get_body)
    monkeypatch.setattr(pairing, "_presence_view", presence)
    monkeypatch.setattr(routes, "load_update_view", version)
    monkeypatch.setattr(files, "_owner", owner)
    monkeypatch.setattr(files, "_dispatch_target", target)
    monkeypatch.setattr(files, "_stage_run", stage)
    monkeypatch.setattr(mesh, "dispatch_oracle_mesh_command_intent", dispatch)
    monkeypatch.setattr(files, "RESULT_POLL_SECONDS", 0)
    return req, store, sent

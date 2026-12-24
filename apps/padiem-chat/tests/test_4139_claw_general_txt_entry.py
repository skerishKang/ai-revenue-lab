"""#4139 narrow Claw conversation entry and canonical pending history checks."""
from __future__ import annotations


import asyncio
from types import SimpleNamespace

from app import connector_txt_read_routes as connector
from app.history import D1HistoryStore, PRODUCT_SCOPE_CHAT
from _support.claw_local_task_result import _accounts, _open_database


def run(coro):
    return asyncio.run(coro)


def test_pending_history_binds_original_owner_conversation_without_success(tmp_path):
    history = D1HistoryStore(_open_database(tmp_path / "chat.sqlite3"))
    accounts = _accounts(history)
    owner = next(value for key, value in accounts.items() if "owner" in key)
    run_id = "run_" + "f" * 24
    cid = run(history.record_txt_pending_run(
        user_id=owner, run_id=run_id, workspace_id="tenant.ws.1",
        user_text="내 PC의 notes/report.txt 읽어줘", conversation_id=None,
    ))
    row = run(history.get_claw_run(owner, run_id))
    assert row["status"] == "pending"
    assert row["conversation_id"] == cid and row["workspace_id"] == "tenant.ws.1"
    conversation = run(history.get_conversation(owner, cid, product_scope=PRODUCT_SCOPE_CHAT))
    assert conversation is not None
    assert [message["role"] for message in conversation["messages"]] == ["user"]
    assert run(history.get_claw_run("foreign", run_id)) is None


def test_one_registered_device_auto_target_multi_requires_chooser(monkeypatch):
    async def auth(request):
        return SimpleNamespace(session_id="session.owner"), None
    monkeypatch.setattr(connector, "_verified_owner_request", auth)

    class Identity:
        async def resolve_connector_owner_scope(self, *, session_id):
            assert session_id == "session.owner"
            return {"account_ref": "account.canonical", "workspace_ref": "workspace.canonical"}

    class Broker:
        def __init__(self, names):
            self.names = names
            self.profiles = []
        async def owner_device_directory(self, *, account_ref, workspace_ref):
            assert (account_ref, workspace_ref) == ("account.canonical", "workspace.canonical")
            return {"available": True, "devices": [
                {"canonical_state": "paired_offline", "binding": {
                    "device_id": name, "binding_ref": "binding." + name,
                    "account_ref": account_ref, "workspace_ref": workspace_ref,
                }} for name in self.names
            ]}
        async def resolve_device_binding(self, *, account_ref, workspace_ref, device_id):
            assert device_id in self.names
            return {"binding_ref": "binding." + device_id}
        async def installed_txt_execution_profile(self, **kwargs):
            self.profiles.append(kwargs)
            return r"C:\Python313\python.exe"

    broker = Broker(["pc1"])
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        control_plane_identity_authority=Identity(),
        connector_txt_read_source=broker,
    )))
    device_id, denial = run(connector.choose_verified_txt_device(request))
    assert (device_id, denial) == ("pc1", None)
    assert broker.profiles[0]["device_id"] == "pc1"

    broker.names = ["pc1", "pc2"]
    device_id, denial = run(connector.choose_verified_txt_device(request))
    assert device_id is None and denial.status_code == 409
    assert b"txt_read_device_selection_required" in denial.body
    device_id, denial = run(connector.choose_verified_txt_device(
        request, selected_device_id="pc2",
    ))
    assert device_id == "pc2" and denial is None


def test_absent_installed_profile_fails_closed_before_pending_history(monkeypatch):
    async def auth(request):
        return SimpleNamespace(session_id="session.owner"), None
    monkeypatch.setattr(connector, "_verified_owner_request", auth)

    class Identity:
        async def resolve_connector_owner_scope(self, *, session_id):
            return {"account_ref": "account.canonical", "workspace_ref": "workspace.canonical"}

    class Broker:
        async def owner_device_directory(self, **kwargs):
            return {"available": True, "devices": [{
                "canonical_state": "paired_offline",
                "binding": {"device_id": "pc1", "binding_ref": "binding.pc1",
                            "account_ref": "account.canonical",
                            "workspace_ref": "workspace.canonical"},
            }]}
        async def resolve_device_binding(self, **kwargs):
            return {"binding_ref": "binding.pc1"}
        async def installed_txt_execution_profile(self, **kwargs):
            raise RuntimeError("LOCAL2 supply is absent")

    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        control_plane_identity_authority=Identity(),
        connector_txt_read_source=Broker(),
    )))
    device_id, denial = run(connector.choose_verified_txt_device(request))
    assert device_id is None and denial.status_code == 503
    assert b"txt_read_execution_profile_unavailable" in denial.body

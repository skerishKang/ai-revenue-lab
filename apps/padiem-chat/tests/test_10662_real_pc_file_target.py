"""End-to-end target proof for the six owner PC-file routes."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parent))

import app.pc_file_exchange_routes as exchange
import _support.pc_device_pairing as pairing
from _support.pc_file_exchange import NODE, OWNER, QUARTERLY, _Request, _answer, _links
from app.chat_pc_drive import _check_mesh_grant
from app.oracle_mesh_engine_auth import _engine_pc_files_target
from app.oracle_mesh_read_return_routes import EXECUTION_MODE_MESH, _response


class _Identity:
    async def resolve_connector_owner_scope(self, *, session_id):
        return {"account_ref": "test-account", "workspace_ref": "test-workspace"}


class _Source:
    configured = True
    execution_mode = EXECUTION_MODE_MESH

    def command_target(self, *, account_ref, device_id=None):
        return None


def _setup(monkeypatch, *, second=False, revoked=False, uid=OWNER, broken=False):
    store, (first, other) = _links(second=second, revoke=revoked)
    if broken:
        async def links_for_owner(*, user_id):
            raise RuntimeError("store unavailable")
        store.links_for_owner = links_for_owner
    state = SimpleNamespace(
        pc_device_pairing_store=store,
        history_store=SimpleNamespace(record_chat_pc_drive_run=lambda **kw: _run(kw)),
        oracle_mesh_return_source=_Source(),
        control_plane_identity_authority=_Identity(),
    )
    session = SimpleNamespace(session_id="session", tenant_id="tenant")
    monkeypatch.setattr(exchange, "auth_ready", lambda _: True)
    monkeypatch.setattr(exchange, "current_user_id", lambda _: uid)
    monkeypatch.setattr(exchange, "_resolve_chat_owner", lambda *_: _ready((session, "subject", "workspace")))
    monkeypatch.setattr(exchange, "_check_mesh_grant", _check_mesh_grant)
    monkeypatch.setattr(exchange, "_engine_pc_files_target", _engine_pc_files_target)
    sent = []

    async def cmd(_request, *, command, wire, trusted_owner, tool_call_ref,
                  files_target, **kwargs):
        sent.append((wire["device_id"], files_target["node_ref"], command,
                     [root["path"] for root in files_target["roots"]]))
        return _response({"ok": True, "dispatch": {"dispatch_id": "dsp_" + "a" * 32,
            "run_id": wire["run_id"], "state": "pending", "expires_at": "2099-01-01T00:00:00.000Z",
            "kind": "command"}})

    async def read(_request, *, wire, target, root, relative, **kwargs):
        sent.append((wire["device_id"], target["node_ref"], root + "/" + relative,
                     [entry["path"] for entry in target["roots"]]))
        return _response({"ok": True, "dispatch": {"dispatch_id": "dsp_" + "a" * 32,
            "run_id": wire["run_id"], "state": "pending", "expires_at": "2099-01-01T00:00:00.000Z",
            "kind": "read"}})

    monkeypatch.setattr(exchange, "dispatch_oracle_mesh_command_intent", cmd)
    monkeypatch.setattr(exchange, "dispatch_oracle_mesh_file_read_intent", read)
    return state, sent, first["link_id"], other["link_id"] if other else None


async def _run(_kw):
    return "chat_" + "c" * 32


def _ready(value):
    async def done():
        return value
    return done()


def test_all_six_routes_use_real_grant_and_real_engine_target(monkeypatch):
    state, sent, link_id, _ = _setup(monkeypatch)
    routes = [
        (exchange.pc_file_exchange_browse, {"path": QUARTERLY}),
        (exchange.pc_file_exchange_find, {"name": "draft.txt"}),
        (exchange.pc_file_exchange_fetch, {"path": QUARTERLY + "/draft.txt"}),
        (exchange.pc_file_exchange_save, {"path": QUARTERLY + "/draft.txt", "content": "x"}),
        (exchange.pc_file_exchange_move, {"path": QUARTERLY + "/draft.txt", "destination": QUARTERLY + "/moved.txt"}),
        (exchange.pc_file_exchange_delete, {"path": QUARTERLY + "/draft.txt"}),
    ]
    for route, body in routes:
        body["link_id"] = link_id
        status, result = _answer(pairing.run(route(_Request(state, body=body))))
        assert status == 200 and result["ok"] is True, (route.__name__, result)
    assert len(sent) == 6
    assert all(device == NODE and target == NODE for device, target, _, _ in sent)
    assert all(any("분기보고" in path for path in roots) for _, _, _, roots in sent)


def test_foreign_link_revoked_link_and_missing_owner_are_refused_before_dispatch(monkeypatch):
    for options, body in [({}, {"link_id": "pclink_" + "f" * 32, "path": QUARTERLY}),
                          ({"revoked": True}, {"path": QUARTERLY}),
                          ({"uid": "usr_" + "b" * 32}, {"path": QUARTERLY})]:
        state, sent, link_id, _ = _setup(monkeypatch, **options)
        if options == {}:
            body["link_id"] = "pclink_" + "f" * 32
        status, _ = _answer(pairing.run(exchange.pc_file_exchange_browse(_Request(state, body=body))))
        assert status >= 400 and sent == []


def test_all_six_paths_refuse_directory_store_failure_without_dispatch(monkeypatch):
    route_bodies = [
        (exchange.pc_file_exchange_browse, {"path": QUARTERLY}),
        (exchange.pc_file_exchange_find, {"name": "draft.txt"}),
        (exchange.pc_file_exchange_fetch, {"path": QUARTERLY + "/draft.txt"}),
        (exchange.pc_file_exchange_save, {"path": QUARTERLY + "/draft.txt", "content": "x"}),
        (exchange.pc_file_exchange_move, {"path": QUARTERLY + "/draft.txt", "destination": QUARTERLY + "/moved.txt"}),
        (exchange.pc_file_exchange_delete, {"path": QUARTERLY + "/draft.txt"}),
    ]
    for route, body in route_bodies:
        state, sent, _, _ = _setup(monkeypatch, broken=True)
        status, result = _answer(pairing.run(route(_Request(state, body=body))))
        assert status == 503 and result["ok"] is False and sent == [], route.__name__


def test_all_six_paths_refuse_a_foreign_link_id_without_dispatch(monkeypatch):
    route_bodies = [
        (exchange.pc_file_exchange_browse, {"path": QUARTERLY}),
        (exchange.pc_file_exchange_find, {"name": "draft.txt"}),
        (exchange.pc_file_exchange_fetch, {"path": QUARTERLY + "/draft.txt"}),
        (exchange.pc_file_exchange_save, {"path": QUARTERLY + "/draft.txt", "content": "x"}),
        (exchange.pc_file_exchange_move, {"path": QUARTERLY + "/draft.txt", "destination": QUARTERLY + "/moved.txt"}),
        (exchange.pc_file_exchange_delete, {"path": QUARTERLY + "/draft.txt"}),
    ]
    for route, body in route_bodies:
        state, sent, _, _ = _setup(monkeypatch)
        body["link_id"] = "pclink_" + "f" * 32
        status, _ = _answer(pairing.run(route(_Request(state, body=body))))
        assert status >= 400 and sent == [], route.__name__


def test_all_six_paths_refuse_revoked_link_without_dispatch(monkeypatch):
    route_bodies = [
        (exchange.pc_file_exchange_browse, {"path": QUARTERLY}),
        (exchange.pc_file_exchange_find, {"name": "draft.txt"}),
        (exchange.pc_file_exchange_fetch, {"path": QUARTERLY + "/draft.txt"}),
        (exchange.pc_file_exchange_save, {"path": QUARTERLY + "/draft.txt", "content": "x"}),
        (exchange.pc_file_exchange_move, {"path": QUARTERLY + "/draft.txt", "destination": QUARTERLY + "/moved.txt"}),
        (exchange.pc_file_exchange_delete, {"path": QUARTERLY + "/draft.txt"}),
    ]
    for route, body in route_bodies:
        state, sent, link_id, _ = _setup(monkeypatch, revoked=True)
        body["link_id"] = link_id
        status, _ = _answer(pairing.run(route(_Request(state, body=body))))
        assert status >= 400 and sent == [], route.__name__


def test_all_six_paths_refuse_an_unlinked_member_without_dispatch(monkeypatch):
    route_bodies = [
        (exchange.pc_file_exchange_browse, {"path": QUARTERLY}),
        (exchange.pc_file_exchange_find, {"name": "draft.txt"}),
        (exchange.pc_file_exchange_fetch, {"path": QUARTERLY + "/draft.txt"}),
        (exchange.pc_file_exchange_save, {"path": QUARTERLY + "/draft.txt", "content": "x"}),
        (exchange.pc_file_exchange_move, {"path": QUARTERLY + "/draft.txt", "destination": QUARTERLY + "/moved.txt"}),
        (exchange.pc_file_exchange_delete, {"path": QUARTERLY + "/draft.txt"}),
    ]
    for route, body in route_bodies:
        state, sent, _, _ = _setup(monkeypatch, uid="usr_" + "b" * 32)
        status, _ = _answer(pairing.run(route(_Request(state, body=body))))
        assert status >= 400 and sent == [], route.__name__


def test_all_six_paths_refuse_outside_and_parent_paths_without_dispatch(monkeypatch):
    route_bodies = [
        (exchange.pc_file_exchange_browse, {"path": "C:/outside"}),
        (exchange.pc_file_exchange_find, {"name": "draft.txt", "folder": "../outside"}),
        (exchange.pc_file_exchange_fetch, {"path": QUARTERLY + "/../outside.txt"}),
        (exchange.pc_file_exchange_save, {"path": QUARTERLY + "/../outside.txt", "content": "x"}),
        (exchange.pc_file_exchange_move, {"path": QUARTERLY + "/draft.txt", "destination": "C:/outside.txt"}),
        (exchange.pc_file_exchange_delete, {"path": QUARTERLY + "/../outside.txt"}),
    ]
    for route, body in route_bodies:
        state, sent, link_id, _ = _setup(monkeypatch)
        body["link_id"] = link_id
        status, _ = _answer(pairing.run(route(_Request(state, body=body))))
        assert status >= 400 and sent == [], route.__name__


def test_two_owner_pcs_dispatch_only_to_the_selected_link(monkeypatch):
    state, sent, first_id, second_id = _setup(monkeypatch, second=True)
    status, _ = _answer(pairing.run(exchange.pc_file_exchange_browse(
        _Request(state, body={"link_id": second_id, "path": "D:/그림"}))))
    assert status == 200 and len(sent) == 1
    assert sent[0][0] != NODE and sent[0][0] == sent[0][1]

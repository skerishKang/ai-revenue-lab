"""#9758 stage 2 - the server stages phone file work and refuses the rest.

A link that says it is a phone takes list/read/search/move as structured
file jobs on the command lane; every other operation is refused by the
server before anything is staged. A move rides the existing write gates
(signed Engine call, scope claim, upstream approval) and an explicit
unconfirmed marker refuses it. The kind itself is an optional claim word:
absent or unknown values keep today's PC behavior byte for byte.
"""
from __future__ import annotations

import json

import pytest

from _support.pc_device_pairing import (
    NODE,
    OWNER,
    PC_PAIRING_CLAIM_PATH,
    PC_PAIRING_PATH,
    PcPairingError,
    app_with,
    client,
    run,
    store,
)
from _support.pc_read_dispatch import (
    LIST_CALL,
    NODE as DISPATCH_NODE,
    READ_CALL,
    ROOT,
    RUN,
    _base_payload,
    _dispatch,
    _owner_link,
    _state,
)

MOVE_CALL = RUN + ":move_file:" + "e" * 24
SEARCH_CALL = RUN + ":search_files:" + "f" * 24
WRITE_CALL = RUN + ":write_file:" + "1" * 24


def _phone_state(monkeypatch, *, kind: str | None = "phone"):
    link = _owner_link(DISPATCH_NODE)
    if kind is not None:
        link["device_kind"] = kind
    return _state(monkeypatch, links=[link])


def _staged_gateway(state, body):
    row = state.history_store.rows[body["dispatch"]["dispatch_id"]]
    return row, json.loads(row["command_text"])


# -- pairing kind: optional, backward compatible ------------------------------

def test_claim_with_phone_kind_stores_phone_and_unknown_stays_pc():
    async def journey():
        app = app_with(store())
        async with client(app) as session:
            issued = await session.post(PC_PAIRING_PATH, json={})
            code = issued.json()["pairing"]["code"]
            claimed = await session.post(
                PC_PAIRING_CLAIM_PATH,
                json={"code": code, "mesh_node_id": NODE, "device_kind": "phone"},
            )
            assert claimed.status_code == 202, claimed.text
            listed = await session.get(PC_PAIRING_PATH)
            return claimed.json(), listed.json()

    body, listed = run(journey())
    assert body["link"]["device_kind"] == "phone"
    links = listed.get("links") or []
    assert any(link.get("device_kind") == "phone" for link in links)


def test_claim_without_kind_and_with_unknown_kind_stay_pc():
    async def journey():
        pairing = store()
        first = await pairing.issue_code(user_id=OWNER, issued_at=_now_value())
        await pairing.redeem_code(
            code=first["code"], mesh_node_id=NODE, label=None, now=_now_value(),
            device_kind="tablet",
        )
        links = await pairing.list_links(user_id=OWNER)
        return links

    links = run(journey())
    assert links[0]["device_kind"] == "pc"


def test_claim_with_wrong_kind_type_is_refused():
    async def journey():
        app = app_with(store())
        async with client(app) as session:
            issued = await session.post(PC_PAIRING_PATH, json={})
            code = issued.json()["pairing"]["code"]
            claimed = await session.post(
                PC_PAIRING_CLAIM_PATH,
                json={"code": code, "mesh_node_id": NODE, "device_kind": 7},
            )
            return claimed.status_code, claimed.json()

    status, body = run(journey())
    assert status == 400
    assert body["error"]["code"] == "pc_pairing_body_invalid"


def _now_value():
    from datetime import datetime, timezone

    return datetime.now(timezone.utc)


# -- dispatch: phone staging ----------------------------------------------------

def test_phone_list_reads_and_search_stage_file_jobs(monkeypatch):
    state = _phone_state(monkeypatch)

    status, body = _dispatch(state, _base_payload())
    assert status == 200, body
    row, gateway = _staged_gateway(state, body)
    assert row["kind"] == "command"
    assert gateway == {"op": "claw.pc.list_files", "path": ROOT, "depth": 1, "offset": 0}
    assert row["job_operation"]["phone_file"] is True
    assert row["job_operation"]["op"] == "list"
    assert row["read_only"] is True

    status, body = _dispatch(state, _base_payload(
        op="read", path="notes.txt", tool_call_ref=READ_CALL,
    ))
    assert status == 200, body
    row, gateway = _staged_gateway(state, body)
    assert gateway == {"op": "claw.pc.read_file", "path": ROOT + "/notes.txt"}

    status, body = _dispatch(state, _base_payload(
        op="search", path=".", query="notes", search_mode="name", tool_call_ref=SEARCH_CALL,
    ))
    assert status == 200, body
    row, gateway = _staged_gateway(state, body)
    assert gateway["op"] == "claw.pc.search_files"
    assert gateway["name_contains"] == "notes"


def test_phone_move_stages_confirmed_after_existing_gates(monkeypatch):
    state = _phone_state(monkeypatch)
    status, body = _dispatch(state, _base_payload(
        op="move", path="notes.txt", destination="moved.txt", tool_call_ref=MOVE_CALL,
        confirmed=True,
    ))
    assert status == 200, body
    row, gateway = _staged_gateway(state, body)
    assert gateway == {
        "op": "claw.pc.move_file", "path": ROOT + "/notes.txt",
        "destination": ROOT + "/moved.txt", "confirmed": True,
    }
    assert row["read_only"] is False


def test_phone_move_without_confirmation_is_refused_and_not_staged(monkeypatch):
    state = _phone_state(monkeypatch)
    before = dict(state.history_store.rows)
    status, body = _dispatch(state, _base_payload(
        op="move", path="notes.txt", destination="moved.txt", tool_call_ref=MOVE_CALL,
    ))
    assert status == 403, body
    assert body["error"]["code"] == "pc_phone_move_unconfirmed"
    assert state.history_store.rows == before


def test_phone_move_with_explicit_unconfirmed_marker_is_refused(monkeypatch):
    state = _phone_state(monkeypatch)
    before = dict(state.history_store.rows)
    status, body = _dispatch(state, _base_payload(
        op="move", path="notes.txt", destination="moved.txt",
        tool_call_ref=MOVE_CALL, confirmed=False,
    ))
    assert status == 403, body
    assert body["error"]["code"] == "pc_phone_move_unconfirmed"
    assert state.history_store.rows == before


def test_phone_copy_stages_confirmed_structured_job(monkeypatch):
    state = _phone_state(monkeypatch)
    status, body = _dispatch(state, _base_payload(
        op="copy", path="notes.txt", destination="notes-copy.txt", tool_call_ref=MOVE_CALL,
        confirmed=True,
    ))
    assert status == 200, body
    row, gateway = _staged_gateway(state, body)
    assert gateway == {
        "op": "claw.pc.copy_file", "path": ROOT + "/notes.txt",
        "destination": ROOT + "/notes-copy.txt", "confirmed": True,
    }
    assert row["read_only"] is False


def test_phone_copy_explicit_unconfirmed_is_refused(monkeypatch):
    state = _phone_state(monkeypatch)
    status, body = _dispatch(state, _base_payload(
        op="copy", path="notes.txt", destination="notes-copy.txt",
        tool_call_ref=MOVE_CALL, confirmed=False,
    ))
    assert status == 403, body
    assert body["error"]["code"] == "pc_phone_copy_unconfirmed"
    assert state.history_store.rows == {}


def test_pc_link_never_runs_phone_copy(monkeypatch):
    state = _phone_state(monkeypatch, kind=None)
    status, body = _dispatch(state, _base_payload(
        op="copy", path="notes.txt", destination="notes-copy.txt",
        tool_call_ref=MOVE_CALL, confirmed=True,
    ))
    assert status == 422, body
    assert body["error"]["code"] == "oracle_mesh_file_op_invalid"
    assert state.history_store.rows == {}


@pytest.mark.parametrize("overrides", [
    {"op": "write", "path": "notes.txt", "content": "x", "tool_call_ref": WRITE_CALL},
    {"op": "search", "path": ".", "query": "notes", "search_mode": "content",
     "tool_call_ref": SEARCH_CALL},
    {"op": "read_chunk", "path": "notes.txt", "offset": 0, "length": 10,
     "tool_call_ref": READ_CALL},
])
def test_phone_unsupported_operations_are_refused_by_the_server(monkeypatch, overrides):
    state = _phone_state(monkeypatch)
    status, body = _dispatch(state, _base_payload(**overrides))
    assert status == 422, body
    assert body["error"]["code"] == "pc_phone_unsupported"
    assert body["error"]["message"] == "휴대폰은 이 작업을 지원하지 않습니다."
    assert state.history_store.rows == {}


def test_pc_link_without_kind_keeps_the_shell_lane(monkeypatch):
    state = _phone_state(monkeypatch, kind=None)
    status, body = _dispatch(state, _base_payload())
    assert status == 200, body
    row = state.history_store.rows[body["dispatch"]["dispatch_id"]]
    assert "Get-ChildItem -LiteralPath" in row["command_text"]
    assert not (row.get("job_operation") or {}).get("phone_file")


def test_register_route_rejects_a_client_supplied_node():
    async def journey():
        app = app_with(store())
        app.state.pc_device_keys_enabled = True
        async with client(app) as session:
            rejected = await session.post(
                PC_PAIRING_CLAIM_PATH,
                json={
                    "code": "any-code", "install_token": "any-token",
                    "device_key_wrap_public": "ab" * 32,
                    "device_kind": "phone", "mesh_node_id": NODE,
                },
            )
            return rejected.status_code, rejected.json()

    status, body = run(journey())
    assert status == 400
    assert body["error"]["code"] == "pc_pairing_body_invalid"


def test_phone_link_without_approved_roots_stages_nothing(monkeypatch):
    link = _owner_link(DISPATCH_NODE)
    link["device_kind"] = "phone"
    link["roots"] = []
    state = _state(monkeypatch, links=[link])
    # Link-only authority (the legacy map lane off): an unapproved link is
    # not quietly replaced by the deployment map.
    state.oracle_mesh_legacy_map_lane = False
    status, body = _dispatch(state, _base_payload(device_id=DISPATCH_NODE))
    assert status != 200, body
    assert state.history_store.rows == {}


def test_issue_shows_code_and_token_once_and_the_list_never_does():
    async def journey():
        app = app_with(store())
        async with client(app) as session:
            issued = await session.post(PC_PAIRING_PATH, json={})
            listed = await session.get(PC_PAIRING_PATH)
            return issued.status_code, issued.json(), listed.json()

    status, body, listed = run(journey())
    assert status == 201
    pairing = body["pairing"]
    assert pairing["code"]
    assert pairing["expires_at"]
    token = pairing["install_token"]
    assert token
    listed_text = json.dumps(listed, ensure_ascii=False)
    assert pairing["code"] not in listed_text
    assert token not in listed_text


def test_register_route_passes_phone_shares_and_refuses_them_without_phone():
    captured = {}

    class _FakeStore:
        async def redeem_code(self, **kwargs):
            captured.update(kwargs)
            return {
                "outcome": "issued",
                "device_key": {
                    "version": "1", "ephemeral_public": "ab" * 32,
                    "nonce": "cd" * 12, "ciphertext": "ef" * 48,
                },
                "node": "phone-abc123",
            }

        async def record_claim_failure(self, **kwargs):
            return None

    def wrap_hex():
        return "ab" * 32

    async def journey():
        app = app_with(_FakeStore())
        app.state.pc_device_keys_enabled = True
        async with client(app) as session:
            accepted = await session.post(PC_PAIRING_CLAIM_PATH, json={
                "code": "any-code", "install_token": "any-token",
                "device_key_wrap_public": wrap_hex(), "device_kind": "phone",
                "shares": ["/storage/emulated/0/Download"],
            })
            refused = await session.post(PC_PAIRING_CLAIM_PATH, json={
                "code": "any-code", "install_token": "any-token",
                "device_key_wrap_public": wrap_hex(),
                "shares": ["/storage/emulated/0/Download"],
            })
            return accepted.status_code, accepted.json(), refused.status_code, refused.json()

    status, body, refused_status, _refused_body = run(journey())
    assert status == 201, body
    assert captured["device_key_registration"]["shares"] == ["/storage/emulated/0/Download"]
    assert refused_status == 400


def test_phone_root_approval_accepts_only_reported_candidates():
    async def journey():
        pairing = store()
        issued = await pairing.issue_code(user_id=OWNER, issued_at=_now_value())
        link = await pairing.redeem_code(
            code=issued["code"], mesh_node_id=NODE, label=None, now=_now_value(),
            verified=True, device_kind="phone",
        )
        download = "/storage/emulated/0/Download"
        await pairing.seed_share_candidates(
            owner=OWNER, link=link,
            candidates=[{"path": download, "mapped_drive": None, "label": "Download"}],
            moment=_now_value().isoformat(),
        )
        approved = await pairing.approve_root(
            user_id=OWNER, link_id=link["link_id"], path=download, now=_now_value(),
        )
        refused = None
        try:
            await pairing.approve_root(
                user_id=OWNER, link_id=link["link_id"],
                path="/storage/emulated/0/Secret", now=_now_value(),
            )
        except PcPairingError as exc:
            refused = exc
        return approved, refused

    approved, refused = run(journey())
    assert approved["state"] == "active"
    assert refused is not None

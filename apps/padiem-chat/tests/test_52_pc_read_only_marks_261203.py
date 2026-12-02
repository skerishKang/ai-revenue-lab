"""#52 follow-up: every PC command that only reads carries the server's read_only mark.

A read_only command whose console answered nothing is sent once more by the executor,
and the queue hands a read-only claim out again after a run-out lease. The web file
exchange's browse and find only read the PC, as do the drive list and host name the
owner's natural question maps to, so they carry the mark. A command that writes,
moves or deletes never does: it may already have run. A file fetch stays on the read
lane it always used.
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import app.pc_file_exchange_routes as exchange  # noqa: E402
import _support.pc_device_pairing as pairing  # noqa: E402
from _support.claw_general_modules import patch_bound  # noqa: E402
from _support.pc_file_exchange import QUARTERLY, _Request, _answer, _state  # noqa: E402
from app import chat_pc_command as chat_lane  # noqa: E402
from app import claw_general_pc_command as claw_lane  # noqa: E402
from app.claw_general_pc_intent import _natural_pc_query_command  # noqa: E402

DRIVES = _natural_pc_query_command("내 PC 드라이브 목록 보여줘")
HOST = _natural_pc_query_command("내 PC 호스트 이름 알려줘")
DATABASES = _natural_pc_query_command("내 PC에 데이터베이스가 있나?")


def _call(route, state, body):
    return _answer(pairing.run(route(_Request(state, body=body))))


def test_browse_carries_read_only(monkeypatch):
    state, captured, link_id, _ = _state(monkeypatch)
    status, body = _call(exchange.pc_file_exchange_browse, state, {"link_id": link_id, "path": "."})
    assert status == 200, body
    assert [call["read_only"] for call in captured] == [True]


def test_both_steps_of_a_find_carry_read_only(monkeypatch):
    state, captured, link_id, _ = _state(monkeypatch)
    status, first = _call(exchange.pc_file_exchange_find, state, {"name": "견적서", "link_id": link_id})
    assert status == 200, first
    status, body = _call(exchange.pc_file_exchange_find, state, {
        "name": "견적서", "link_id": link_id, "run_id": first["run_id"],
        "folder": QUARTERLY + "/2026", "remaining": [QUARTERLY + "/사진"]})
    assert status == 200, body
    assert [call["read_only"] for call in captured] == [True, True]


@pytest.mark.parametrize("route,body", [
    (exchange.pc_file_exchange_save, {"path": "축사.txt", "content": "본문입니다"}),
    (exchange.pc_file_exchange_move, {"path": "축사/초안.txt", "destination": "축사/최종.txt"}),
    (exchange.pc_file_exchange_delete, {"path": "축사/초안.txt"}),
])
def test_a_change_never_carries_read_only(monkeypatch, route, body):
    state, captured, link_id, _ = _state(monkeypatch)
    status, answer = _call(route, state, {**body, "link_id": link_id})
    assert status == 200, answer
    assert len(captured) == 1 and captured[0]["read_only"] is False


def test_a_fetch_stays_on_the_read_lane(monkeypatch):
    state, captured, link_id, _ = _state(monkeypatch)
    status, body = _call(exchange.pc_file_exchange_fetch, state, {"path": "1분기.md", "link_id": link_id})
    assert status == 200, body
    assert [call.get("read") for call in captured] == [True]


def _recording_intent(monkeypatch):
    calls = []

    async def intent(request, *, command, wire, **kwargs):
        calls.append({"command": command, **kwargs})
        return SimpleNamespace(status_code=200)

    import app.oracle_mesh_read_return_routes as mesh

    monkeypatch.setattr(mesh, "dispatch_oracle_mesh_command_intent", intent)
    return calls


class _ChatStore:
    async def begin_chat_stream_turn(self, **fields):
        return "chat_conversation_52"

    async def update_claw_run_status(self, uid, run_id, status):
        return None


def _chat_dispatch(command):
    return asyncio.run(chat_lane.dispatch_chat_pc_command(
        object(), uid="owner", raw={}, user_text="내 PC 확인", command=command,
        pc_context={"pc_tools": {"device_id": "dev_52"}, "subject_id": "s", "workspace_id": "w"},
        conversation_id=None, store=_ChatStore(),
    ))


def _claw_dispatch(monkeypatch, command):
    async def session_reference(request, data):
        return None, None

    async def stage(**fields):
        return "claw_conversation_52"

    async def workspace(request, uid):
        return "w"

    import app.claw_memory_routes as memory

    for name, value in (
        ("_resolve_intake_session_reference", session_reference),
        ("auth_ready", lambda request: True),
        ("current_user_id", lambda request: "owner"),
        ("_claw_general_sse", lambda *args, **kwargs: SimpleNamespace(status_code=200)),
    ):
        patch_bound(monkeypatch, name, value, modules=[claw_lane])
    monkeypatch.setattr(memory, "_resolve_memory_workspace", workspace)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        history_store=SimpleNamespace(record_txt_pending_run=stage))))
    return asyncio.run(claw_lane._dispatch_user_command_request(
        request, user_text="내 PC 확인", command=command, data={"device_id": "dev_52"}))


@pytest.mark.parametrize("command,read_only", [
    (DRIVES, True), (HOST, True), (DATABASES, False), ("Remove-Item C:/temp/x.txt", False),
])
def test_the_chat_lane_marks_only_the_fixed_short_reads(monkeypatch, command, read_only):
    calls = _recording_intent(monkeypatch)
    assert _chat_dispatch(command).status_code == 200
    assert calls[0]["command"] == command
    assert calls[0].get("read_only", False) is read_only


@pytest.mark.parametrize("command,read_only", [
    (DRIVES, True), (HOST, True), (DATABASES, False), ("Remove-Item C:/temp/x.txt", False),
])
def test_the_claw_lane_marks_only_the_fixed_short_reads(monkeypatch, command, read_only):
    calls = _recording_intent(monkeypatch)
    assert _claw_dispatch(monkeypatch, command).status_code == 200
    assert calls[0]["command"] == command
    assert calls[0].get("read_only", False) is read_only


def test_the_fixed_queries_are_what_the_owners_words_map_to():
    assert DRIVES.startswith("Get-PSDrive ") and HOST == "hostname.exe"
    assert DATABASES.startswith("Get-ChildItem -Path C:\\ -Recurse")
    assert json.dumps([DRIVES, HOST])

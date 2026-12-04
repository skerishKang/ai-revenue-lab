"""#106 pc_search: 검색이 retry_key 로 시작돼도, 멈추기를 search_id 로 해도 cursor 만으로 이어진다.

- 기록 이름: retry_key 로 시작한 검색은 큐가 호출 이름(tool_call_ref)을 비워 두므로 run 이름으로 적고,
  결과가 돌아올 때도 같은 run 이름으로 찾는다. 평범한 호출은 그대로 호출 이름을 쓴다.
- search_id: 관리자 검색 답은 검색 시작 id(search_id)와 쪽마다 새로 만드는 next_cursor 가 다르다.
  멈추기에 search_id 를 줘도 기록을 찾는다. 두 값이 같으면(회원 검색) 따로 적지 않는다.
- 결과 경로: 실제 저장소와 실제 결과 경로에서, retry_key 로 시작한 검색의 결과가 그 기록에 cursor 를 잇는다.
- 호출 경로: 처음 검색을 보낼 때 retry_key 가 있으면 run 이름으로 적는다.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from types import SimpleNamespace

import pytest

from app import oracle_mesh_engine_files as engine
from app import member_grade_access as grade
from app import oracle_mesh_read_return_routes as routes
from app.pc_search_cursor import attach_search_cursor, remember_search_call, resolve_search_continuation

from _support.multi_tool_result_storage import (
    ACCOUNT, CONVERSATION, DEVICE, NODE, OWNER, SECRET, TENANT_WS, WORKSPACE, _database,
    _dispatch_arguments, _store)

KEYED_RUN = "mcp_file_" + "1" * 32
KEYED_REF = KEYED_RUN + ":search_files:" + "a" * 24
CALL_REF = "chat_pcq_" + "2" * 32 + ":search_files:" + "b" * 24
NEXT = "walk_" + "a" * 32
SEARCH = "walk_" + "c" * 32
OTHER = "walk_" + "d" * 32


class Recorder:
    """The store calls the Chat server makes, kept in memory like the queue keeps them."""

    def __init__(self):
        self.rows = {}
        self.calls = []

    async def remember_search_call(self, *, user_id, tool_call_ref, search_query, search_path, search_mode):
        self.calls.append(("remember", tool_call_ref))
        self.rows.setdefault((user_id, tool_call_ref), {
            "search_query": search_query, "search_path": search_path,
            "search_mode": search_mode, "cursors": []})
        return True

    async def attach_search_cursor(self, *, user_id, tool_call_ref, cursor, search_id=None):
        self.calls.append(("attach", tool_call_ref, cursor, search_id))
        row = self.rows.get((user_id, tool_call_ref))
        if row is not None:
            row["cursors"] = [cursor] + ([search_id] if search_id else [])
        return True

    async def read_pc_search_cursor(self, *, user_id, cursor):
        for (owner, _ref), row in self.rows.items():
            if owner == user_id and cursor in row["cursors"]:
                return {key: row[key] for key in ("search_query", "search_path", "search_mode")}
        return None

    async def forget_search(self, *, user_id, tool_call_ref=None, cursor=None):
        self.calls.append(("forget", tool_call_ref, cursor))
        for key in [key for key, row in self.rows.items()
                    if key[0] == user_id and (key[1] == tool_call_ref or cursor in row["cursors"])]:
            del self.rows[key]
        return True


def _answer(next_cursor=NEXT, search_id=SEARCH, more=True):
    return json.dumps({"output": json.dumps({
        "ok": True, "status": "running" if more else "completed", "entries": [],
        "has_more": more, "continuation_allowed": more,
        "next_cursor": next_cursor if more else None, "search_id": search_id})})


# ── 기록 이름 ───────────────────────────────────────────────────────────────


def test_a_keyed_search_is_recorded_under_its_run_and_a_plain_one_under_its_call():
    from app.pc_search_cursor import search_record_ref

    assert search_record_ref(tool_call_ref=KEYED_REF, keyed_run_id=KEYED_RUN) == KEYED_RUN
    assert search_record_ref(tool_call_ref=CALL_REF, keyed_run_id=None) == CALL_REF


def test_a_result_names_its_record_by_call_or_by_the_keyed_run_only():
    from app.pc_search_cursor import dispatched_search_ref

    assert dispatched_search_ref({"tool_call_ref": CALL_REF, "run_id": "chat_pcq_" + "2" * 32}) == CALL_REF
    assert dispatched_search_ref({"tool_call_ref": None, "run_id": KEYED_RUN}) == KEYED_RUN
    # A shell or broker command has neither a call ref nor a keyed run: nothing to link.
    assert dispatched_search_ref({"tool_call_ref": None, "run_id": "chat_pcq_" + "2" * 32}) is None
    assert dispatched_search_ref({"tool_call_ref": None, "run_id": "mcp_file_xyz"}) is None
    assert dispatched_search_ref(None) is None


@pytest.mark.asyncio
async def test_a_keyed_search_page_and_stop_are_found_by_cursor_after_its_result():
    history = Recorder()
    await remember_search_call(history, uid=OWNER, tool_call_ref=KEYED_RUN, query="보고서", path=".", mode="name")
    await attach_search_cursor(history, uid=OWNER, tool_call_ref=KEYED_RUN, raw=_answer())
    page = await resolve_search_continuation(
        history, uid=OWNER, arguments={"cursor": NEXT}, tool_name="pc_search")
    assert page == {"cursor": NEXT, "query": "보고서", "path": ".", "recursive": True}


# ── search_id ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_stop_with_the_search_id_finds_the_search_and_drops_its_record():
    history = Recorder()
    await remember_search_call(history, uid=OWNER, tool_call_ref=CALL_REF, query="보고서", path="G:/a", mode="name")
    await attach_search_cursor(history, uid=OWNER, tool_call_ref=CALL_REF, raw=_answer())
    assert history.calls[-1] == ("attach", CALL_REF, NEXT, SEARCH)
    stop = await resolve_search_continuation(
        history, uid=OWNER, arguments={"cursor": SEARCH, "cancel": True}, tool_name="pc_search")
    assert stop["cancel"] is True and stop["query"] == "보고서" and stop["path"] == "G:/a"
    assert history.rows == {}


@pytest.mark.asyncio
async def test_a_continuation_that_also_carries_a_retry_key_keeps_it_for_the_keyed_dispatch():
    history = Recorder()
    await remember_search_call(history, uid=OWNER, tool_call_ref=KEYED_RUN, query="보고서", path=".", mode="name")
    await attach_search_cursor(history, uid=OWNER, tool_call_ref=KEYED_RUN, raw=_answer())
    page = await resolve_search_continuation(
        history, uid=OWNER, arguments={"cursor": NEXT, "retry_key": "page-2"}, tool_name="pc_search")
    assert page["retry_key"] == "page-2" and page["query"] == "보고서"
    stop = await resolve_search_continuation(
        history, uid=OWNER, arguments={"cursor": SEARCH, "cancel": True, "retry_key": "stop-1"},
        tool_name="pc_search")
    assert stop["retry_key"] == "stop-1" and stop["cancel"] is True


@pytest.mark.asyncio
async def test_another_owners_search_id_is_refused():
    history = Recorder()
    await remember_search_call(history, uid=OWNER, tool_call_ref=CALL_REF, query="보고서", path=".", mode="name")
    await attach_search_cursor(history, uid=OWNER, tool_call_ref=CALL_REF, raw=_answer())
    with pytest.raises(ValueError):
        await resolve_search_continuation(
            history, uid="owner-b", arguments={"cursor": SEARCH, "cancel": True}, tool_name="pc_search")
    with pytest.raises(ValueError):
        await resolve_search_continuation(
            history, uid=OWNER, arguments={"cursor": OTHER, "cancel": True}, tool_name="pc_search")


@pytest.mark.asyncio
async def test_the_search_id_is_sent_only_when_it_differs_from_the_next_cursor():
    history = Recorder()
    await remember_search_call(history, uid=OWNER, tool_call_ref=CALL_REF, query="x", path=".", mode="name")
    await attach_search_cursor(history, uid=OWNER, tool_call_ref=CALL_REF, raw=_answer(search_id=NEXT))
    await attach_search_cursor(history, uid=OWNER, tool_call_ref=CALL_REF, raw=json.dumps({"next_cursor": NEXT}))
    assert [call for call in history.calls if call[0] == "attach"] == [
        ("attach", CALL_REF, NEXT, None), ("attach", CALL_REF, NEXT, None)]


@pytest.mark.asyncio
async def test_a_finished_search_drops_the_record_by_its_search_id():
    history = Recorder()
    await remember_search_call(history, uid=OWNER, tool_call_ref=CALL_REF, query="x", path=".", mode="name")
    await attach_search_cursor(history, uid=OWNER, tool_call_ref=CALL_REF, raw=_answer())
    await attach_search_cursor(history, uid=OWNER, tool_call_ref=CALL_REF, raw=_answer(more=False))
    assert history.rows == {}


# ── 결과 경로 (실제 저장소) ─────────────────────────────────────────────────


class _Request:
    def __init__(self, data, state):
        self.app = SimpleNamespace(state=state)
        raw = json.dumps(data).encode("utf-8")
        self.headers = {
            "content-type": "application/json", "content-length": str(len(raw)),
            routes.ORACLE_MESH_CHANNEL_HEADER: SECRET,
        }
        self._data = raw

    async def body(self):
        return self._data


def _state(history_store):
    return SimpleNamespace(
        oracle_mesh_return_source=routes.build_oracle_mesh_return_source(
            [{"account_ref": ACCOUNT, "device_id": DEVICE, "node_ref": NODE,
              "root_ref": "meshcentral_private_trial",
              "path_relative": "meshcentral-padiem-trial.txt",
              "file_path": "C:/meshcentral-padiem-trial.txt", "command_exec": True}],
            SECRET, routes.EXECUTION_MODE_MESH,
        ),
        control_plane_identity_authority=None,
        history_store=history_store,
    )


def _post_result(store, dispatch_id, nonce, text):
    raw = text.encode("utf-8")
    payload = {
        "dispatch_id": dispatch_id, "nonce": nonce, "node_ref": NODE,
        "termination": "no_exit_code", "exit_code": None, "content_utf8": text,
        "content_sha256": hashlib.sha256(raw).hexdigest(), "content_bytes": len(raw),
    }
    response = asyncio.run(routes.oracle_mesh_read_result(_Request(payload, _state(store))))
    return response.status_code


@pytest.fixture
def route(monkeypatch):
    from app import oracle_mesh_dispatch as mesh_dispatch

    async def verified(request):
        return SimpleNamespace(session_id="session.canonical.owner.1"), None

    async def workspace(request, uid):
        return TENANT_WS

    for module in (routes, mesh_dispatch):
        monkeypatch.setattr(module, "current_user_id", lambda request: OWNER)
        monkeypatch.setattr(module, "_verified_owner_request", verified)
        monkeypatch.setattr(module, "_resolve_memory_workspace", workspace)
    connection = _database()
    try:
        store = _store(connection)
        store.recorder = Recorder()
        store.attach_search_cursor = store.recorder.attach_search_cursor
        store.forget_search = store.recorder.forget_search
        yield connection, store
    finally:
        connection.close()


def _claimed(connection, store, *, run_id, call_ref):
    """One search command of a run, handed to the executor: keyed when it has no call ref."""
    connection.execute(
        "INSERT INTO claw_run_history (id,user_id,run_id,channel,action,title,status,"
        "created_at,updated_at,conversation_id,workspace_id) "
        "VALUES (?,?,?,'web','pc_files_query','PC','running','2026-12-04','2026-12-04',?,?)",
        ("rh_" + run_id[-8:], OWNER, run_id, CONVERSATION, WORKSPACE))
    connection.commit()
    arguments = _dispatch_arguments("call_s_" + "9" * 16, suffix="s", command="Get-ChildItem -LiteralPath .")
    # The queue keeps a keyed call's key in tool_request_ref and leaves tool_call_ref empty.
    arguments.update(run_id=run_id, tool_call_ref=call_ref,
                     tool_request_ref=call_ref or run_id + ":search_files:" + "f" * 64)
    staged = asyncio.run(store.create_oracle_mesh_dispatch(**arguments, read_only=True))
    nonce = "nonce-s"
    assert asyncio.run(store.claim_oracle_mesh_dispatch(
        dispatch_id=staged["dispatch_id"],
        nonce_sha256=hashlib.sha256(nonce.encode("utf-8")).hexdigest())) is True
    return staged["dispatch_id"], nonce


def test_the_result_of_a_keyed_search_links_its_cursor_and_search_id_to_the_run_record(route):
    connection, store = route
    dispatch_id, nonce = _claimed(connection, store, run_id=KEYED_RUN, call_ref=None)
    assert _post_result(store, dispatch_id, nonce, _answer()) == 200
    assert ("attach", KEYED_RUN, NEXT, SEARCH) in store.recorder.calls


def test_the_result_of_a_plain_search_still_links_through_its_call_ref(route):
    connection, store = route
    run_id = "chat_pcq_" + "2" * 32
    dispatch_id, nonce = _claimed(connection, store, run_id=run_id, call_ref=CALL_REF)
    assert _post_result(store, dispatch_id, nonce, _answer()) == 200
    assert ("attach", CALL_REF, NEXT, SEARCH) in store.recorder.calls


# ── 호출 경로 ───────────────────────────────────────────────────────────────


def _dispatch_search(monkeypatch, recorder, payload):
    # 한도 저장소는 이 시험 동안만 새것으로 바꾼다(끝나면 원래 것이 돌아온다). 비우기만 하면 이 시험이
    # 남긴 관리자 한도가 같은 계정을 쓰는 뒤 시험으로 샌다.
    monkeypatch.setattr(grade, "_PC_TOOL_LIMITS_CACHE", {})

    async def is_admin(request, user_id):
        return True

    async def workspace(*args, **kwargs):
        return "workspace-1"

    async def dispatch(*args, **kwargs):
        return engine._response({"ok": True, "dispatch": {"dispatch_id": "dsp-1", "kind": "command"}})

    monkeypatch.setattr(grade, "is_model_admin", is_admin)
    monkeypatch.setattr(engine, "_dispatch_workspace_id", workspace)
    monkeypatch.setattr(engine, "dispatch_oracle_mesh_command_intent", dispatch)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(history_store=recorder)))
    response, _ = asyncio.run(engine._engine_pc_files_call_dispatch(
        request, payload=payload, requested_mode="dispatch", mode="dispatch",
        scope_claim={"ops": ["search_name"]}, roots=[{"label": "C:", "path": "C:/"}],
        selected="device-1", session=object(), uid=OWNER, target={}))
    assert response.status_code == 200


def test_a_keyed_search_is_recorded_under_its_run_when_it_is_sent(monkeypatch):
    recorder = Recorder()
    payload = {"run_id": KEYED_RUN, "op": "search", "path": ".", "query": "보고서", "search_mode": "name",
               "tool_call_ref": KEYED_REF, "file_retry_fingerprint": "f" * 64}
    _dispatch_search(monkeypatch, recorder, payload)
    assert recorder.calls == [("remember", KEYED_RUN)]


def test_a_search_without_a_retry_key_is_recorded_under_its_call_ref(monkeypatch):
    recorder = Recorder()
    payload = {"run_id": "chat_pcq_" + "2" * 32, "op": "search", "path": ".", "query": "보고서",
               "search_mode": "name", "tool_call_ref": CALL_REF}
    _dispatch_search(monkeypatch, recorder, payload)
    assert recorder.calls == [("remember", CALL_REF)]


def test_the_call_path_leaves_no_admin_limits_behind_for_the_next_test(monkeypatch):
    # 한도 판정은 계정마다 1분간 이 프로세스에 저장된다. 이 시험이 같은 계정의 관리자 판정을 남기면
    # 뒤에 도는 게이트웨이 시험(도구 목록 한도, 이미지 상한)이 관리자 한도를 받는다.
    monkeypatch.setattr(grade, "_PC_TOOL_LIMITS_CACHE", {})
    payload = {"run_id": KEYED_RUN, "op": "search", "path": ".", "query": "보고서", "search_mode": "name",
               "tool_call_ref": KEYED_REF, "file_retry_fingerprint": "f" * 64}
    with pytest.MonkeyPatch.context() as inner:
        _dispatch_search(inner, Recorder(), payload)
    assert grade._PC_TOOL_LIMITS_CACHE == {}

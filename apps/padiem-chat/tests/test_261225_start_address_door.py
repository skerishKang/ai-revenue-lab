"""작업 길 시작 주소의 문: 모든 질문이 채팅 길에서 답을 받고, 한 번씩만 남는다."""
from __future__ import annotations

import asyncio
import json

import pytest

from _support.byok_product_e2e import (
    CUSTOM_KEY, DEFAULT_ANSWER, MODEL_ID, OWNER as KEY_OWNER, PROVIDER_ID, ProviderRecorder, build_app,
    request as signed_request, save_key,
)
from _support.lane_screen import HANDED, open_screen
from _support.pc_tool_lanes import ASK, LISTED, PAUSE, PcLanes, RUN
from _support.turn_save import ANSWER, QUESTION, body, chat_app, last_sse, post, saved_turns
from app import orchestration_routes, work_lane_handover

START, STREAM = "/api/orchestration", "/api/chat/stream"
APPROVE = {"continuationRef": PAUSE["continuation_ref"], "pauseId": "pause_1", "outcome": "approved",
           "requiresTrustedDecision": True}


def install(app, bridge=None):
    orchestration_routes.install_orchestration_routes(app, bridge, stream_enabled=True, model_first_enabled=True)
    return app


@pytest.fixture
def signed_in(monkeypatch):
    """로그인한 회원으로 만든다. 다른 모듈의 로그인은 시험 도구가 맡는다."""
    monkeypatch.setattr(work_lane_handover, "auth_ready", lambda _request: True)
    monkeypatch.setattr(work_lane_handover, "current_user_id", lambda _request: "member")


async def screen_sends(app, payload):
    """화면이 하는 그대로: 시작 주소에 묻고, 넘기라는 답이면 같은 요청을 채팅 길에 보낸다."""
    status, text = await post(app, START, {**payload, "stream": True})
    assert (status, json.loads(text)["error"]["code"]) == (409, HANDED)
    return await post(app, STREAM, payload)


def everything(db):
    return list(db.iterdump())


def call_without_a_body(app):
    """본문을 달라고 하면 바로 실패하는 요청."""
    sent = []

    async def receive():
        raise AssertionError("the body was read")

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "http_version": "1.1", "method": "POST", "path": START, "raw_path": START.encode(),
             "scheme": "http", "server": ("testserver", 80), "client": ("127.0.0.1", 1), "root_path": "",
             "query_string": b"", "headers": [(b"host", b"testserver"), (b"content-length", b"999999999"),
                                              (b"origin", b"http://testserver")]}
    route = next(row for row in app.router.routes if getattr(row, "path", None) == START)
    asyncio.run(route.handle({**scope, "app": app}, receive, send))
    return sent[0]["status"], json.loads(sent[1]["body"])["error"]["code"]


@pytest.mark.parametrize("bridge", [None, object()], ids=["no-engine", "engine"])
def test_a_member_is_handed_over_before_the_body_is_read(monkeypatch, signed_in, bridge):
    screen = open_screen(monkeypatch)
    before = everything(screen.db)
    app = install(chat_app(screen.store, screen.model), bridge)
    app.state.usage_gate_enforced, app.state.usage_gate = True, screen.gate
    assert call_without_a_body(app) == (409, HANDED)
    assert everything(screen.db) == before
    assert (screen.gate.calls, screen.model.calls, screen.bridge.calls) == (0, 0, 0)


@pytest.mark.parametrize(("ready", "uid"), [(False, "member"), (True, None)], ids=["no-login", "signed-out"])
def test_a_guest_still_gets_401(monkeypatch, ready, uid):
    screen = open_screen(monkeypatch)
    monkeypatch.setattr(work_lane_handover, "auth_ready", lambda _request: ready)
    monkeypatch.setattr(work_lane_handover, "current_user_id", lambda _request: uid)
    assert call_without_a_body(install(chat_app(screen.store, screen.model))) == (401, "unauthorized")


def test_only_the_start_address_got_a_door():
    app = install(chat_app(None, None))
    routes = {row.path: row.endpoint for row in app.router.routes if getattr(row, "path", "").startswith(START)}
    assert routes == {
        START: work_lane_handover.hand_over_every_start,
        START + "/status": orchestration_routes.orchestration_status,
        START + "/resume": orchestration_routes.api_orchestration_resume,
        START + "/cancel": orchestration_routes.api_orchestration_cancel,
    }


def screen_app(screen):
    app = install(chat_app(screen.store, screen.model), screen.bridge)
    app.state.calendar_store = screen.calendar
    app.state.usage_gate_enforced, app.state.usage_gate = True, screen.gate
    return app


def test_an_ordinary_question_is_answered_and_kept_once(monkeypatch, signed_in):
    screen = open_screen(monkeypatch)
    status, text = asyncio.run(screen_sends(screen_app(screen), body()))
    assert (status, last_sse(text)[0]) == (200, "done")
    assert saved_turns(screen.db) == [[("user", QUESTION, "complete"), ("assistant", ANSWER, "complete")]]
    assert (screen.gate.calls, screen.model.calls, screen.bridge.calls) == (1, 1, 0)


def test_a_follow_up_stays_in_the_same_conversation(monkeypatch, signed_in):
    screen = open_screen(monkeypatch)

    async def twice():
        _status, first = await screen_sends(screen_app(screen), body())
        known = last_sse(first)[1]["conversation_id"]
        return known, await screen_sends(screen_app(screen), body(known, "이어서 묻습니다"))

    known, (_status, second) = asyncio.run(twice())
    assert last_sse(second)[1]["conversation_id"] == known
    assert [[role for role, *_rest in turn] for turn in saved_turns(screen.db)] == [["user", "assistant"] * 2]
    assert screen.gate.calls == 2


def test_a_calendar_request_is_written_once(monkeypatch, signed_in):
    screen = open_screen(monkeypatch)
    asked = body(text="내일 오전 9시 치과 일정 등록해줘", timezone="Asia/Seoul", calendar_turn_id="turn-261225")
    status, text = asyncio.run(screen_sends(screen_app(screen), asked))
    assert (status, last_sse(text)[0]) == (200, "done")
    assert len(screen.appointments()) == 1
    assert [role for role, *_rest in saved_turns(screen.db)[0]] == ["user", "assistant"]
    assert screen.bridge.calls == 0


def test_a_pc_request_runs_once_and_is_counted_once(monkeypatch, signed_in):
    lanes = PcLanes(monkeypatch)
    app = install(lanes.chat_state(), lanes.bridge)
    status, text = asyncio.run(screen_sends(app, body(text=ASK, pc_run_id=RUN)))
    assert (status, last_sse(text)[0]) == (200, "done")
    assert lanes.saved() == [[("user", ASK, "complete"), ("assistant", LISTED, "complete")]]
    assert (lanes.sent_commands(), lanes.gate.calls) == (1, 1)
    assert lanes.runs() == [("pc_files_query", "completed")]


def test_an_own_key_question_from_a_screen_that_was_not_refreshed_is_answered():
    """새로 고치지 않은 화면은 내 키 요청도 시작 주소에 먼저 묻는다."""
    async def scenario():
        recorder = ProviderRecorder()
        app, d1, *_rest = build_app(recorder)
        install(app)
        await save_key(app, KEY_OWNER, CUSTOM_KEY)
        payload = {"messages": [{"role": "user", "content": QUESTION}],
                   "custom": {"provider": PROVIDER_ID, "model": MODEL_ID}}
        replies = [await signed_request(app, "POST", path, uid=KEY_OWNER, json_body=payload)
                   for path in (START, STREAM)]
        guest = await signed_request(app, "POST", START, uid=None, json_body=payload)
        return recorder, d1, replies, guest

    recorder, d1, (first, second), guest = asyncio.run(scenario())
    assert (first.status_code, first.json()["error"]["code"], guest.status_code) == (409, HANDED, 401)
    assert second.status_code == 200 and DEFAULT_ANSWER in second.text
    assert recorder.authorization(len(recorder.requests) - 1) == "Bearer " + CUSTOM_KEY
    kept = [(row["role"], row["content"]) for talk in d1.conversations() for row in d1.messages(talk["id"])]
    assert kept == [("user", QUESTION), ("assistant", DEFAULT_ANSWER)]


@pytest.mark.parametrize("lane", ["work", "chat"])
def test_an_approval_paused_before_the_door_is_still_carried_on(monkeypatch, signed_in, lane):
    lanes = PcLanes(monkeypatch, script=(None, PAUSE))

    async def scenario():
        _status, frames = await lanes.frames(lane, pc_run_id=RUN)  # 문이 서기 전의 화면이 멈춘 일
        assert frames[-1][0] == "orchestration_pause"
        app = install(lanes.chat_state(), lanes.bridge)
        return [await post(app, START + "/resume", APPROVE) for _again in range(2)]

    (status, text), (again, _refused) = asyncio.run(scenario())
    assert (status, json.loads(text)["answer"], again) == (200, LISTED, 409)
    assert lanes.saved() == [[("user", ASK, "complete"), ("assistant", LISTED, "complete")]]
    assert (lanes.sent_commands(), lanes.runs()) == (1, [("pc_files_query", "completed")])


def test_a_paused_approval_can_still_be_cancelled(monkeypatch, signed_in):
    lanes = PcLanes(monkeypatch, script=(None, PAUSE))

    async def scenario():
        await lanes.frames("work", pc_run_id=RUN)
        app = install(lanes.chat_state(), lanes.bridge)
        return await post(app, START + "/cancel", {"continuationRef": PAUSE["continuation_ref"]})

    status, _text = asyncio.run(scenario())
    assert (status, lanes.sent_commands(), lanes.runs()) == (200, 0, [("pc_files_query", "cancelled")])

"""채팅 길의 PC 앞문. 어느 길로 몇 번을 보내도 PC 일은 한 번만 실행된다.

실제 저장소와 두 길의 실제 처리 순서를 쓰고, PC로 나가는 마지막 한 걸음만 세는 대역이다.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from _support.lane_screen import CountingGate, talk
from _support.mcp_pc_session_rig import DEVICE, rig  # noqa: F401
from _support.turn_save import (
    ANSWER, OWNER, ScriptedBridge, ScriptedModel, body, chat_app, last_sse, open_store,
    orchestration_request, post, sign_in,
)
from app import auth_routes, chat_attachment_pc_confirm, chat_pc_drive, chat_routes, orchestration_routes
from app import claw_connector_enrollment_routes, oracle_mesh_dispatch
from app import oracle_mesh_read_return_routes as mesh_routes
from app.chat_pc_command import CONFIRM_DECISION, PENDING_DECISION

DIRECT = "내 PC에서 `whoami` 실행해"
CARD = "문서 초안입니다.\n내 PC에서 `Remove-Item C:/tmp/a.txt` 실행해"
CARD_COMMAND = "Remove-Item C:/tmp/a.txt"
RUN = "chat_pcq_" + "a" * 32
OTHER = "usr_" + "9" * 32
LANES = ["work", "chat"]
CONTEXT = {"workspace_id": "ws-front", "subject_id": "sub", "pc_tools": {
    "device_id": "device-1", "allowed_scopes": ["query_drives", "files", "files_list"]}}


class Front:
    def __init__(self, monkeypatch):
        self.monkeypatch = monkeypatch
        self.store, self.db = open_store()
        self.gate = CountingGate()
        self.model = ScriptedModel(*[(ANSWER, "done")] * 9)
        self.sent: list[tuple[str, int]] = []
        self.contexts: list[dict] = []
        self.online = True
        sign_in(monkeypatch)

        async def context(_request, **asked):
            self.contexts.append(asked)
            return dict(CONTEXT) if self.online else None

        async def dispatch(_request, *, command, **_rest):
            self.sent.append((command, self.gate.calls))
            return SimpleNamespace(status_code=200, body=b"{}")

        monkeypatch.setattr(chat_pc_drive, "resolve_chat_pc_stream_context", context)
        monkeypatch.setattr(mesh_routes, "dispatch_oracle_mesh_command_intent", dispatch)

    def sign_in(self, user):
        for module in (chat_routes, orchestration_routes, chat_pc_drive):
            self.monkeypatch.setattr(module, "current_user_id", lambda request: user)

    async def say(self, lane, text, *, conversation_id=None, messages=None, **extra):
        payload = body(conversation_id, text=text, **extra)
        if messages is not None:
            payload["messages"] = messages
        if lane == "chat":
            app = chat_app(self.store, self.model)
            app.state.usage_gate_enforced, app.state.usage_gate = True, self.gate
            status, answer = await post(app, "/api/chat/stream", payload)
            return status, last_sse(answer)[1] if answer.startswith("event:") else json.loads(answer)
        request = orchestration_request(self.store, ScriptedBridge(), payload, model=self.model)
        request.app.state.usage_gate_enforced, request.app.state.usage_gate = True, self.gate
        response = await orchestration_routes.api_orchestration(request)
        if hasattr(response, "body_iterator"):
            chunks = [chunk if isinstance(chunk, str) else chunk.decode() async for chunk in response.body_iterator]
            text = "".join(chunks)
            return 200, last_sse(text)[1] if text.startswith("event:") else json.loads(chunks[-1])
        return response.status_code, json.loads(response.body)

    def commands(self):
        return [command for command, _counted in self.sent]


@pytest.fixture
def front(monkeypatch):
    return Front(monkeypatch)


# ── 한 번만 실행 ──────────────────────────────────────────────────────────


@pytest.mark.parametrize("lane", LANES)
def test_a_typed_command_runs_after_counting_and_a_resend_runs_nothing(front, lane):
    async def scenario():
        first = await front.say(lane, DIRECT, pc_run_id=RUN)
        again = await front.say(lane, DIRECT, pc_run_id=RUN)
        return first, again

    (status, reply), (again, refused) = asyncio.run(scenario())
    assert front.sent == [("whoami", 1)]
    assert (status, reply["decision_status"], reply["pc_pending"], reply["run_id"]) == (
        200, PENDING_DECISION, True, RUN)
    assert reply["conversation_id"]
    assert (again, refused["error"]["code"]) == (409, "chat_pc_run_id_conflict")
    assert front.model.calls == 0


@pytest.mark.parametrize("first", LANES)
@pytest.mark.parametrize("second", LANES)
def test_the_same_request_sent_to_either_lane_runs_once(front, first, second):
    async def scenario():
        await front.say(first, DIRECT, pc_run_id=RUN)
        await front.say(second, DIRECT, pc_run_id=RUN)

    asyncio.run(scenario())
    assert front.commands() == ["whoami"]


@pytest.mark.parametrize("asked", LANES)
@pytest.mark.parametrize("answered", LANES)
@pytest.mark.parametrize("again", LANES)
def test_a_card_from_one_lane_is_answered_once_in_any_lane(front, asked, answered, again):
    async def scenario():
        _status, card = await front.say(asked, CARD)
        assert (card["decision_status"], front.sent) == (CONFIRM_DECISION, [])
        history = talk(CARD, card.get("answer") or "PC 명령 확인: 다음 명령을 실행할까요?", "네")
        for lane in (answered, again):
            await front.say(lane, "네", conversation_id=card["conversation_id"], messages=history)

    asyncio.run(scenario())
    assert front.commands() == [CARD_COMMAND]


def test_two_answers_at_the_same_moment_run_once(front):
    async def scenario():
        _status, card = await front.say("chat", CARD)
        cid, both, read = card["conversation_id"], asyncio.Event(), front.store.list_recent_claw_runs
        readers = []

        async def together(*args, **kwargs):
            rows = await read(*args, **kwargs)
            readers.append(1)
            if len(readers) >= 2:
                both.set()
            await asyncio.wait_for(both.wait(), timeout=5)
            return rows

        front.store.list_recent_claw_runs = together
        await asyncio.gather(*(front.say(lane, "네", conversation_id=cid) for lane in LANES))

    asyncio.run(scenario())
    assert front.commands() == [CARD_COMMAND]


# ── 실행하지 않는 때 ──────────────────────────────────────────────────────


@pytest.mark.parametrize("lane", LANES)
def test_another_member_cannot_answer_the_card(front, lane):
    async def scenario():
        _status, card = await front.say("chat", CARD)
        front.sign_in(OTHER)
        refused = await front.say(lane, "네", conversation_id=card["conversation_id"])
        front.sign_in(OWNER)
        await front.say(lane, "네", conversation_id=card["conversation_id"])
        return refused

    status, _reply = asyncio.run(scenario())
    assert status == 404
    # 남의 답은 카드를 쓰지도 않는다. 주인은 그 뒤에도 답할 수 있다.
    assert front.commands() == [CARD_COMMAND]


@pytest.mark.parametrize("text", [DIRECT, CARD])
def test_nothing_runs_while_the_pc_is_off(front, text):
    front.online = False
    status, reply = asyncio.run(front.say("chat", text))
    assert (status, front.sent) == (200, [])
    assert reply.get("decision_status") not in {CONFIRM_DECISION, PENDING_DECISION}


def test_a_card_stays_unused_while_the_pc_is_off(front):
    async def scenario():
        _status, card = await front.say("chat", CARD)
        front.online = False
        await front.say("chat", "네", conversation_id=card["conversation_id"])
        assert front.sent == []
        return [row["status"] for row in await front.store.list_recent_claw_runs(OWNER, limit=9)
                if row["action"] == "pc_command"]

    assert asyncio.run(scenario()) == ["waiting_approval"]


@pytest.mark.parametrize("known", [False, True], ids=["command", "card"])
def test_nothing_runs_over_the_usage_limit(front, known):
    async def scenario():
        cid = (await front.say("chat", CARD))[1]["conversation_id"] if known else None

        async def full(**_who):
            return SimpleNamespace(
                allowed=False, code="limit", user_message="한도", status_code=429, retry_after_seconds=7)

        front.gate.authorize = full
        return await front.say("chat", "네" if known else DIRECT, conversation_id=cid)

    status, _reply = asyncio.run(scenario())
    assert (status, front.sent) == (429, [])


@pytest.mark.parametrize("extra", [{"util": "meeting"}, {"util": "sns"}], ids=str)
def test_pasted_text_in_a_util_request_never_runs(front, extra):
    status, _reply = asyncio.run(front.say("chat", DIRECT, **extra))
    assert (status, front.sent, front.contexts) == (200, [], [])


def test_a_failed_send_is_told_as_a_refusal(front, monkeypatch):
    async def refused(_request, **_rest):
        return SimpleNamespace(status_code=503, body=b"{}")

    monkeypatch.setattr(mesh_routes, "dispatch_oracle_mesh_command_intent", refused)
    status, reply = asyncio.run(front.say("chat", DIRECT))
    assert (status, reply["error"]["code"]) == (502, "chat_pc_command_dispatch_failed")


# ── 채팅 길에만 있는 조건 ─────────────────────────────────────────────────


@pytest.mark.parametrize("text", ["안녕하세요", "내일 서울 날씨 알려줘"])
def test_the_device_id_the_screen_always_sends_is_not_a_pc_request(front, text):
    status, reply = asyncio.run(front.say("chat", text, device_id=DEVICE))
    assert (status, reply["done"], front.contexts, front.model.calls) == (200, True, [], 1)


@pytest.mark.parametrize(("lines", "choice", "writes"), [
    (("안녕하세요",), "auto", False),
    (("내 PC 바탕화면 파일 목록 보여줘",), "required", False),
    (("PC에 저장해줘", "PC 바탕화면에 notes.txt 파일을 저장할까요?", "네"), "required", True),
    # 이미 답한 카드의 "네"에는 PC 도구를 건네지 않는다. 다른 PC 일을 시키지 않는다.
    ((CARD, "PC 명령 확인: 다음 명령을 실행할까요? 실행하려면 '네'라고 답해 주세요. `Remove-Item a`", "네"), None, False),
    (("PC 세션 시작", "PC 세션 확인: `python`을 전달하려면 '네'라고 답해 주세요.", "네"), None, False),
    (("PC에 저장해줘", "`D:/a.txt`에 첨부를 저장할까요? 저장하려면 '네'라고 답해 주세요.", "네"), None, False),
    (("커피 마실래?", "좋아요, 더 이야기할까요?", "네"), "auto", False),
])
def test_clear_pc_work_presses_for_a_tool(front, monkeypatch, lines, choice, writes):
    seen = []

    async def offered(_request, *, user_text=None, **_who):
        return chat_pc_drive.pc_tools_for_turn(user_text)

    original = front.model.stream_text_auto

    def record(messages, **options):
        seen.append(options)
        return original(messages, **options)

    monkeypatch.setattr(chat_routes, "_chat_pc_tools_for_turn", offered)
    front.model.stream_text_auto = record
    asyncio.run(front.say("chat", lines[-1], messages=talk(*lines)))
    if choice is None:
        assert "tools" not in seen[0]
        return
    assert seen[0]["tool_choice"] == choice
    assert ("files_write" in [tool.name for tool in seen[0]["tools"]]) is writes


@pytest.mark.parametrize("lane", LANES)
def test_the_answer_to_an_attachment_question_is_saved_once_by_its_own_rule(front, monkeypatch, lane):
    asked = []

    async def resolve(_request, *, uid, user_text, conversation_id):
        asked.append((uid, user_text, conversation_id))
        return {"answer": "저장했어요.", "conversation_id": conversation_id, "turn_status": "complete"}

    monkeypatch.setattr(chat_attachment_pc_confirm, "resolve_pending_attachment_save", resolve)

    async def scenario():
        cid = await front.store.append_exchange(OWNER, None, "질문", "답", product_scope="b62-chat")
        return cid, await front.say(lane, "네", conversation_id=cid)

    cid, (status, reply) = asyncio.run(scenario())
    assert (status, reply["conversation_id"], reply["turn_status"]) == (200, cid, "complete")
    assert (asked, front.model.calls, front.sent) == ([(OWNER, "네", cid)], 0, [])


# ── PC 세션 ───────────────────────────────────────────────────────────────


@pytest.fixture
def sessions(front, rig, monkeypatch):  # noqa: F811
    """실제 저장소와 두 길에 PC 세션 도우미 대역을 잇는다."""
    request, history, helper, queue = rig
    settings = request.app.state.settings
    settings.chat_pc_session_enabled = True

    async def owner(_request):
        return SimpleNamespace(session_id="session_fixture", tenant_id="ws-front"), None

    async def workspace(*_args):
        return "ws-front"

    monkeypatch.setattr(claw_connector_enrollment_routes, "_verified_owner_request", owner)
    monkeypatch.setattr(auth_routes, "current_user_id", lambda _request: OWNER)
    monkeypatch.setattr(mesh_routes, "_dispatch_workspace_id", workspace)
    monkeypatch.setattr(oracle_mesh_dispatch, "_dispatch_workspace_id", workspace)
    from app import chat_pc_session

    async def target(_request, **_asked):
        return DEVICE if front.online else None

    starts = []

    async def execute(_request, *, tool_name, arguments, conversation_id, history_text, run_id=None, **_rest):
        run = run_id or "chat_pcq_" + format(len(starts) + 1, "032x")
        cid = await front.store.record_chat_pc_drive_run(
            user_id=OWNER, run_id=run, workspace_id="ws-front", user_text=history_text,
            conversation_id=conversation_id, action="pc_session", title_prefix="PC 세션: ")
        starts.append((tool_name, arguments.get("command"), front.gate.calls))
        return {"ok": True, "status": "completed", "job_id": "dsp_" + "c" * 32, "alive": True,
                "conversation_id": cid, "run_id": run}

    monkeypatch.setattr(chat_pc_session, "enabled", lambda _request: True)
    monkeypatch.setattr(chat_pc_session, "_transport_enabled", lambda _request: True)
    monkeypatch.setattr(chat_pc_session, "_target", target)
    monkeypatch.setattr(chat_pc_session.transport, "execute_authorized_session", execute)
    return starts


START = "PC 세션 시작 `python`"
LONG_START = "PC 세션 시작 `" + "x" * 201 + "`"


@pytest.mark.parametrize("first", LANES)
@pytest.mark.parametrize("second", LANES)
def test_a_session_start_sent_twice_starts_once(front, sessions, first, second):
    async def scenario():
        started = await front.say(first, START, pc_run_id=RUN)
        return started, await front.say(second, START, pc_run_id=RUN)

    (status, reply), (again, refused) = asyncio.run(scenario())
    assert sessions == [("pc_shell_start", "python", 1)]
    assert (status, reply["decision_status"], reply["pc_session"]["alive"]) == (200, "pc_session", True)
    assert (again, refused["error"]["code"]) == (409, "chat_pc_run_id_conflict")


@pytest.mark.parametrize("asked", LANES)
@pytest.mark.parametrize("answered", LANES)
def test_a_session_card_is_answered_once_across_lanes(front, sessions, asked, answered):
    async def scenario():
        _status, card = await front.say(asked, LONG_START)
        assert (card["decision_status"], sessions) == ("pc_session_confirm", [])
        for lane in (answered, asked, answered):
            await front.say(lane, "네", conversation_id=card["conversation_id"])

    asyncio.run(scenario())
    assert [name for name, _command, _counted in sessions] == ["pc_shell_start"]


def test_the_chat_lane_reads_and_stops_a_session_without_the_model(front, sessions):
    job = "dsp_" + "c" * 32

    async def scenario():
        cid = (await front.say("chat", START))[1]["conversation_id"]
        for text in (f"PC 세션 {job} 상태", f"PC 세션 {job} 입력 `print(1)`", f"PC 세션 {job} 중지"):
            status, reply = await front.say("chat", text, conversation_id=cid)
            assert (status, reply["done"], reply["conversation_id"]) == (200, True, cid)

    asyncio.run(scenario())
    assert [name for name, *_rest in sessions] == [
        "pc_shell_start", "pc_shell_read", "pc_shell_input", "pc_shell_stop"]
    assert front.model.calls == 0


@pytest.mark.parametrize("extra", [{"util": "meeting"}], ids=str)
def test_session_text_the_front_cannot_take_never_reaches_the_model(front, sessions, extra):
    status, reply = asyncio.run(front.say("chat", START, **extra))
    assert (status, sessions, front.model.calls) == (422, [], 0)
    assert reply["error"]["code"].startswith("pc_session_")


def test_a_session_does_not_start_when_the_pc_is_off_or_over_the_limit(front, sessions):
    front.online = False
    status, _reply = asyncio.run(front.say("chat", START))
    assert (status, sessions) == (404, [])
    front.online = True

    async def full(**_who):
        return SimpleNamespace(
            allowed=False, code="limit", user_message="한도", status_code=429, retry_after_seconds=7)

    front.gate.authorize = full
    status, _reply = asyncio.run(front.say("chat", START))
    assert (status, sessions) == (429, [])


def test_the_completed_lane_still_refuses_a_session(front, sessions):
    async def scenario():
        app = chat_app(front.store, front.model)
        return await post(app, "/api/chat", body(text=START))

    status, text = asyncio.run(scenario())
    assert (status, json.loads(text)["error"]["code"]) == (422, "pc_session_chat_route_required")
    assert sessions == []

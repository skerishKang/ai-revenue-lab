"""채팅 길이 모델에 무엇을 보내고, 화면에 어떤 칸을 돌려주는지에 대한 약속.

등급 확인과 이름표는 실제 모델 연결 코드가 내보낸 요청으로 본다. 화면이 전에 JSON 답을 신호로
바꿀 때 옮기던 칸은 채팅 길이 스스로 보내야 한다.
"""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from starlette.responses import JSONResponse

from _support.lane_screen import CountingGate, talk
from _support.pc_attachment_save import PcSave, attached
from _support.pc_tool_lanes import PcLanes, RUN
from _support.turn_save import OWNER, body, chat_app, last_sse, open_store, post, saved_turns, sign_in
from app import chat_pc_drive, chat_pc_front, pc_work_context
from app.app_factory import create_app
from app.b14_client import render_product_identity_instruction
from app.config import Settings

SLASHED = "/plus 오늘 기분이 어때?"
DONE = b"data: " + json.dumps({
    "id": "s", "object": "chat.completion.chunk", "model": "test/model",
    "choices": [{"index": 0, "delta": {"content": "좋아요"}, "finish_reason": "stop"}],
    "business14": {"request_id": "b14_1", "route_mode": "manual", "selected_provider": "p",
                   "selected_model": "test/model", "fallback_used": False},
}).encode() + b"\n\ndata: [DONE]\n\n"


class Member:
    """등급이 정해진 회원 한 명의 채팅 길. ``sent``는 모델에 실제로 나간 요청이다."""

    def __init__(self, monkeypatch, *, grade="free", admin=False):
        sign_in(monkeypatch)
        self.store, self.db = open_store()
        self.gate, self.sent = CountingGate(), []

        def model(request):
            self.sent.append(json.loads(request.content))
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=DONE)

        async def is_admin(_uid):
            return admin

        async def access(_uid):
            return {"status": "approved", "tier": grade}

        self.app = create_app(
            Settings(runtime_mode="b14", b14_base_url="https://b14.example"), transport=httpx.MockTransport(model))
        state = self.app.state
        state.history_store, state.usage_gate_enforced, state.usage_gate = self.store, True, self.gate
        state.b66_member_admin_store = SimpleNamespace(is_google_admin=is_admin, runtime_access=access)

    def ask(self, text=SLASHED, **extra):
        status, answer = asyncio.run(post(self.app, "/api/chat/stream", body(text=text, **extra)))
        return status, last_sse(answer)[1] if answer.startswith("event:") else json.loads(answer)

    def instructions(self):
        return "\n".join(item["content"] for item in self.sent[0]["messages"] if item["role"] == "system")


# ── 등급과 이름표 ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(("grade", "asked", "code"), [
    ("free", "plus", "tier_not_available"), ("plus", "max", "tier_not_available"), ("max", "admin", "admin_forbidden"),
])
def test_a_grade_the_member_does_not_have_is_refused_before_anything(monkeypatch, grade, asked, code):
    member = Member(monkeypatch, grade=grade)
    status, reply = member.ask(tier=asked)
    assert (status, reply["error"]["code"]) == (403, code)
    assert (member.sent, member.gate.calls, saved_turns(member.db)) == ([], 0, [])


@pytest.mark.parametrize(("member", "tier"), [
    ({"grade": "free"}, "free"), ({"grade": "max"}, "plus"), ({"grade": "max"}, "max"),
    ({"grade": "free", "admin": True}, "admin"),
], ids=["free", "lower", "own", "administrator"])
def test_the_checked_grade_is_the_one_the_model_gets(monkeypatch, member, tier):
    member = Member(monkeypatch, **member)
    status, reply = member.ask(tier=tier)
    assert (status, reply["done"], len(member.sent), member.gate.calls) == (200, True, 1, 1)
    assert member.sent[0]["business14"]["product_tier"] == tier


@pytest.mark.parametrize("tier", ["free", "max"])
def test_the_model_is_told_which_product_and_grade_it_is(monkeypatch, tier):
    member = Member(monkeypatch, grade="max")
    member.ask(tier=tier)
    assert render_product_identity_instruction("chat", tier) in member.instructions()


def test_words_that_look_like_a_grade_stay_words(monkeypatch):
    member = Member(monkeypatch, grade="max")
    member.ask()
    assert member.sent[0]["business14"]["product_tier"] == "free"
    assert member.sent[0]["messages"][-1]["content"].endswith(SLASHED)
    assert saved_turns(member.db)[0][0][1] == SLASHED


# ── 꺼진 PC ───────────────────────────────────────────────────────────────


def test_the_model_is_told_the_chosen_pc_is_off_and_gets_no_tool(monkeypatch):
    off = "선택한 PC가 꺼져 있거나 연결이 끊겨 있습니다. PC 작업을 실행하지 마세요."

    async def state(_request, *, owner_id):
        assert owner_id == OWNER
        return off

    async def linked(_request, **_asked):
        return chat_pc_drive.PC_CONNECTION_UNKNOWN

    monkeypatch.setattr(pc_work_context, "build_pc_work_context_text", state)
    monkeypatch.setattr(chat_pc_drive, "chat_pc_connection_state", linked)
    member = Member(monkeypatch)
    status, _reply = member.ask("내 PC의 바탕화면 파일 목록을 봐줘")
    assert (status, off in member.instructions(), "tools" in member.sent[0]) == (200, True, False)


# ── 화면이 옮기던 칸 ──────────────────────────────────────────────────────


COMMAND = "내 PC에서 `whoami` 실행해"
CARD = "문서 초안입니다.\n내 PC에서 `Remove-Item C:/tmp/a.txt` 실행해"
#: 화면이 JSON 답을 신호로 바꿀 때 옮기던 칸 가운데, 채팅 길의 답에는 쓰이지 않는 것과 까닭.
NOT_SENT_BY_CHAT = {
    "memory_proposals": "사용자가 폼으로 맡긴 일의 답에만 있고 대화의 답에는 없다",
    "pc_run_id": "화면은 run_id가 없을 때만 대신 읽었다. 채팅 길은 run_id를 늘 보낸다",
}


def test_a_running_pc_command_tells_the_screen_what_to_wait_for(monkeypatch):
    lanes = PcLanes(monkeypatch)
    _status, frames = asyncio.run(lanes.frames("chat", COMMAND, pc_run_id=RUN))
    name, done = frames[-1]
    known = lanes.db.execute("SELECT id FROM conversations").fetchone()["id"]
    assert (name, done["done"], done["decision_status"], done["turn_status"]) == (
        "done", True, "pc_command_pending", "in_progress")
    assert (done["pc_pending"], done["run_id"], done["conversation_id"]) == (True, RUN, known)


def test_the_yes_to_a_command_card_tells_the_same(monkeypatch):
    lanes = PcLanes(monkeypatch)

    async def scenario():
        _status, frames = await lanes.frames("chat", CARD)
        card = frames[-1][1]
        _status, frames = await lanes.frames(
            "chat", conversation_id=card["conversation_id"], pc_run_id=RUN,
            messages=talk(CARD, "PC 명령 확인: 실행할까요?", "네"))
        return card, frames[-1][1]

    card, done = asyncio.run(scenario())
    assert (card["decision_status"], card.get("pc_pending")) == ("pc_command_confirm", None)
    assert (done["decision_status"], done["pc_pending"], done["run_id"]) == ("pc_command_pending", True, RUN)


def _saving(monkeypatch):
    """첨부 셋 가운데 둘은 끝나고 하나는 아직 가는 중인, 실제 저장 코드의 답."""
    pc = PcSave(monkeypatch, confirm_writes=True, answers=lambda name: "b.txt" not in name)

    async def turn():
        await pc.ask("첨부를 바탕화면에 저장해줘", attached("a.txt"), attached("b.txt"), attached("c.txt"))
        return await pc.reply()

    return asyncio.run(turn())


def test_files_still_on_their_way_reach_the_screen_one_by_one(monkeypatch):
    waiting = _saving(monkeypatch)
    assert len(waiting["pc_pending_runs"]) == 1 and "a.txt" in waiting["pc_settled_answer"]
    store, _db = open_store()
    sign_in(monkeypatch)

    async def front(*_args, **_options):
        return JSONResponse(waiting)

    monkeypatch.setattr(chat_pc_front, "answer_pc_session_or_attachment", front)
    _status, text = asyncio.run(post(chat_app(store, None), "/api/chat/stream", body(text="네")))
    _name, done = last_sse(text)
    for key in ("pc_pending", "run_id", "pc_pending_runs", "pc_settled_answer", "pc_settled_failed",
                "conversation_id", "turn_status"):
        assert done[key] == waiting[key], key


def test_every_field_the_screen_carried_over_is_known_here():
    """화면이 옮기던 칸이 늘면 채팅 길이 스스로 보내는지 여기에서 다시 확인한다."""
    source = (Path(__file__).resolve().parents[1] / "static" / "chat-transport.js").read_text(encoding="utf-8")
    if "function syntheticSseResponse(" not in source:
        pytest.skip("화면의 옮기는 함수가 이미 없어졌다")
    moved = source.split("function syntheticSseResponse(", 1)[1].split("\n  }\n", 1)[0]
    carried = set(re.findall(r"\bdata\.([a-z_]+)", moved)) | set(re.findall(r'"(pc_[a-z_]+)"', moved))
    carried -= {"answer", "pc_command_pending", "pc_session_confirm"}
    assert carried - set(NOT_SENT_BY_CHAT) == {
        "conversation_id", "decision_status", "pc_session",              # PC 세션 시험
        "answer_status", "evidence", "tool", "notice", "metadata",      # 출처와 검색 실패 시험
        "scope_notice", "save_notice", "answer_incomplete", "continuable",
        "pc_pending", "run_id", "pc_pending_runs", "pc_settled_answer", "pc_settled_failed",
    }

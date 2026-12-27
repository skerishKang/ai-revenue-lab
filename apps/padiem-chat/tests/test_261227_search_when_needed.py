"""파일이 없어도 모델이 검색을 고르고, 검색했다는 사실은 다음 차례에도 남는다."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from _support.attachment_followup import ask
from _support.turn_save import (
    ANSWER, OWNER, QUESTION, chat_app, event, open_store, sign_in,
)
from app import chat_pc_drive, chat_routes, file_lane
from app.auto_grounding import AutoGroundingService
from app.chat_connector_tools import CONNECTOR_TOOL_DECLARATIONS
from app.chat_file_first import NOT_SEARCHED_NOTE, WEB_SEARCH_TOOL
from app.chat_pc_drive import pc_tools_for_turn
from app.evidence import Evidence
from app.history_constants import PRODUCT_SCOPE_CHAT

STREAM = "/api/chat/stream"
CHAT = "/api/chat"
PLACES_NO_RULE = "광주 상무지구 점심 맛집 알려 줘"
WEATHER = "광주 내일 날씨 알려 줘"
FOLLOWUP = "아까 추천한 곳 다시 정리해 줘"


class ChoiceModel:
    def __init__(self, seen):
        self.seen = seen
        self.calls = 0
        self.messages = []
        self.contexts = []
        self.images = []

    def _record(self, messages, kwargs):
        self.calls += 1
        self.messages.append(messages)
        self.contexts.append(kwargs.get("additional_system_context") or "")
        self.images.append(kwargs.get("attachments") or ())
        self.seen.tools.append([tool.name for tool in kwargs.get("tools") or ()])
        self.seen.choices.append(kwargs.get("tool_choice"))

    async def complete(self, messages, **kwargs):
        self._record(messages, kwargs)
        return {"answer": self.seen.answer}

    async def stream_text_auto(self, messages, **kwargs):
        self._record(messages, kwargs)
        if self.seen.picks_web and WEB_SEARCH_TOOL in (kwargs.get("tools") or ()):
            if self.seen.before:
                yield SimpleNamespace(delta_content=self.seen.before, delta_thought=None, tool_call=None, done=False)
            yield SimpleNamespace(
                delta_content=None, delta_thought=None, done=False,
                tool_call=SimpleNamespace(id="call_1", name="web_search", arguments={"query": "지어낸 말"}),
            )
            return
        yield event(self.seen.answer)
        yield event(done=True)


@pytest.fixture(params=[False, True], ids=["d1", "queue-forwarding"])
def world(request, monkeypatch, tmp_path):
    sign_in(monkeypatch)
    monkeypatch.setattr(file_lane, "auth_ready", lambda request: True)
    monkeypatch.setattr(file_lane, "current_user_id", lambda request: OWNER)
    store, db = open_store(queue_host=request.param)
    db.execute(
        "INSERT INTO users (id, auth_provider, provider_subject, email, created_at, updated_at) "
        "VALUES (?, 'google', ?, 'test@example.test', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)",
        (OWNER, uuid4().hex),
    )
    seen = SimpleNamespace(searches=[], limits=[], tools=[], choices=[], answer=ANSWER,
                           picks_web=False, native_tools=True, search_error=None, before="")
    model = ChoiceModel(seen)
    app = chat_app(store, model)
    try:
        yield SimpleNamespace(app=app, model=model, store=store, db=db, root=tmp_path)
    finally:
        db.close()


@pytest.fixture
def turn(world, monkeypatch):
    seen = world.model.seen
    seen.world = world

    async def search(query, **kwargs):
        seen.searches.append(query)
        seen.limits.append(kwargs.get("limit"))
        if seen.search_error is not None:
            raise seen.search_error
        return [Evidence(id="ev_1", title="바깥 자료", url="https://example.com/a", snippet="바깥 글",
                         provider="test", retrieved_at="2000-01-01T00:00:00Z", source_type="search")]

    async def pc_tools(_request, *, uid, model_id, user_text=None):
        return pc_tools_for_turn(user_text)

    async def native_tools(_request, _model_id):
        return seen.native_tools

    provider = SimpleNamespace(search=search, fetch=None)
    world.app.state.auto_grounding = AutoGroundingService(provider)
    world.app.state.grounded_chat = chat_routes.GroundedChatService(world.model, provider)
    monkeypatch.setattr(chat_pc_drive, "chat_pc_route_declares_tools", native_tools)
    monkeypatch.setattr(chat_routes, "_chat_pc_tools_for_turn", pc_tools)
    return seen


async def no_file(turn):
    return await turn.world.store.append_exchange(OWNER, None, QUESTION, ANSWER, product_scope=PRODUCT_SCOPE_CHAT)


def test_description_names_plain_conversation_and_exclusions():
    description = WEB_SEARCH_TOOL.description.lower()
    for term in ("weather", "places", "schedules", "greeting", "translation", "writing", "calculation", "attached"):
        assert term in description, term
    assert len(WEB_SEARCH_TOOL.description) <= 360


async def test_plain_conversation_lets_model_choose_one_web_search(turn):
    cid = await no_file(turn)
    turn.picks_web, turn.before = True, "찾아볼게요. "
    result = await ask(turn.world, STREAM, cid, PLACES_NO_RULE)
    assert turn.searches == [PLACES_NO_RULE]
    assert turn.world.model.calls == 2
    assert "web_search" in turn.tools[0] and "web_search" not in turn.tools[1]
    assert turn.choices[0] == "auto" and turn.tools[1] == []
    assert result["evidence"] == [{"id": "ev_1", "title": "바깥 자료", "url": "https://example.com/a",
                                   "snippet": "바깥 글", "retrieved_at": "2000-01-01T00:00:00Z",
                                   "source_type": "search"}]
    stored = turn.world.db.execute(
        "SELECT sources FROM messages WHERE role='assistant' ORDER BY rowid DESC LIMIT 1").fetchone()[0]
    assert "example.com" in str(stored)


async def test_server_pre_search_stays_for_weather_without_tool_offer(turn):
    cid = await no_file(turn)
    result = await ask(turn.world, STREAM, cid, WEATHER)
    assert len(turn.searches) == 1 and turn.world.model.calls == 1
    assert "web_search" not in turn.tools[-1]
    assert result["evidence"] and "바깥 글" in turn.world.model.contexts[-1]


async def test_explicit_search_button_is_unchanged(turn):
    cid = await no_file(turn)
    result = await ask(turn.world, STREAM, cid, QUESTION, web_search=True)
    assert len(turn.searches) == 1 and "web_search" not in turn.tools[-1]
    assert result["evidence"]


async def test_search_fact_stays_in_model_history_next_turn(turn):
    cid = await no_file(turn)
    turn.picks_web, turn.before = True, "찾아볼게요. "
    first = await ask(turn.world, STREAM, cid, PLACES_NO_RULE)
    cid = first["conversation_id"]
    stored_answer = turn.world.db.execute(
        "SELECT content FROM messages WHERE role='assistant' ORDER BY rowid DESC LIMIT 1").fetchone()[0]
    turn.picks_web = False
    await ask(turn.world, STREAM, cid, FOLLOWUP)
    assert "<!--search_evidence_used" not in str(turn.world.model.messages[-1])
    context = turn.world.model.contexts[-1]
    prefix = " ".join(stored_answer.split())[:60]
    assert "[이전 검색] 아래 앞선 답변은" in context
    assert "검색하지 않았다고" in context
    assert f"- 「{prefix}」" in context
    assert "이전 대화의 내부 표시" not in context and "이 앞선 답변은" not in context
    assert len(turn.searches) == 1


async def test_search_fact_note_reaches_completed_chat_route(turn):
    cid = await turn.world.store.append_exchange(
        OWNER, None, QUESTION, ANSWER, product_scope=PRODUCT_SCOPE_CHAT,
        assistant_sources=[{"url": "https://example.com/a", "title": "출처",
                            "retrieved_at": "2000-01-01T00:00:00Z"}],
    )
    await ask(turn.world, CHAT, cid, "그거 다시 설명해 줘")
    assert "<!--search_evidence_used" not in str(turn.world.model.messages[-1])
    context = turn.world.model.contexts[-1]
    assert "[이전 검색] 아래 앞선 답변은" in context
    assert "검색하지 않았다고" in context
    assert f"- 「{ANSWER[:60]}」" in context


async def test_without_native_tools_no_search_or_tool_for_plain_question(turn):
    turn.native_tools = False
    cid = await no_file(turn)
    await ask(turn.world, STREAM, cid, PLACES_NO_RULE)
    assert turn.searches == [] and turn.world.model.calls == 1
    assert "web_search" not in turn.tools[-1]
    assert NOT_SEARCHED_NOTE not in turn.world.model.contexts[-1]


async def test_web_search_coexists_with_pc_and_connector_tools(turn, monkeypatch):
    offered = (CONNECTOR_TOOL_DECLARATIONS[0],)

    async def connector_tools(*_args, **_kwargs):
        return offered

    monkeypatch.setattr(chat_routes, "_chat_connector_tools_for_turn", connector_tools)
    monkeypatch.setattr(chat_routes, "google_connector_turn_for_text", AsyncMock(return_value=True))
    cid = await no_file(turn)
    await ask(turn.world, STREAM, cid, "주말에 뭐 할까?")
    names = turn.tools[-1]
    pc_names = {tool.name for tool in pc_tools_for_turn("주말에 뭐 할까?")}
    assert pc_names <= set(names)
    assert "web_search" in names
    assert offered[0].name in names
    assert turn.choices[-1] == "auto"
    assert NOT_SEARCHED_NOTE not in turn.world.model.contexts[-1]

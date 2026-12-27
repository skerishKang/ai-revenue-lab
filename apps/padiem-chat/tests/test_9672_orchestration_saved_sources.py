"""#9672 채팅 스트림과 승인 이어가기에서 근거 답의 출처가 저장된다.
  - 승인 이어가기(resume)도 같은 계약을 지킨다.
  - 챗 스트림 종료(finish_chat_stream_turn)와 PC 레인 답 저장
    (_append_lane_answer)도 출처를 message에 남긴다.
  - 출처가 없는 턴은 종전 모양(출처 키 없음)을 유지한다.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from app import chat_pc_drive as lane
from app import orchestration_routes as routes
from _support.pc_http_boundary import RecordingModel, chat_request, sse_frames, stream_body
from app import chat_routes
from app.history import D1HistoryStore, PRODUCT_SCOPE_CHAT
from _support.b66_conversation_isolation import (
    D1Sqlite,
    MIGRATIONS,
    OWNER,
    setup_database,
)

QUESTION = "서울 오늘 미세먼지 어때?"
RUN_ID = "chat_pcq_" + "a1" * 16
EXPECTED_SOURCES = [{
    "url": "https://example.com/meta-earnings",
    "title": "Meta Platforms earnings",
    "retrieved_at": "2026-10-22T00:00:00Z",
}]


def _store():
    db = setup_database()
    db.executescript((MIGRATIONS / "168_messages_sources.sql").read_text(encoding="utf8"))
    return D1HistoryStore(D1Sqlite(db)), db


def _evidence() -> list:
    from padiem_ai_core.contracts import Evidence

    return [Evidence(
        id="ev_1",
        title="Meta Platforms earnings",
        url="https://example.com/meta-earnings",
        snippet="reported revenue",
        retrieved_at="2026-10-22T00:00:00Z",
        provider="tinyfish",
        source_type="search",
    )]


class _Bridge:
    async def resume(self, **fields):
        return SimpleNamespace(
            orchestration={"status": "completed"},
            answer="서울 미세먼지는 [1]였습니다.",
            decision_status="completed",
            user_text=QUESTION,
            conversation_id=None,
        )


class _PreparedEvidence:
    def __init__(self, context: str, evidence: list) -> None:
        self.context = context
        self.evidence = evidence


class _FakeAutoGrounding:
    def __init__(self, prepared) -> None:
        self._prepared = prepared

    def decide(self, messages, *, skill, explicit_search=False, util_scope=None):
        from _support.grounding_decision import decide
        return decide(messages, explicit_search=explicit_search, util_scope=util_scope)

    def can_search(self, messages):
        return True

    async def prepare(self, messages, *, skill, additional_system_context=None,
                      explicit_search=False, util_scope=None):
        return SimpleNamespace(prepared=self._prepared)


async def _no_pc_lane(*args, **kwargs):
    return None


def _install(monkeypatch, store, bridge, auto_grounding):
    monkeypatch.setattr(routes, "_bridge", lambda request: bridge)
    monkeypatch.setattr(routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(routes, "current_user_id", lambda request: OWNER)
    monkeypatch.setattr(lane, "auth_ready", lambda request: True)
    monkeypatch.setattr(lane, "current_user_id", lambda request: OWNER)
    monkeypatch.setattr(lane, "execute_chat_pc_drive_lane", _no_pc_lane)
    return bridge


def _request(payload, store, bridge, auto_grounding):
    request = Request({
        "type": "http",
        "method": "POST",
        "path": "/api/orchestration/resume",
        "headers": [(b"content-type", b"application/json")],
    })
    request.scope["app"] = SimpleNamespace(
        state=SimpleNamespace(
            orchestration_bridge=bridge,
            history_store=store,
            usage_gate_enforced=False,
            usage_gate=None,
            b66_member_admin_store=SimpleNamespace(is_admin=False, runtime_access=None),
            settings=SimpleNamespace(runtime_mode="mock"),
            auto_grounding=auto_grounding,
        )
    )
    request._body = json.dumps(payload).encode("utf-8")
    return request


def _grounded():
    prepared = _PreparedEvidence("웹 근거 사용 규칙\n[1] example", _evidence())
    return _FakeAutoGrounding(prepared)


def _assistant_sources(detail) -> object:
    assistant = [m for m in detail["messages"] if m["role"] == "assistant"]
    assert len(assistant) == 1
    return assistant[0].get("sources")


@pytest.mark.asyncio
async def test_chat_grounded_answer_saves_sources(monkeypatch):
    store, db = _store()
    try:
        monkeypatch.setattr(chat_routes, "auth_ready", lambda request: True)
        monkeypatch.setattr(chat_routes, "current_user_id", lambda request: OWNER)
        request = chat_request({"messages": [{"role": "user", "content": QUESTION}]},
                               store, RecordingModel("서울 미세먼지는 [1]였습니다."))
        request.app.state.auto_grounding = _grounded()
        status, raw = await stream_body(request)
        assert status == 200
        name, body = sse_frames(raw)[-1]
        assert name == "done"
        assert body["answer_status"] == "answered_with_evidence"
        assert len(body["evidence"]) == 1
        detail = await store.get_conversation(
            OWNER, body["conversation_id"], product_scope=PRODUCT_SCOPE_CHAT,
        )
        assert detail is not None
        assert _assistant_sources(detail) == EXPECTED_SOURCES
    finally:
        db.close()


@pytest.mark.asyncio
async def test_orchestration_resume_grounded_answer_saves_sources(monkeypatch):
    store, db = _store()
    try:
        bridge = _Bridge()
        grounding = _grounded()
        _install(monkeypatch, store, bridge, grounding)
        payload = {
            "continuationRef": "cont_" + "r" * 16,
            "pauseId": "pause9672",
            "outcome": "approved",
            "requiresTrustedDecision": True,
        }
        response = await routes.api_orchestration_resume(
            _request(payload, store, bridge, grounding),
        )
        assert response.status_code == 200
        body = json.loads(response.body)
        assert body["answer_status"] == "answered_with_evidence"
        detail = await store.get_conversation(
            OWNER, body["conversation_id"], product_scope=PRODUCT_SCOPE_CHAT,
        )
        assert detail is not None
        assert _assistant_sources(detail) == EXPECTED_SOURCES
    finally:
        db.close()


@pytest.mark.asyncio
async def test_finish_chat_stream_turn_saves_sources():
    # begin/finish는 claw_run_history 등 전체 마이그레이션이 필요하다.
    from _support.multi_tool_result_storage import _database, _store as _full_store

    db = _database()
    store = _full_store(db)
    try:
        cid = await store.begin_chat_stream_turn(
            user_id=OWNER, run_id=RUN_ID, workspace_id="ws_" + "e" * 12,
            user_text=QUESTION, conversation_id=None,
        )
        saved = await store.finish_chat_stream_turn(
            user_id=OWNER, run_id=RUN_ID,
            answer="서울 미세먼지는 [1]였습니다.",
            sources=EXPECTED_SOURCES,
        )
        assert saved == cid
        detail = await store.get_conversation(
            OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT,
        )
        assert detail is not None
        assert _assistant_sources(detail) == EXPECTED_SOURCES
    finally:
        db.close()


class _LaneStore:
    """_append_lane_answer의 저장 위임만 기록하는 가짜 저장소."""

    def __init__(self, action: str) -> None:
        self._action = action
        self.calls: list[tuple[str, dict]] = []

    async def get_claw_run(self, uid, run_id):
        return {
            "result_summary": "verified result",
            "conversation_id": "chat_" + "c" * 32,
            "action": self._action,
        }

    async def append_local_task_result(self, **kwargs):
        self.calls.append(("append_local_task_result", kwargs))
        return True

    async def seal_run_terminal(self, **kwargs):
        self.calls.append(("seal_run_terminal", kwargs))
        return True


@pytest.mark.asyncio
async def test_append_lane_answer_forwards_sources_to_local_result():
    fake = _LaneStore("pc_drive_query")
    saved = await lane._append_lane_answer(
        None, fake, uid=OWNER, run_id=RUN_ID, content="답 [1]",
        sources=EXPECTED_SOURCES,
    )
    assert saved is True
    kind, kwargs = fake.calls[0]
    assert kind == "append_local_task_result"
    assert kwargs["sources"] == EXPECTED_SOURCES


@pytest.mark.asyncio
async def test_append_lane_answer_forwards_sources_to_sealed_terminal():
    fake = _LaneStore("pc_files_query")
    saved = await lane._append_lane_answer(
        None, fake, uid=OWNER, run_id=RUN_ID, content="답 [1]",
        sources=EXPECTED_SOURCES,
    )
    assert saved is True
    kind, kwargs = fake.calls[0]
    assert kind == "seal_run_terminal"
    assert kwargs["sources"] == EXPECTED_SOURCES

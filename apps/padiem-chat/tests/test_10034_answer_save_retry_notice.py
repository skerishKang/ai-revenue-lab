"""#10034: completed-answer and failed-turn save failures retry once and tell the user."""
from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from app import chat_failed_turn as failed_turn
from app import orchestration_routes as routes
from app.chat_failed_turn import (
    COPY_STALLED,
    SAVE_FAILED_NOTICE_TEXTS,
    TurnSaveGuard,
    save_failed_exchange,
)

USER = "usr_" + "1" * 32
CONVERSATION = "chat_" + "2" * 32
ANSWER = "답 본문은 그대로 남습니다."
PRIVATE_BODY = "private-store-body-must-not-log"

pytestmark = pytest.mark.asyncio


class _Store:
    def __init__(self, actions):
        self.actions = list(actions)
        self.calls = []

    async def append_exchange(self, user_id, conversation_id, user_text, answer, **kwargs):
        self.calls.append({
            "user_id": user_id, "conversation_id": conversation_id,
            "user_text": user_text, "answer": answer, "kwargs": kwargs,
        })
        action = self.actions.pop(0) if self.actions else "ok"
        if action == "fail":
            raise RuntimeError(PRIVATE_BODY)
        return conversation_id or "chat_saved"

    async def get_conversation(self, uid, conversation_id, **kwargs):
        return None

    async def _first(self, *args, **kwargs):
        return None


class _Bridge:
    def __init__(self, answer=ANSWER, conversation_id=None):
        self.answer = answer
        self.conversation_id = conversation_id

    async def start(self, **fields):
        return SimpleNamespace(
            orchestration={"status": "completed"},
            answer=self.answer,
            decision_status="completed",
            user_text=fields["user_text"],
            conversation_id=self.conversation_id,
        )


def _request(store, *, headers=None):
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(history_store=store)),
        state=SimpleNamespace(),
        headers=dict(headers or {}),
    )


def _save_logs(caplog):
    return [
        record for record in caplog.records
        if record.name in {"app.orchestration_routes", "app.chat_failed_turn"}
    ]


def _assert_log(record, *, event, stage):
    payload = json.loads(record.getMessage())
    assert set(payload) == {"event", "stage", "exception", "at"}
    assert (payload["event"], payload["stage"]) == (event, stage)
    assert payload["exception"] == "RuntimeError"
    assert PRIVATE_BODY not in record.getMessage()


async def _direct(request, bridge):
    return await routes._answer_orchestration_direct(
        request,
        routes.OrchestrationTiming(),
        bridge,
        USER,
        SimpleNamespace(messages=[], model_id="synthetic"),
        None,
        "질문",
        None,
        None,
        None,
        5.0,
        {},
        [],
    )


async def test_completed_answer_save_success_is_unchanged(caplog):
    store = _Store(["ok"])
    with caplog.at_level(logging.WARNING):
        response = await _direct(_request(store), _Bridge(conversation_id=CONVERSATION))
    assert response.status_code == 200
    payload = json.loads(response.body)
    assert payload["answer"] == ANSWER
    assert payload["conversation_id"] == CONVERSATION
    assert "save_notice" not in payload
    assert len(store.calls) == 1
    assert _save_logs(caplog) == []


async def test_completed_answer_first_failure_retries_and_succeeds(caplog):
    store = _Store(["fail", "ok"])
    with caplog.at_level(logging.WARNING):
        response = await _direct(_request(store), _Bridge(conversation_id=CONVERSATION))
    payload = json.loads(response.body)
    assert payload["answer"] == ANSWER
    assert payload["conversation_id"] == CONVERSATION
    assert "save_notice" not in payload
    assert len(store.calls) == 2
    assert _save_logs(caplog) == []


async def test_completed_answer_two_failures_log_notice_and_keep_answer(caplog):
    store = _Store(["fail", "fail"])
    with caplog.at_level(logging.WARNING):
        response = await _direct(_request(store), _Bridge(conversation_id=CONVERSATION))
    payload = json.loads(response.body)
    assert payload["answer"] == ANSWER
    assert payload["conversation_id"] == CONVERSATION
    assert payload["save_notice"] == SAVE_FAILED_NOTICE_TEXTS["ko"]
    assert len(store.calls) == 2
    logs = _save_logs(caplog)
    assert len(logs) == 1
    _assert_log(logs[0], event="orchestration_routes", stage="save_terminal_history")


async def test_completed_answer_notice_uses_english_locale(caplog):
    store = _Store(["fail", "fail"])
    request = _request(store, headers={"accept-language": "en-US,en;q=0.9"})
    with caplog.at_level(logging.WARNING):
        response = await _direct(request, _Bridge(conversation_id=CONVERSATION))
    payload = json.loads(response.body)
    assert payload["answer"] == ANSWER
    assert payload["save_notice"] == SAVE_FAILED_NOTICE_TEXTS["en"]


class _Event:
    def __init__(self, *, delta=None, done=False):
        self.tool_call = None
        self.delta_thought = None
        self.delta_content = delta
        self.done = done


class _Stream:
    def __init__(self):
        self.events = iter([_Event(delta=ANSWER), _Event(done=True)])

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            return next(self.events)
        except StopIteration:
            raise StopAsyncIteration

    async def aclose(self):
        pass


@asynccontextmanager
async def _tier(*args, **kwargs):
    yield


async def test_completed_ndjson_two_failures_keep_answer_and_add_notice(monkeypatch, caplog):
    store = _Store(["fail", "fail"])

    async def open_stream(*args, **kwargs):
        return _Stream()

    monkeypatch.setattr(routes, "_model_first_open_stream", open_stream)
    monkeypatch.setattr(routes, "chat_request_tier_context", _tier)
    request = _request(store)
    with caplog.at_level(logging.WARNING):
        frames = []
        async for chunk in routes._model_first_ndjson(
            request,
            timing=routes.OrchestrationTiming(),
            raw={"tier": "free"},
            messages=[],
            skill=None,
            policy=SimpleNamespace(model_id="synthetic"),
            context=None,
            tools=(),
            uid=USER,
            user_text="질문",
            conversation_id=None,
            store=store,
            grounding_notice={},
            grounded_evidence=[],
            grounding_context=None,
        ):
            frames.append(json.loads(chunk))
    delta = "".join(frame.get("text", "") for frame in frames if frame.get("type") == "delta")
    done = next(frame for frame in frames if frame.get("type") == "done")
    assert delta == ANSWER
    assert done["save_notice"] == SAVE_FAILED_NOTICE_TEXTS["ko"]
    assert len(store.calls) == 2
    assert len(_save_logs(caplog)) == 1


async def test_failed_turn_save_success_is_unchanged(caplog):
    store = _Store(["ok"])
    guard = TurnSaveGuard(store, USER, None, "질문", notice_language="ko")
    with caplog.at_level(logging.WARNING):
        saved = await guard.fail(COPY_STALLED)
    assert saved == "chat_saved"
    assert len(store.calls) == 1
    assert guard.save_notice_fields == {}
    assert _save_logs(caplog) == []


async def test_failed_turn_first_failure_retries_and_succeeds(caplog):
    store = _Store(["fail", "ok"])
    guard = TurnSaveGuard(store, USER, None, "질문", notice_language="ko")
    with caplog.at_level(logging.WARNING):
        saved = await guard.fail(COPY_STALLED)
    assert saved == "chat_saved"
    assert len(store.calls) == 2
    assert guard.save_notice_fields == {}
    assert _save_logs(caplog) == []


async def test_failed_turn_two_failures_log_and_attach_notice(caplog):
    store = _Store(["fail", "fail"])
    guard = TurnSaveGuard(store, USER, None, "질문", notice_language="ko")
    with caplog.at_level(logging.WARNING):
        saved = await guard.fail(COPY_STALLED)
    assert saved is None
    assert len(store.calls) == 2
    assert guard.save_notice_fields == {
        "save_notice": SAVE_FAILED_NOTICE_TEXTS["ko"],
    }
    logs = _save_logs(caplog)
    assert len(logs) == 1
    _assert_log(logs[0], event="chat_failed_turn", stage="save_failed_exchange")


async def test_failed_turn_notice_uses_english_locale_and_helper_contract(caplog):
    store = _Store(["fail", "fail"])
    sink = {}
    with caplog.at_level(logging.WARNING):
        saved = await save_failed_exchange(
            store, USER, None, "질문", COPY_STALLED, failure_sink=sink,
        )
    assert saved is None
    assert sink == {"failed": True}
    guard = TurnSaveGuard(_Store(["fail", "fail"]), USER, None, "질문", notice_language="en")
    with caplog.at_level(logging.WARNING):
        await guard.fail(COPY_STALLED)
    assert guard.save_notice_fields["save_notice"] == SAVE_FAILED_NOTICE_TEXTS["en"]


async def test_incomplete_handler_returns_notice_fields_for_error_frame(caplog):
    store = _Store(["fail", "fail"])
    guard = TurnSaveGuard(store, USER, None, "질문", notice_language="ko")
    handler = routes._incomplete_handler(guard)
    with caplog.at_level(logging.WARNING):
        extra = await handler("", "engine_execution_failed", False)
    assert extra == {
        "save_notice": SAVE_FAILED_NOTICE_TEXTS["ko"],
    }


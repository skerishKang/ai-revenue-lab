"""회원이 자기 키로 묻는 차례: 채팅 길이 답하고, 키 값은 어디에도 남지 않는다."""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest

from _support.byok_product_e2e import (
    CUSTOM_KEY, DEFAULT_ANSWER, MODEL_ID, OWNER, PROVIDER_ID, ProviderRecorder, build_app, request, save_key,
    sse_events,
)

QUESTION = "안녕하세요"
KEY_PARTS = (CUSTOM_KEY, CUSTOM_KEY[8:-4])


class Gate:
    def __init__(self):
        self.calls = []

    async def authorize(self, **who):
        self.calls.append(who["user_id"])
        return SimpleNamespace(allowed=True, code=None, user_message=None, status_code=200, retry_after_seconds=None)


class Usage:
    def __init__(self):
        self.rows = []

    async def record(self, **row):
        self.rows.append(row)


class NoWorkLane:
    """작업 길. 준비 상태를 포함해 무엇이든 물으면 실패한다."""

    def __getattr__(self, name):
        raise AssertionError(f"work lane asked: {name}")


def _refused(status):
    # 공급자가 받은 키를 오류 글에 그대로 되돌려 주는 나쁜 경우
    return lambda sent: httpx.Response(status, json={"error": {
        "message": "bad key " + sent.headers["authorization"]}}, headers={"x-echo": CUSTOM_KEY})


def _broken(error):
    def answer(_sent):
        raise error("could not reach with " + CUSTOM_KEY)
    return answer


ANSWERS = {
    "answered": None, "refused": _refused(401), "limited": _refused(429), "down": _refused(500),
    "rejected": _refused(400), "timeout": _broken(httpx.ReadTimeout), "unreachable": _broken(httpx.ConnectError),
    "not-json": lambda _sent: httpx.Response(200, text="oops " + CUSTOM_KEY),
}


def ask(answer=None, *, via_engine=False, path="/api/chat/stream", bridge=NoWorkLane):
    recorder = ProviderRecorder(answer)

    async def scenario():
        good, recorder._handler = recorder._handler, ProviderRecorder()._handler
        app, d1, _history, _keys, _recorder = build_app(recorder)
        app.state.settings = replace(app.state.settings, byok_via_b14=via_engine)
        app.state.orchestration_bridge = bridge() if bridge else None
        app.state.byok_usage_store = Usage()
        await save_key(app, OWNER, CUSTOM_KEY)
        recorder._handler = good
        app.state.usage_gate, app.state.usage_gate_enforced = Gate(), True
        response = await request(app, "POST", path, uid=OWNER, json_body={
            "messages": [{"role": "user", "content": QUESTION}],
            "custom": {"provider": PROVIDER_ID, "model": MODEL_ID}})
        return app, d1, response

    app, d1, response = asyncio.run(scenario())
    return SimpleNamespace(app=app, d1=d1, response=response, sent=recorder)


def _same(result):
    """선택과 상관없이 같아야 하는 것. 대화 번호와 걸린 시간만 뺀다."""
    varying = {"conversation_id", "turn_id", "duration_ms"}
    turns = [message for row in result.d1.conversations() for message in result.d1.messages(row["id"])]
    events = sse_events(result.response.text) or [("json", result.response.json())]
    return {
        "status": result.response.status_code,
        "events": [(name, {key: value for key, value in data.items() if key not in varying}) for name, data in events],
        "saved": [(row["role"], row["content"]) for row in turns],
        "sent": [json.loads(item.content) for item in result.sent.requests],
        "counted": result.app.state.usage_gate.calls,
        "used": [{key: value for key, value in row.items() if key not in varying}
                 for row in result.app.state.byok_usage_store.rows],
        "managed": result.app.state.b14_client.calls,
    }


@pytest.mark.parametrize("bridge", [NoWorkLane, None], ids=["work-lane-there", "work-lane-missing"])
def test_the_chat_lane_answers_whatever_the_work_lane_is_doing(bridge):
    result = ask(via_engine=True, bridge=bridge)
    found = _same(result)
    assert found["events"] == [("delta", {"delta": DEFAULT_ANSWER}), ("done", {"done": True})]
    assert found["saved"] == [("user", QUESTION), ("assistant", DEFAULT_ANSWER)]
    assert result.sent.authorization(0) == "Bearer " + CUSTOM_KEY
    assert (len(found["sent"]), found["managed"]) == (1, 0)


@pytest.mark.parametrize("name", ANSWERS)
def test_the_choice_changes_neither_the_answer_nor_what_is_counted(name):
    off, on = _same(ask(ANSWERS[name])), _same(ask(ANSWERS[name], via_engine=True))
    assert off == on
    assert (len(off["used"]), set(off["counted"])) == (1, {OWNER})


@pytest.mark.parametrize("via_engine", [False, True], ids=["choice-off", "choice-on"])
@pytest.mark.parametrize("path", ["/api/chat/stream", "/api/chat"])
@pytest.mark.parametrize("name", ANSWERS)
def test_the_key_is_in_no_log_error_or_saved_row(name, path, via_engine, caplog, capfd):
    caplog.set_level(logging.DEBUG)
    result = ask(ANSWERS[name], via_engine=via_engine, path=path)
    assert result.sent.authorization(0) == "Bearer " + CUSTOM_KEY  # 키를 실제로 쓴 차례다
    printed = "".join(capfd.readouterr())
    logs = "\n".join(
        record.getMessage() + str(record.__dict__) + (logging.Formatter().formatException(record.exc_info)
                                                      if record.exc_info else "")
        for record in caplog.records)
    kept = "\n".join(result.d1.conn.iterdump())
    reply = result.response.text + str(result.response.headers)
    for place, text in {"log": logs, "printed": printed, "db": kept, "reply": reply,
                        "usage": str(result.app.state.byok_usage_store.rows)}.items():
        assert not any(part in text for part in KEY_PARTS), place

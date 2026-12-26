"""완성 답과 스트림의 입력·응답·남는 기록을 대조한다. 차이가 사라져도 실패해야 한다."""
from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest
from _support.answer_lanes import LaneModel, prepare
from _support.compare_usage import MeasuredUsage
from _support.turn_save import (
    ANSWER,
    PART,
    QUESTION,
    body,
    chat_app,
    open_store,
    post,
    saved_turns,
)
from app.auto_grounding import AutoGroundingService
from app.b14_client import ChatRuntimeError, ChatStreamEvent
from app.calendar_store import D1CalendarStore
from app.d1_sqlite import SqliteD1
from app.evidence import Evidence
from app.grounding import GroundedChatService
from app.queue_store_proxy import QueueForwardingHistoryStore

FOUND = Evidence(id="ev_1", title="대기질", url="https://air.example/seoul", snippet="요약",
                 retrieved_at="2026-12-25T00:00:00Z", provider="test", source_type="search")
SOURCE = {"url": FOUND.url, "title": FOUND.title, "retrieved_at": FOUND.retrieved_at}
CALENDAR = "내일 치과 일정 등록해줘"


class RecordingModel(LaneModel):
    def __init__(self, case):
        super().__init__([("확인한 자료입니다 [1].", "stop")] * 3 if case == "web" else [(ANSWER, "stop")])
        self.case = case
        self.reached = asyncio.Event()

    async def interrupt(self):
        if self.case == "stop":
            self.reached.set()
            await asyncio.Event().wait()
        raise ChatRuntimeError(504, "upstream_timeout", "늦음")

    async def complete(self, messages, **options):
        result = await super().complete(messages, **options)
        if self.case in ("stop", "error"):
            await self.interrupt()
        return result

    async def stream_text_auto(self, messages, **options):
        if self.case in ("stop", "error"):
            self._next(messages, options)
            yield ChatStreamEvent(delta_content=PART)
            await self.interrupt()
        else:
            async for event in super().stream_text_auto(messages, **options):
                yield event


async def observe(path, case, payload):
    inner, db = open_store()
    queue = AsyncMock(side_effect=AssertionError("unexpected PC request"))
    store = QueueForwardingHistoryStore(inner, Mock(call=queue))
    model = RecordingModel(case)
    app = chat_app(store, model)
    gate = MeasuredUsage(db)
    app.state.usage_gate_enforced = True
    app.state.usage_gate = gate
    app.state.calendar_store = D1CalendarStore(SqliteD1(db))
    if case == "web":
        provider = Mock(search=AsyncMock(return_value=[FOUND]))
        app.state.grounded_chat = GroundedChatService(app.state.b14_client, provider)
        app.state.auto_grounding = AutoGroundingService(provider)
    sent = []

    async def capture(scope, receive, send):
        async def record(message):
            sent.append(message)
            await send(message)
        await app(scope, receive, record)

    try:
        task = asyncio.create_task(post(capture, path, payload))
        if case == "stop":
            await model.reached.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            await task
        status = [item["status"] for item in sent if item["type"] == "http.response.start"]
        raw = b"".join(item.get("body", b"") for item in sent).decode()
        frames = [json.loads(line[5:]) for line in raw.splitlines() if line.startswith("data:")]
        result = frames[-1] if frames else json.loads(raw or "{}")
        return dict(status=status, error=result.get("error", {}).get("code"),
                    answer=result.get("answer", "") if not frames else "".join(f.get("delta", "") for f in frames),
                    done=raw.count("event: done"), evidence=result.get("evidence", []),
                    requests=[json.loads(item) for item in model.received], usage=gate.calls,
                    saved=saved_turns(db), links=db.execute("SELECT count(*) FROM chat_attachment_links").fetchone()[0],
                    sources=[json.loads(row[0]) for row in db.execute("SELECT sources FROM messages WHERE sources IS NOT NULL")],
                    pc=queue.call_count)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        db.close()


@pytest.mark.parametrize("case", ["text", "stop", "error", "web", "calendar"])
async def test_delivery_pair(monkeypatch, case):
    prepare(monkeypatch)
    payload = body(text=CALENDAR if case == "calendar" else QUESTION)
    if case == "web":
        payload["web_search"] = True
    if case == "calendar":
        payload["timezone"] = "Asia/Seoul"
    async with asyncio.timeout(20):
        pair = [await observe(path, case, payload) for path in ("/api/chat", "/api/chat/stream")]
    completed, streamed = pair
    for item in pair:
        assert (item['usage'], item['links'], item['pc']) == (1, 0, 0)
        assert item['sources'] == ([[SOURCE]] if case == 'web' else [])
        evidence = dict(SOURCE, id=FOUND.id, snippet=FOUND.snippet, source_type=FOUND.source_type)
        assert item['evidence'] == ([evidence] if case == 'web' else [])
        assert item['error'] == ('upstream_timeout' if case == 'error' else None)

    if case == 'calendar':
        assert completed['requests'] == streamed['requests'] == []
    elif case == 'web':
        # SEARCH_PLAN_AND_CONTEXT: 완성 답만 검색 계획을 따로 묻고 스트림은 PC 문맥을 한 번 더 보낸다.
        plan, synthesis = completed['requests']
        stream_call, = streamed['requests']
        assert plan == [payload['messages'], None]
        assert synthesis[0] == stream_call[0] == payload['messages']
        assert FOUND.url in synthesis[1] and stream_call[1].startswith(synthesis[1])
        marker = 'padiem-pc-work-context.v1'
        assert (synthesis[1].count(marker), stream_call[1].count(marker)) == (1, 2)
    else:
        request, = completed['requests']
        assert request[0] == payload['messages'] and 'padiem-pc-work-context.v1' in request[1]
        assert completed['requests'] == streamed['requests']

    question = ('user', payload['messages'][0]['content'], 'complete')
    assert streamed['status'] == [200]
    assert completed['done'] == 0
    if case in ('stop', 'error'):
        # STOP_BEFORE_HEADERS / TIMEOUT_AFTER_DELTA: 받기 시작한 답만 부분 저장한다.
        assert completed['status'] == ([] if case == 'stop' else [504])
        reason = ('답변을 끝까지 받지 못했습니다. 다시 시도해 주세요.' if case == 'stop'
                  else '응답이 늦어 답변을 만들지 못했습니다. 다시 시도해 주세요.')
        assert completed['answer'] == '' and streamed['answer'] == PART
        assert completed['saved'] == [[question, ('assistant', reason, 'failed')]]
        assert streamed['saved'] == [[question, ('assistant', PART, 'partial')]]
        assert streamed['done'] == 0
    else:
        expected = {'calendar': '시작 시간을 알려주세요.', 'web': '확인한 자료입니다 [1].'}.get(case, ANSWER)
        assert completed['status'] == [200] and streamed['done'] == 1
        assert completed['answer'] == streamed['answer'] == expected
        assert completed['saved'] == streamed['saved'] == [[question, ('assistant', expected, 'complete')]]

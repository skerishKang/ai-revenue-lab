"""읽기만 한 PC 차례의 답은 쓰는 대로 나오고, 화면에 나온 글과 저장된 글이 같다.

저장소와 채팅 길의 처리 순서, 엔진 요청을 읽는 코드는 실제 것이다. 모델과 엔진, PC만 대역이다.
"""
from __future__ import annotations

import asyncio
import json
import time
from contextlib import aclosing
from types import SimpleNamespace

import httpx
import pytest
from padiem_ai_engine_client import PadiemAiEngineClient, PadiemAiEngineClientError
from starlette.requests import Request

from _support.pc_tool_lanes import LISTED, PcLanes, RUN, kinds, tool_call
from _support.turn_save import OWNER, body
from app import chat_failed_turn, chat_pc_drive, chat_routes
from app.chat_failed_turn import COPY_INTERRUPTED
from app.harness_tool_rules import strip_turn_status_footer
from app.local_engine_transport import LocalEngineHttpTransport, LocalEngineTransportError
from app.orchestration_bridge import B62OrchestrationError
from app.pc_live_answer import certain_text, reads_only

GAP = 0.05
ANSWER = "폴더에 파일이 둘 있습니다.\n\n- notes.txt\n- 견적서.xlsx\n\n더 볼까요?"


def lanes_that_write(monkeypatch, *, pieces, end, orchestration=None, tool="files_list"):
    """엔진 대역: PC 결과가 온 뒤 답을 조각내어 쓰고, ``end``로 끝낸다(글이면 답, 예외면 실패)."""
    lanes = PcLanes(monkeypatch, events=(tool_call(tool),))
    lanes.offered_text, lanes.ended_at, lanes.stopped = [], None, False
    start = lanes.bridge.start

    async def writing(*, on_text=None, **asked):
        lanes.offered_text.append(on_text is not None)
        await lanes.send_to_pc(asked["session_id"])
        await listed(lanes, asked["session_id"])
        lanes.bridge.before_answer = None
        try:
            for piece in pieces:
                await asyncio.sleep(GAP)
                if on_text is not None:
                    on_text(piece)
            await asyncio.sleep(GAP)
        except asyncio.CancelledError:
            lanes.stopped = True
            raise
        lanes.ended_at = time.monotonic()
        lanes.bridge.script = end if isinstance(end, Exception) else (end, orchestration or {})
        return await start(**asked)

    lanes.bridge.start = writing
    return lanes


async def listed(lanes, run_id):
    """PC의 확인된 결과가 이 명령의 결과로 남는다. 일 전체는 답이 와야 끝난다."""
    lanes.db.execute("UPDATE oracle_mesh_dispatch SET state='done' WHERE run_id=?", (run_id,))
    await lanes.store.append_local_task_result(
        user_id=OWNER, run_id=run_id, message_id="oracle_mesh_result_list", summary="verified-completed",
        content=LISTED, status="completed", command_scope="oracle_mesh_cmd_list")


async def frames_of(lanes, *, stop_after=None):
    """[(온 때, 신호, 값)]. ``stop_after``번째 글까지만 읽고 화면이 떠난다."""
    app = lanes.chat_state()
    payload = json.dumps(body(text="내 PC의 D드라이브 목록 보여줘", pc_run_id=RUN)).encode()

    async def receive():
        return {"type": "http.request", "body": payload, "more_body": False}

    request = Request({"type": "http", "method": "POST", "path": "/api/chat/stream", "query_string": b"",
                       "headers": [(b"content-type", b"application/json")], "app": app, "state": {}}, receive)
    response = await chat_routes.api_chat_stream(request)
    found, texts = [], 0
    async with aclosing(response.body_iterator) as chunks:
        async for chunk in chunks:
            for frame in chunk.decode().strip().split("\n\n"):
                name, data = (row.split(": ", 1)[1] for row in frame.split("\n"))
                found.append((time.monotonic(), name, json.loads(data)))
                texts += name == "delta"
            if stop_after is not None and texts >= stop_after:
                break
    return found


def shown(found):
    return "".join(value["delta"] for _, name, value in found if name == "delta")


def last_saved(lanes):
    row = lanes.db.execute(
        "SELECT content, status FROM messages WHERE role='assistant' ORDER BY sequence_number DESC LIMIT 1").fetchone()
    return row["content"], row["status"]


def questions(lanes):
    return lanes.db.execute("SELECT COUNT(*) AS n FROM messages WHERE role='user'").fetchone()["n"]


def cut_up(text, size=6):
    return [text[at:at + size] for at in range(0, len(text), size)]


async def test_the_answer_is_on_the_screen_while_it_is_written_and_is_saved_the_same(monkeypatch):
    lanes = lanes_that_write(monkeypatch, pieces=cut_up(ANSWER), end=ANSWER)
    began = time.monotonic()
    found = await frames_of(lanes)
    first = next(when for when, name, _ in found if name == "delta")
    assert shown(found) == ANSWER == last_saved(lanes)[0]
    assert first < lanes.ended_at - GAP * 3
    assert found[-1][1:] == ("done", found[-1][2]) and found[-1][2]["turn_status"] == "complete"
    assert kinds([(name, value) for _, name, value in found]) == ["tool_started", "answer_started", "tool_completed"]
    assert (questions(lanes), lanes.sent_commands()) == (1, 1)
    print("FIRST_TEXT before=%.2f after=%.2f" % (lanes.ended_at - began, first - began))


@pytest.mark.parametrize("answer", [
    ANSWER + "\n[턴상태: 완료] 다 봤습니다", ANSWER + "\n\n[turn-status: complete]", "[참고] 파일 둘\n[턴 정리] 끝",
    "첫 줄\r\n둘째 줄\r\n", "\n  들여쓴 답  \n", "[턴상태: 완료] 라는 말로 시작\n그리고 이어짐",
])
@pytest.mark.parametrize("size", [1, 5])
async def test_the_trimmed_end_is_never_shown_and_nothing_comes_twice(monkeypatch, answer, size):
    monkeypatch.setitem(globals(), "GAP", 0)
    lanes = lanes_that_write(monkeypatch, pieces=cut_up(answer, size), end=answer)
    found = await frames_of(lanes)
    assert shown(found) == strip_turn_status_footer(answer.strip()) == last_saved(lanes)[0]
    assert found[-1][1] == "done"


def test_certain_text_is_always_a_beginning_of_the_saved_answer():
    for answer in (ANSWER, ANSWER + "\n[턴상태: 진행중] x", "a\u2028b\nc", "[턴", "x\n[turn-status", "끝\n\n  "):
        for at in range(len(answer) + 1):
            assert strip_turn_status_footer(answer.strip()).startswith(certain_text(answer[:at])), answer[:at]


@pytest.mark.parametrize("end", [
    B62OrchestrationError("agent_step_failed", "x", status_code=502), "다른 답입니다"], ids=["breaks-off", "other-text"])
async def test_an_answer_that_does_not_reach_its_end_is_kept_as_a_part(monkeypatch, end):
    lanes = lanes_that_write(monkeypatch, pieces=cut_up(ANSWER)[:4], end=end)
    found = await frames_of(lanes)
    name, last = found[-1][1:]
    assert name == "error" and not any(name == "done" for _, name, _ in found)
    assert last["error"] == {"code": "malformed_upstream", "message": COPY_INTERRUPTED}
    assert (last["answer_incomplete"], last["turn_status"]) == (True, "incomplete")
    assert last["conversation_id"]
    assert (shown(found), "partial") == last_saved(lanes)
    assert (questions(lanes), len(lanes.bridge.started)) == (1, 1)
    assert lanes.runs()[-1][1] == "failed"


async def test_stopping_keeps_what_was_on_the_screen_and_stops_the_engine(monkeypatch):
    lanes = lanes_that_write(monkeypatch, pieces=cut_up(ANSWER), end=ANSWER)
    found = await frames_of(lanes, stop_after=2)
    content, status = last_saved(lanes)
    assert lanes.stopped and lanes.ended_at is None
    assert (content, status) == (shown(found), "partial")
    assert ANSWER.startswith(content) and questions(lanes) == 1


async def test_leaving_before_the_first_word_still_gets_the_answer_once(monkeypatch):
    lanes = lanes_that_write(monkeypatch, pieces=["  "] * 40, end=ANSWER)

    async def leaves():
        await frames_of(lanes)

    turn = asyncio.create_task(leaves())
    await asyncio.sleep(GAP * 6)
    turn.cancel()
    await asyncio.gather(turn, return_exceptions=True)
    assert not lanes.stopped and questions(lanes) == 1
    while last_saved(lanes)[0] != ANSWER:
        await asyncio.sleep(GAP)
    found = lanes.db.execute("SELECT content, status FROM messages WHERE content=?", (ANSWER,)).fetchall()
    assert [row["status"] for row in found] == ["complete"] and len(lanes.bridge.started) == 1


async def test_a_part_that_cannot_be_marked_is_never_read_as_an_answer(monkeypatch):
    lanes = lanes_that_write(monkeypatch, pieces=cut_up(ANSWER)[:4], end="다른 답입니다")

    async def refuses(*_args):
        return False

    monkeypatch.setattr("app.pc_live_answer._mark_last_assistant_status", refuses)
    found = await frames_of(lanes)
    assert found[-1][2]["save_notice"] == chat_failed_turn.SAVE_FAILED_NOTICE_TEXTS["ko"]
    assert last_saved(lanes)[0] == COPY_INTERRUPTED


def test_only_plans_that_read_are_offered():
    offered = {tool.name for tool in chat_pc_drive.CHAT_PC_TOOL_DEFINITIONS
               if reads_only(chat_pc_drive.chat_pc_plan_for_tool(tool.name))}
    assert offered == {"query_drives", "files_list", "files"}
    assert not any(reads_only(plan) for plan in (
        chat_pc_drive.build_chat_pc_files_write_agent_plan(), chat_pc_drive.build_chat_pc_files_edit_agent_plan(),
        chat_pc_drive.build_chat_pc_files_mkdir_agent_plan(), chat_pc_drive.build_chat_pc_browser_agent_plan(), {}))


async def test_a_change_on_the_pc_is_never_offered(monkeypatch):
    lanes = lanes_that_write(monkeypatch, pieces=("먼저 온 글",), end=LISTED)
    monkeypatch.setattr("app.pc_live_answer._READ_STEPS", frozenset())
    found = await frames_of(lanes)
    assert (lanes.offered_text, shown(found)) == ([False], LISTED)


async def test_a_question_back_to_the_member_still_waits_for_an_answer(monkeypatch):
    lanes = lanes_that_write(
        monkeypatch, pieces=cut_up("어느 폴더를 볼까요?"), end="어느 폴더를 볼까요?",
        orchestration={"pc_outcome": "needs_info"})
    found = await frames_of(lanes)
    assert (shown(found), found[-1][2]["turn_status"]) == ("어느 폴더를 볼까요?", "needs_confirmation")


async def test_an_engine_that_writes_nothing_ahead_is_as_it_was(monkeypatch):
    lanes = lanes_that_write(monkeypatch, pieces=(), end=LISTED)
    found = await frames_of(lanes)
    assert [value["delta"] for _, name, value in found if name == "delta"] == [LISTED]
    assert found[-1][2]["turn_status"] == "complete"


# -- 엔진과의 연결 ---------------------------------------------------------------------------

EVENT = {"event_id": "evt_1", "kind": "run_completed"}
RESULT = {"events": [EVENT], "execution": {"answer": "가나다"}}
REQUEST = {
    "agent": {"id": "b62_auto", "title": "t", "description": "d", "task_type": "general", "optimize_for": "balanced",
              "model_policy": {"model": "m"}},
    "messages": [{"role": "user", "content": "q"}], "trace_id": "trace_1"}


def engine(answer):
    asked = []

    async def handler(request):
        asked.append((request.url.path, request.headers["accept"]))
        return answer() if callable(answer) else answer

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return PadiemAiEngineClient(
        transport=LocalEngineHttpTransport("http://127.0.0.1:8811", client=client),
        app_id="padiem-chat", caller_id="b62-chat", credential="x" * 40), asked


def lines(*records):
    return httpx.Response(200, headers={"content-type": "application/x-ndjson; charset=utf-8"}, content=b"".join(
        json.dumps(record).encode() + b"\n" for record in records))


async def test_text_ahead_and_the_result_come_from_one_request():
    client, asked = engine(lines(
        {"ok": True, "text_delta": {"delta": "가"}}, {"ok": True, "text_delta": {"delta": "나"}},
        {"ok": True, "event": EVENT}, {"ok": True, "orchestration": RESULT}))
    texts = []
    assert await client.orchestrate(REQUEST, on_text=texts.append) == RESULT
    assert texts == ["가", "나"]
    assert asked == [("/internal/v1/orchestrate", "application/x-ndjson")]


async def test_a_thought_reaches_neither_the_screen_nor_what_is_saved(monkeypatch):
    thought = "속으로 생각한 글"
    result = {"events": [EVENT], "execution": {"answer": ANSWER}}
    client, _asked = engine(lines(
        {"ok": True, "thought_delta": {"delta": thought}},
        *({"ok": True, "text_delta": {"delta": piece}} for piece in cut_up(ANSWER)),
        {"ok": True, "event": EVENT}, {"ok": True, "orchestration": result}))
    lanes = lanes_that_write(monkeypatch, pieces=(), end=ANSWER)
    start = lanes.bridge.start

    async def through_the_client(*, on_text, **asked):
        assert await client.orchestrate(REQUEST, on_text=on_text) == result
        return await start(on_text=None, **asked)

    lanes.bridge.start = through_the_client
    found = await frames_of(lanes)
    assert shown(found) == ANSWER == last_saved(lanes)[0]
    assert thought not in json.dumps([value for _, _, value in found], ensure_ascii=False)
    assert not lanes.db.execute("SELECT 1 FROM messages WHERE content LIKE ?", ("%생각한%",)).fetchall()


async def test_an_engine_that_does_not_know_the_offer_answers_as_ever():
    client, asked = engine(httpx.Response(200, json={"ok": True, "orchestration": RESULT}))
    texts = []
    assert await client.orchestrate(REQUEST, on_text=texts.append) == RESULT
    assert (texts, len(asked)) == ([], 1)


async def test_a_refusal_is_the_same_error_either_way():
    refusal = {"ok": False, "error": {"code": "upstream_server_error", "message": "m", "retryable": True,
                                      "metadata": {"upstream_status_code": 503}}}
    seen = []
    for options in ({}, {"on_text": lambda _text: None}):
        client, _asked = engine(httpx.Response(503, json=refusal))
        with pytest.raises(PadiemAiEngineClientError) as error:
            await client.orchestrate(REQUEST, **options)
        seen.append((error.value.code, error.value.status, error.value.retryable, dict(error.value.metadata)))
    assert seen[0] == seen[1]


async def test_a_wait_that_runs_out_is_still_a_timeout():
    def late():
        raise httpx.ReadTimeout("late")

    client, _asked = engine(late)
    with pytest.raises(LocalEngineTransportError) as error:
        await client.orchestrate(REQUEST, on_text=lambda _text: None)
    assert error.value.timed_out is True


async def test_a_stream_that_ends_without_its_result_is_an_error():
    client, _asked = engine(lines({"ok": True, "text_delta": {"delta": "가"}}))
    with pytest.raises(PadiemAiEngineClientError) as error:
        await client.orchestrate(REQUEST, on_text=lambda _text: None)
    assert error.value.code == "invalid_engine_stream"

"""채팅 길은 PC 일이 끝났을 때만 끝났다고 알린다. 실패, 확인 필요, 일하는 중은 저마다 다르게 끝난다."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from _support.pc_tool_lanes import ASK, HANG, LISTED, PAUSE, PcLanes, RUN, event, kinds, tool_call
from _support.turn_save import ANSWER, OWNER, body, post
from app import chat_routes, connector_tool_continuation, request_telemetry
from app.orchestration_bridge import B62OrchestrationError
from app.pc_dispatch_wait_window import PC_RESULT_WAITING_TEXT

ENGINE_DOWN = B62OrchestrationError("engine_unavailable", "오류", status_code=503)
SHOWN = "PC 작업을 하지 못했어요. 다시 시도해 주세요."


def run(monkeypatch, *, lane="chat", text=ASK, online=True, reachable=True, extra=None, **script):
    lanes = PcLanes(monkeypatch, **script)
    lanes.online, lanes.reachable = online, reachable
    _status, frames = asyncio.run(lanes.frames(lane, text, pc_run_id=RUN, **(extra or {})))
    return lanes, frames


def last(frames):
    return frames[-1][1]


def shown(frames):
    return "".join(value["delta"] for name, value in frames if name == "delta")


@pytest.mark.parametrize(("script", "state", "steps", "run_status"), [
    ({}, "complete", ["tool_started", "tool_completed", "answer_started"], "completed"),
    ({"script": ("못했어요", {"pc_outcome": "failed"})}, "failed", ["tool_started", "tool_failed"], "failed"),
    ({"script": ("막혔어요", {"pc_outcome": "forbidden"})}, "failed", ["tool_started", "tool_failed"], "failed"),
    ({"script": ("어느 폴더인가요?", {"pc_outcome": "needs_info"})}, "needs_confirmation",
     ["tool_started", "answer_started"], "waiting_approval"),
    ({"script": HANG, "wait": 0.02}, "in_progress", ["tool_started", "answer_started"], "pending"),
    ({"script": HANG, "wait": 0.02, "sends": False}, "in_progress", ["tool_started", "answer_started"], "pending"),
    # 엔진은 답을 줬지만 PC 명령이 아직 남아 있다.
    ({"arrives": False}, "in_progress", ["tool_started", "answer_started"], "pending"),
], ids=["done", "failed", "forbidden", "asks", "no-answer-yet", "not-sent-yet", "command-still-open"])
def test_each_ending_is_told_as_it_is(monkeypatch, script, state, steps, run_status):
    lanes, frames = run(monkeypatch, **script)
    done = last(frames)
    assert (frames[-1][0], done["turn_status"], kinds(frames)) == ("done", state, steps)
    assert (done.get("pc_pending") is True) is (state == "in_progress")
    assert done.get("run_id") == (RUN if state == "in_progress" else None)
    assert bool(done.get("error_code")) is (state == "failed")
    assert lanes.runs() == [("pc_files_query", run_status)]
    known = lanes.db.execute("SELECT id FROM conversations").fetchone()["id"]
    assert done["conversation_id"] == known
    if state == "in_progress":
        assert shown(frames) == PC_RESULT_WAITING_TEXT
        assert [role for role, *_rest in lanes.saved()[0]] == ["user"]


def test_one_counter_numbers_every_step(monkeypatch):
    _lanes, frames = run(monkeypatch, events=(event(delta_content="확인할게요. "), tool_call(), event(done=True)))
    numbers = [value["sequence"] for name, value in frames if name == "progress"]
    assert kinds(frames) == ["answer_started", "tool_started", "tool_completed"]
    assert numbers == [1, 2, 3]


def test_a_tool_called_after_some_text_is_still_run(monkeypatch):
    lanes, frames = run(monkeypatch, events=(event(delta_content="확인할게요. "), tool_call(), event(done=True)))
    assert len(lanes.bridge.started) == 1
    assert shown(frames) == "확인할게요. " + LISTED
    assert [content for _role, content, _status in lanes.saved()[0]] == [ASK, LISTED]


def test_a_tool_that_was_not_offered_is_not_run(monkeypatch):
    lanes, frames = run(monkeypatch, events=(tool_call("files_edit"),))
    assert "files_edit" not in lanes.model.offered[0]
    assert (lanes.waits, lanes.bridge.started) == ([], [])
    assert last(frames)["error"]["code"] == "chat_pc_tool_unsupported"
    assert lanes.saved()[0][0][1] == ASK


def test_an_answer_that_says_it_is_unfinished_is_not_told_as_finished(monkeypatch):
    _lanes, frames = run(monkeypatch, script=(LISTED + "\n[턴상태: 진행중]", {}), arrives=True)
    assert (last(frames)["turn_status"], shown(frames)) == ("in_progress", LISTED)


# ── 기다리는 시간과 늦게 온 결과 ─────────────────────────────────────────


def test_both_lanes_wait_for_the_same_time(monkeypatch):
    waits = []
    for lane in ("handover", "chat"):
        with pytest.MonkeyPatch.context() as patch:
            lanes, _frames = run(patch, lane=lane)
            waits += lanes.waits
    assert waits == [pytest.approx(52, abs=2)] * 2


def test_a_late_result_is_read_by_the_run_number(monkeypatch):
    lanes = PcLanes(monkeypatch, script=HANG, wait=0.02)

    async def scenario():
        _status, frames = await lanes.frames("chat", pc_run_id=RUN)
        before = await lanes.look_up(last(frames)["run_id"])
        assert await lanes.finish_late()
        assert not await lanes.finish_late()
        between = await lanes.look_up()
        assert between["status"] == "running" and "answer" not in between
        return before, await lanes.answer_late()

    before, after = asyncio.run(scenario())
    assert before["status"] == "pending" and "answer" not in before
    assert (after["status"], after["answer"]) == ("completed", LISTED)
    assert [content for _role, content, _status in lanes.saved()[0]] == [ASK, LISTED]


def test_a_late_failure_is_read_as_a_failure(monkeypatch):
    lanes = PcLanes(monkeypatch, script=HANG, wait=0.02)

    async def scenario():
        await lanes.frames("chat", pc_run_id=RUN)
        await lanes.finish_late(status="failed", content="실행하지 못했습니다.")
        return await lanes.answer_late(script=ENGINE_DOWN)

    found = asyncio.run(scenario())
    assert found["status"] == "failed" and "답은 만들지 못했어요" in found["answer"]


# ── 끊김, 꺼진 PC, 오류 ──────────────────────────────────────────────────


async def _leave(lanes, when):
    task = asyncio.ensure_future(post(lanes.chat_state(), "/api/chat/stream", body(text=ASK, pc_run_id=RUN)))
    await asyncio.wait_for(when.wait(), timeout=10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


def test_leaving_while_the_pc_works_does_not_say_it_ended(monkeypatch):
    lanes = PcLanes(monkeypatch, script=HANG)

    async def scenario():
        await _leave(lanes, lanes.bridge.reached)
        left = lanes.saved(), lanes.runs(), await lanes.look_up()
        await lanes.finish_late()
        return left, await lanes.answer_late()

    (saved, runs, waiting), after = asyncio.run(scenario())
    assert saved == [[("user", ASK, "complete")]]
    assert (runs, waiting["status"]) == ([("pc_files_query", "pending")], "pending")
    assert (after["status"], after["answer"]) == ("completed", LISTED)
    assert len(lanes.saved()) == 1


def test_leaving_before_the_work_is_recorded_keeps_the_question(monkeypatch):
    lanes = PcLanes(monkeypatch)
    reached = asyncio.Event()

    async def stuck(*_args, **_kwargs):
        reached.set()
        await asyncio.Event().wait()

    monkeypatch.setattr("app.chat_pc_drive.execute_chat_pc_drive_lane", stuck)
    asyncio.run(_leave(lanes, reached))
    ((question, answer),) = lanes.saved()
    assert (question[1], answer[2], lanes.runs()) == (ASK, "failed", [])


@pytest.mark.parametrize(("change", "started"), [({"reachable": False}, 0), ({"script": ENGINE_DOWN}, 1)],
                         ids=["pc-went-off", "engine-down"])
def test_an_error_keeps_the_question_once_and_names_the_conversation(monkeypatch, change, started):
    lanes, frames = run(monkeypatch, **change)
    assert (frames[-1][0], kinds(frames)) == ("error", ["tool_started", "tool_failed"])
    ((question, answer),) = lanes.saved()
    known = lanes.db.execute("SELECT id FROM conversations").fetchone()["id"]
    assert (question[1], last(frames)["conversation_id"]) == (ASK, known)
    assert "못" in answer[1] and len(lanes.bridge.started) == started


def test_a_pc_that_is_off_gets_no_work(monkeypatch):
    lanes, frames = run(monkeypatch, online=False)
    assert (lanes.model.offered, lanes.waits, shown(frames)) == ([[]], [], ANSWER)
    assert not {"tool_started", "tool_completed"} & set(kinds(frames))


def test_the_same_request_again_does_not_run_again(monkeypatch):
    lanes = PcLanes(monkeypatch, script=HANG, wait=0.02)

    async def scenario():
        first = (await lanes.frames("chat", pc_run_id=RUN))[1]
        return last(first), last((await lanes.frames("chat", pc_run_id=RUN))[1])

    first, again = asyncio.run(scenario())
    assert len(lanes.bridge.started) == 1
    assert again["error"]["code"] and again["conversation_id"] == first["conversation_id"]
    assert len(lanes.saved()) == 1


# ── 승인 멈춤 ────────────────────────────────────────────────────────────


def test_the_answer_after_an_approval_stays_in_the_same_conversation(monkeypatch):
    lanes = PcLanes(monkeypatch, script=(None, PAUSE))

    async def scenario():
        _status, frames = await lanes.frames("chat", pc_run_id=RUN)
        return frames, await lanes.decide()

    frames, (status, reply) = asyncio.run(scenario())
    assert (frames[-1][0], kinds(frames)) == ("orchestration_pause", ["tool_started"])
    assert last(frames)["orchestration"] == PAUSE
    assert (status, reply["conversation_id"], reply["answer"]) == (
        200, last(frames)["conversation_id"], LISTED)
    (turn,) = lanes.saved()
    assert turn[-1][:2] == ("assistant", LISTED)


def test_a_denied_approval_adds_no_answer(monkeypatch):
    lanes = PcLanes(monkeypatch, script=(None, PAUSE))

    async def scenario():
        await lanes.frames("chat", pc_run_id=RUN)
        return await lanes.decide("denied")

    status, reply = asyncio.run(scenario())
    assert (status, reply["answer"], reply["decision_status"]) == (200, None, "denied")
    assert [role for role, *_rest in lanes.saved()[0]] == ["user"]


@pytest.mark.parametrize("known", [None, "chat_" + "1" * 32])
def test_a_connector_pause_names_its_conversation(monkeypatch, known):
    async def persist(*_args, **_kwargs):
        return PAUSE

    monkeypatch.setattr(connector_tool_continuation, "pause_connector_tool_turn", persist)
    frame = asyncio.run(connector_tool_continuation.emit_paused_connector_tool_sse(
        SimpleNamespace(), uid=OWNER, tool_name="gmail_create_draft", tool={}, messages=[], skill=None,
        reference_context=None, conversation_id=known, latest_user=ASK, started_perf=0.0,
        timing=SimpleNamespace(set_outcome=lambda _value: None),
        public_sse=lambda event_name, value: (event_name, value)))
    assert frame == ("orchestration_pause", {
        "orchestration": PAUSE, **({"conversation_id": known} if known else {})})


# ── 턴 요약 ──────────────────────────────────────────────────────────────


@pytest.fixture
def summaries(monkeypatch):
    lines = []
    monkeypatch.setattr(request_telemetry, "default_emitter", lambda value: lines.append(value))
    return lambda: [line for line in lines if line.get("stage") == request_telemetry.TURN_STAGE]


@pytest.mark.parametrize(("change", "code"), [
    ({}, None), ({"online": False}, None), ({"reachable": False}, "stream_error"),
])
def test_one_summary_line_holds_numbers_only(monkeypatch, summaries, change, code):
    lanes, _frames = run(monkeypatch, extra={"device_id": "dev_" + "b" * 32}, **change)
    (line,) = summaries()
    assert (line.get("code"), line["metrics"]["history_turns"], line["metrics"]["tier"]) == (code, 1, "free")
    assert line["metrics"]["input_chars"] >= len(ASK)
    text = json.dumps(line, ensure_ascii=False)
    known = [row["id"] for row in lanes.db.execute("SELECT id FROM conversations")]
    for secret in (OWNER, RUN, "dev_" + "b" * 32, "device-1", ASK, LISTED, *known):
        assert secret not in text


def test_a_refusal_and_a_cut_turn_are_summarized_too(monkeypatch, summaries):
    lanes = PcLanes(monkeypatch, script=HANG)

    async def scenario():
        await _leave(lanes, lanes.bridge.reached)

        async def full(**_who):
            return SimpleNamespace(
                allowed=False, code="limit", user_message="한도", status_code=429, retry_after_seconds=7)

        lanes.gate.authorize = full
        await lanes.frames("chat")

    asyncio.run(scenario())
    assert [line.get("code") for line in summaries()] == ["stream_cancelled", "http_429"]


def test_the_chat_lane_uses_the_pc_tool_writer():
    from app import chat_pc_tool_turn
    import inspect

    assert "pc_tool_turn(" in inspect.getsource(chat_pc_tool_turn.chat_pc_tool_frames)
    assert "chat_pc_tool_frames(" in inspect.getsource(chat_routes._api_chat_stream_body)

"""승인한 뒤 이어 간 PC 일: 한 번만 하고, 질문을 다시 남기지 않고, 실행 기록을 닫는다."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from _support.lane_screen import talk
from _support.pc_tool_lanes import ASK, LISTED, PAUSE, PcLanes, RUN
from _support.turn_save import OWNER
from app import request_telemetry
from app.local_engine_transport import LocalEngineTransportError
from app.pc_resume import NO_ANSWER_TEXT
from padiem_ai_engine_client import PadiemAiEngineClientError

LANES = pytest.mark.parametrize("lane", ["handover", "chat"])
DOWN = PadiemAiEngineClientError("engine_http_error", "down", status=503)
SLOW = PadiemAiEngineClientError("upstream_timeout", "slow", retryable=True)
QUESTION = ("user", ASK, "complete")
WORKING = ("pending", "running")  # 화면이 결과를 더 기다리는 상태는 이 둘뿐이다


def answered(text=LISTED):
    return [[QUESTION, ("assistant", text, "complete")]]


def paused(monkeypatch, lane, after, **change):
    """멈춘 뒤 ``after(lanes)``를 한다."""
    lanes = PcLanes(monkeypatch, script=(None, PAUSE))
    for name, value in change.items():
        setattr(lanes.client, name, value)

    async def scenario():
        _status, frames = await lanes.frames(lane, pc_run_id=RUN)
        assert frames[-1][0] == "orchestration_pause"
        return await after(lanes)

    return lanes, asyncio.run(scenario())


def state(lanes):
    return lanes.db.execute("SELECT state FROM orchestration_continuations").fetchone()["state"]


def closed_as(lanes, status):
    return lanes.runs() == [("pc_files_query", status)]


async def listed(lanes, *, minutes_ago):
    """회원이 화면을 다시 열어 실행 기록을 읽는다. 질문은 ``minutes_ago``분 전의 것이다."""
    asked = (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat(timespec="milliseconds")
    lanes.db.execute("UPDATE claw_run_history SET created_at=?", (asked.replace("+00:00", "Z"),))
    return [run["status"] for run in await lanes.store.list_recent_claw_runs(OWNER)]


@LANES
def test_an_approval_adds_only_the_answer_and_closes_the_run(monkeypatch, lane):
    lanes, (status, reply) = paused(monkeypatch, lane, lambda lanes: lanes.decide())
    assert (status, reply["answer"], reply["turn_status"]) == (200, LISTED, "complete")
    assert lanes.saved() == answered()
    assert closed_as(lanes, "completed") and lanes.sent_commands() == 1


@LANES
def test_pressing_approve_again_after_the_answer_does_nothing(monkeypatch, lane):
    async def twice(lanes):
        return await lanes.decide(), await lanes.decide()

    lanes, ((first, _reply), (second, refused)) = paused(monkeypatch, lane, twice)
    assert (first, second, refused["error"]["code"]) == (200, 409, "continuation_not_available")
    assert (lanes.client.resumed, lanes.sent_commands(), lanes.saved()) == (["approved"], 1, answered())


@LANES
def test_two_approvals_at_the_same_moment_run_once(monkeypatch, lane):
    async def together(lanes):
        real, both = lanes.bridge._store.load_active, asyncio.Barrier(2)

        async def load(**asked):  # 둘 다 "아직 안 쓴 승인"을 읽은 다음에 나아간다
            found = await real(**asked)
            await both.wait()
            return found

        lanes.bridge._store.load_active = load
        return await asyncio.gather(lanes.decide(), lanes.decide())

    lanes, replies = paused(monkeypatch, lane, together)
    assert sorted(status for status, _reply in replies) == [200, 409]
    assert (lanes.client.resumed, lanes.sent_commands(), lanes.saved()) == (["approved"], 1, answered())
    assert closed_as(lanes, "completed")


@LANES
def test_leaving_after_the_approval_still_finishes_once(monkeypatch, lane):
    kept = []

    async def leave(lanes):
        lanes.client.gate = asyncio.Event()
        token = request_telemetry.install_export_scheduler(lambda work: kept.append(asyncio.ensure_future(work)))
        try:
            task = asyncio.ensure_future(lanes.decide())
            await asyncio.wait_for(lanes.client.reached.wait(), 10)
        finally:
            request_telemetry.reset_export_scheduler(token)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        again = await lanes.decide()
        lanes.client.gate.set()
        await asyncio.wait_for(asyncio.gather(*kept), 10)
        return again

    lanes, (status, _refused) = paused(monkeypatch, lane, leave)
    assert (status, len(kept)) == (409, 1)
    assert (lanes.client.resumed, lanes.sent_commands(), lanes.saved()) == (["approved"], 1, answered())
    assert closed_as(lanes, "completed")


@LANES
def test_a_denial_sends_nothing_and_closes_the_run(monkeypatch, lane):
    async def deny_then_approve(lanes):
        return await lanes.decide("denied"), await lanes.decide()

    lanes, ((status, reply), (again, _refused)) = paused(monkeypatch, lane, deny_then_approve)
    assert (status, reply["decision_status"], again) == (200, "denied", 409)
    assert (lanes.sent_commands(), lanes.saved(), state(lanes)) == (0, [[QUESTION]], "denied")
    assert closed_as(lanes, "cancelled")


@LANES
def test_a_cancel_closes_the_run(monkeypatch, lane):
    lanes, (status, _reply) = paused(monkeypatch, lane, lambda lanes: lanes.withdraw())
    assert (status, lanes.sent_commands(), lanes.saved()) == (200, 0, [[QUESTION]])
    assert closed_as(lanes, "cancelled")


@LANES
def test_an_approval_after_its_time_closes_the_run(monkeypatch, lane):
    async def late(lanes):
        lanes.db.execute("UPDATE orchestration_continuations SET expires_at='2020-01-01T00:00:00+00:00'")
        return await lanes.decide()

    lanes, (status, reply) = paused(monkeypatch, lane, late)
    assert (status, reply["error"]["code"]) == (409, "continuation_expired")
    assert (lanes.client.resumed, lanes.saved()) == ([], [[QUESTION]])
    assert closed_as(lanes, "timed_out")


@LANES
@pytest.mark.parametrize("error", [DOWN, LocalEngineTransportError("down")],
                         ids=["engine", "transport"])
def test_an_error_before_anything_was_sent_can_be_approved_again(monkeypatch, lane, error):
    async def twice(lanes):
        sends, lanes.client.on_approved = lanes.client.on_approved, None
        first = await lanes.decide()
        assert state(lanes) == "active" and closed_as(lanes, "waiting_approval")
        lanes.client.error, lanes.client.on_approved = None, sends
        return first, await lanes.decide()

    lanes, ((failed, _error), (status, reply)) = paused(monkeypatch, lane, twice, error=error)
    assert failed >= 500 and (status, reply["answer"]) == (200, LISTED)
    assert (lanes.sent_commands(), lanes.saved()) == (1, answered())
    assert closed_as(lanes, "completed")


@LANES
def test_an_error_after_a_command_was_sent_is_not_run_again(monkeypatch, lane):
    async def twice(lanes):
        return await lanes.decide(), await lanes.decide()

    lanes, ((status, reply), (again, _refused)) = paused(monkeypatch, lane, twice, error=DOWN)
    assert (status, reply["answer"], again) == (200, NO_ANSWER_TEXT, 409)
    assert (lanes.client.resumed, lanes.sent_commands()) == (["approved"], 1)
    assert [role for role, *_rest in lanes.saved()[0]].count("user") == 1
    assert closed_as(lanes, "completed")


@LANES
def test_a_timeout_waits_for_the_pc_and_takes_the_late_result(monkeypatch, lane):
    async def late(lanes):
        lanes.client.on_approved = lanes.send_to_pc
        first, again = await lanes.decide(), await lanes.decide()
        waiting, meanwhile = lanes.saved(), await lanes.look_up()
        await lanes.finish_late()
        lanes.db.execute("UPDATE oracle_mesh_dispatch SET expires_at='2026-01-01T00:00:00.000Z'")
        await lanes.look_up()  # 이 차례의 시간이 끝나 일이 닫힌다
        return first, again[0], waiting, meanwhile, await lanes.look_up()

    lanes, ((status, reply), again, waiting, meanwhile, found) = paused(monkeypatch, lane, late, error=SLOW)
    assert (status, reply["pc_pending"], reply["run_id"], again) == (200, True, RUN, 409)
    assert waiting == [[QUESTION]] and meanwhile["status"] in WORKING
    # 엔진의 답은 오지 않았다. PC의 원문을 답이라고 하지 않고, 어디까지 했는지만 말한다.
    assert (found["status"], lanes.sent_commands(), lanes.saved()) == ("failed", 1, [[QUESTION]])
    assert found["answer"].startswith("PC 파일 작업 1개는 마쳤지만")


@LANES
def test_an_open_command_is_never_called_done(monkeypatch, lane):
    async def open_command(lanes):
        lanes.client.on_approved = lanes.send_to_pc
        return await lanes.decide()

    lanes, (status, reply) = paused(monkeypatch, lane, open_command)
    assert (status, reply["pc_pending"], reply["turn_status"]) == (200, True, "in_progress")
    assert lanes.saved() == [[QUESTION]]


@LANES
def test_work_that_goes_on_after_the_approval_is_not_waiting_for_the_member(monkeypatch, lane):
    async def open_command(lanes):
        lanes.client.on_approved = lanes.send_to_pc
        before = await lanes.look_up()
        await lanes.decide()
        return before["status"], (await lanes.look_up())["status"], await listed(lanes, minutes_ago=12)

    lanes, (before, after, later) = paused(monkeypatch, lane, open_command, error=SLOW)
    assert before == "waiting_approval" and after in WORKING
    assert later[0] in WORKING, "an approved run never times out as an unanswered one"
    assert lanes.sent_commands() == 1


@LANES
def test_an_approval_still_valid_after_the_list_gave_up_ends_as_done(monkeypatch, lane):
    async def late(lanes):
        shown = await listed(lanes, minutes_ago=12)
        return shown, await lanes.decide(), await lanes.look_up()

    lanes, (shown, (status, reply), found) = paused(monkeypatch, lane, late)
    assert shown == ["timed_out"] and (status, reply["answer"]) == (200, LISTED)
    assert (found["status"], found["answer"], lanes.sent_commands()) == ("completed", LISTED, 1)
    assert lanes.saved() == answered() and closed_as(lanes, "completed")


@LANES
def test_a_failed_command_closes_the_run_as_failed(monkeypatch, lane):
    async def fails(lanes):
        async def send(run_id):
            await lanes.send_to_pc(run_id)
            await lanes.finish_late(run_id, status="failed", content="읽지 못했습니다.", ends_run=True)

        lanes.client.on_approved = send
        return await lanes.decide()

    lanes, (status, reply) = paused(monkeypatch, lane, fails)
    assert (status, reply["turn_status"]) == (200, "failed")
    assert [role for role, *_rest in lanes.saved()[0]].count("user") == 1
    assert closed_as(lanes, "failed")


@LANES
@pytest.mark.parametrize("answer", [None, "  "])
def test_an_empty_answer_still_closes_the_run(monkeypatch, lane, answer):
    lanes, (status, _reply) = paused(monkeypatch, lane, lambda lanes: lanes.decide(), answer=answer)
    assert status == 200 and len(lanes.saved()) == 1
    assert lanes.runs()[0][1] in {"completed", "failed"}


@LANES
def test_an_unreadable_answer_closes_the_run_and_is_not_run_again(monkeypatch, lane):
    async def twice(lanes):
        lanes.client._raw = lambda _last: {"events": "broken"}
        return await lanes.decide(), await lanes.decide()

    lanes, ((status, _reply), (again, _refused)) = paused(monkeypatch, lane, twice)
    assert (status, again, lanes.sent_commands()) == (200, 409, 1)
    assert closed_as(lanes, "completed")


@LANES
def test_a_second_pause_keeps_the_run_open_for_the_next_approval(monkeypatch, lane):
    async def two_pauses(lanes):
        async def working(run_id):  # 엔진이 PC 단계에 닿으면 기록은 일하는 중이 된다
            await lanes.store.update_claw_run_status(OWNER, run_id, "running")

        lanes.client.on_approved = working
        lanes.client.next_pause = {
            **PAUSE["approval_pause"], "continuation_id": "pause_2", "status": "paused",
            "requirement": "user_confirmation"}
        first = await lanes.decide()
        return first, lanes.saved(), lanes.runs()

    _lanes, ((status, reply), saved, runs) = paused(monkeypatch, lane, two_pauses)
    assert status == 200 and reply["orchestration"]["approval_pause"]["continuation_id"] == "pause_2"
    assert (saved, runs) == ([[QUESTION]], [("pc_files_query", "waiting_approval")])


@LANES
def test_a_decision_that_cannot_be_saved_can_be_pressed_again(monkeypatch, lane):
    async def broken_once(lanes):
        store = lanes.bridge._store
        real = store._run

        async def run(sql, *values):
            if "orchestration_decisions" in sql:
                raise RuntimeError("write failed")
            return await real(sql, *values)

        store._run = run
        with pytest.raises(RuntimeError):
            await lanes.decide()
        store._run = real
        return state(lanes), await lanes.decide()

    lanes, (left, (status, _reply)) = paused(monkeypatch, lane, broken_once)
    assert (left, status, lanes.client.resumed, lanes.sent_commands()) == ("active", 200, ["approved"], 1)


@LANES
@pytest.mark.parametrize("card", [
    "PC 명령 확인: 다음 명령을 실행할까요? 실행하려면 '네'라고 답해 주세요. `Remove-Item a`",
    "PC 세션 확인: `python`을 전달하려면 '네'라고 답해 주세요.",
    "`D:/a.txt`에 첨부를 저장할까요? 저장하려면 '네'라고 답해 주세요.",
], ids=["command", "session", "attachment"])
def test_yes_to_a_used_card_hands_over_no_pc_tool(monkeypatch, lane, card):
    lanes = PcLanes(monkeypatch)
    asyncio.run(lanes.frames(lane, messages=talk(ASK, card, "네"), pc_run_id=RUN))
    assert lanes.bridge.started == [] and lanes.sent_commands() == 0
    assert not any(name.startswith(("files_", "query_")) for turn in lanes.model.offered for name in turn)


@LANES
def test_yes_to_an_ordinary_pc_question_still_starts_work(monkeypatch, lane):
    lanes = PcLanes(monkeypatch)
    question = "바탕화면 파일 목록을 확인할까요?"

    async def scenario():
        return await lanes.frames(lane, messages=talk(ASK, question, "네"), pc_run_id=RUN)

    asyncio.run(scenario())
    assert len(lanes.bridge.started) == 1

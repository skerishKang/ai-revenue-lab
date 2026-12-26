"""끝 신호까지 온 답 뒤에 서버가 덧붙이려던 차례가 멈춰도, 회원은 그 답을 정상으로 받는다. 끊긴 답은 끊겼다고 알린다."""
from __future__ import annotations

import ast
import asyncio
from pathlib import Path

import pytest

from _support.answer_end_rig import ASK, MORE, REFUSED, STOP, WHOLE, Turn, shown
from app import chat_routes
from app.b14_client import ChatRuntimeError
from app.chat_stream_timing import ENDINGS, ChatStreamTiming, ended_in_error

QUESTION, ANSWER = ("user", ASK, "complete"), ("assistant", WHOLE, "complete")
NOT_OFFERED = "files_write"


def play(turn, scene):
    async def go():
        return await scene(turn)

    return asyncio.run(asyncio.wait_for(go(), timeout=30))


def asked(turn, **more):
    return play(turn, lambda one: one.ask(**more))


def test_an_answer_that_said_more_would_come_is_kept_when_nothing_came(monkeypatch):
    """모델은 끝 신호까지 보냈다. 이어 쓰려던 두 번째 부르기만 우리 쪽에서 멈췄다."""
    turn = Turn(monkeypatch, [WHOLE, MORE, STOP])
    frames = asked(turn)
    names = [name for name, _ in frames]
    assert names[-1] == "done" and "error" not in names and names.count("done") == 1
    done = frames[-1][1]
    assert done["turn_status"] == "in_progress" and "answer_incomplete" not in done and "auto_continuation_count" not in done
    assert WHOLE in shown(frames)
    assert turn.saved() == [[QUESTION, ANSWER]] and done["conversation_id"]
    assert (turn.gate.calls, len(turn.server.asked)) == (1, 1)
    assert turn.timing()["outcome"] == "completed" and turn.timing()["extra_round"] == "model_call_broke"
    assert "ended_by" not in turn.timing()
    (summary,) = turn.summaries
    assert summary["code"] is None and summary["metrics"]["extra_round"] == "model_call_broke"
    assert "메모" not in str(turn.lines) + str(summary["metrics"])


@pytest.mark.parametrize("rounds, extra", [
    ([[REFUSED]], "model_refused"), ([[STOP]], "model_refused"),
    ([[{"tool": NOT_OFFERED, "arguments": {"path": "a"}}, {"end": "tool_calls"}]], "tool_not_offered"),
], ids=["refused", "silent", "tool-not-offered"])
def test_any_way_the_extra_round_can_stop_leaves_the_whole_answer(monkeypatch, rounds, extra):
    """모델 서버까지 닿은 두 번째 차례가 글 없이 끝나도 같다. 건네지 않은 도구는 실행하지 않는다."""
    turn = Turn(monkeypatch, [WHOLE, MORE, STOP], *rounds)
    monkeypatch.setattr(chat_routes, "fire_auto_continuation", _reaching(chat_routes.fire_auto_continuation))
    frames = asked(turn)
    assert frames[-1][0] == "done" and "error" not in [name for name, _ in frames]
    assert turn.saved() == [[QUESTION, ANSWER]] and turn.gate.calls == 1 and len(turn.server.asked) == 2
    assert (turn.timing()["outcome"], turn.timing()["extra_round"]) == ("completed", extra)
    assert turn.db.execute("SELECT count(*) FROM oracle_mesh_dispatch").fetchone()[0] == 0


def _reaching(real):
    """두 번째 차례가 모델까지 가게 한다. 지금 붙이는 글은 우리 검사에서 돌아온다."""
    async def fire(request, parts, messages, **named):
        found = await real(request, parts, messages, **named)
        if found[2]:
            messages[-1] = {"role": "user", "content": messages[-1]["content"]}
        return found

    return fire


@pytest.mark.parametrize("where", ["policy", "unexpected"])
def test_a_stop_while_preparing_the_extra_round_leaves_the_whole_answer(monkeypatch, where):
    turn = Turn(monkeypatch, [WHOLE, MORE, STOP])
    real, times = chat_routes._api_chat_stream_dispatch_prepare, []

    async def prepare(*args, **named):
        times.append(1)
        if len(times) == 2:
            raise ChatRuntimeError(403, "model_policy_denied", "x") if where == "policy" else RuntimeError("x")
        return await real(*args, **named)

    monkeypatch.setattr(chat_routes, "_api_chat_stream_dispatch_prepare", prepare)
    frames = asked(turn)
    assert frames[-1][0] == "done" and turn.saved() == [[QUESTION, ANSWER]]
    assert turn.timing()["extra_round"] == ("model_refused" if where == "policy" else "unexpected")


@pytest.mark.parametrize("ending", ["pc_work_failed", "unexpected"])
def test_pc_work_started_in_an_extra_round_is_never_hidden_when_it_fails(monkeypatch, ending):
    """건넨 도구로 PC 일을 시작했으면 그 실패는 회원이 알아야 한다. 앞의 답으로 덮지 않는다."""
    from app import chat_pc_drive, chat_pc_tool_turn

    async def fell_out(call, **_named):
        call.close()
        raise RuntimeError("x")
        yield

    async def broken(*_args, **_named):
        raise chat_pc_drive.ChatPCDriveError("chat_pc_files_unavailable", "PC 파일 도구를 현재 사용할 수 없습니다.")

    turn = Turn(monkeypatch, [WHOLE, MORE, STOP], [{"tool": "query_drives", "arguments": {}}, {"end": "tool_calls"}])
    monkeypatch.setattr(chat_pc_drive, "execute_chat_pc_drive_lane", broken)
    if ending == "unexpected":
        monkeypatch.setattr(chat_pc_tool_turn, "chat_pc_tool_frames", fell_out)
    monkeypatch.setattr(chat_routes, "fire_auto_continuation", _reaching(chat_routes.fire_auto_continuation))
    frames = asked(turn)
    assert frames[-1][0] == "error" and turn.timing()["ended_by"] == ending
    assert "extra_round" not in turn.timing()


def test_an_extra_round_that_works_is_added_to_the_answer(monkeypatch):
    turn = Turn(monkeypatch, [WHOLE, MORE, STOP], ["덧붙인 글입니다.", STOP])
    monkeypatch.setattr(chat_routes, "fire_auto_continuation", _reaching(chat_routes.fire_auto_continuation))
    frames = asked(turn)
    assert frames[-1][1]["auto_continuation_count"] == 1 and "extra_round" not in turn.timing()
    assert turn.saved() == [[QUESTION, ("assistant", WHOLE + "\n\n덧붙인 글입니다.", "complete")]] and turn.gate.calls == 1


# (모델이 보낸 차례들, 화면 오류 코드, 기록에 남는 갈래, 저장된 답의 상태)
CUT = {
    "no-end-mark": ([[WHOLE]], "malformed_upstream", "model_stopped", "partial"),
    "tool-not-offered": ([[WHOLE, {"tool": NOT_OFFERED, "arguments": {}}, {"end": "tool_calls"}]],
                         "chat_pc_tool_unsupported", "tool_not_offered", "partial"),
    "refused": ([[REFUSED]], "provider_server_error", "model_refused", "failed"),
    "silent": ([[STOP]], "malformed_upstream", "model_refused", "failed"),
    "extra-round-cut": ([[WHOLE, MORE, STOP], ["덧붙이다 "]], "malformed_upstream", "model_stopped", "partial"),
}


@pytest.mark.parametrize("name", CUT)
def test_a_turn_that_really_stopped_is_told_and_named(monkeypatch, name):
    rounds, code, ending, status = CUT[name]
    turn = Turn(monkeypatch, *rounds)
    if len(rounds) == 2:
        monkeypatch.setattr(chat_routes, "fire_auto_continuation", _reaching(chat_routes.fire_auto_continuation))
    frames = asked(turn)
    assert frames[-1][0] == "error" and frames[-1][1]["error"]["code"] == code
    assert [row[2] for row in turn.saved()[0]] == ["complete", status]
    assert (turn.timing()["outcome"], turn.timing()["ended_by"]) == ("error", ending)
    (summary,) = turn.summaries
    assert summary["code"] == "stream_error" and summary["metrics"]["ended_by"] == ending and turn.gate.calls == 1


def test_a_length_cut_answer_is_never_called_whole(monkeypatch):
    turn = Turn(monkeypatch, [WHOLE, MORE, {"end": "length"}])
    frames = asked(turn)
    assert frames[-1][0] == "error" and turn.saved()[0][1][2] == "partial"


def test_the_saved_answer_reads_as_a_finished_one_and_the_next_question_goes_on(monkeypatch):
    turn = Turn(monkeypatch, [WHOLE, MORE, STOP], ["다음 답입니다.", STOP])

    async def scene(one):
        conversation = (await one.ask())[-1][1]["conversation_id"]
        store = await one.store.get_conversation(chat_routes.current_user_id(None), conversation, product_scope="b62-chat")
        from app.chat_failed_turn import annotate_failed_messages, continuation_capable

        opened = annotate_failed_messages(store, continuable=continuation_capable(one.store))["messages"]
        await one.ask("그럼 다음 질문", conversation)
        return opened

    opened = play(turn, scene)
    assert opened == [{"role": "user", "content": ASK}, {"role": "assistant", "content": WHOLE}]
    assert [row[1] for row in turn.saved()[0]] == [ASK, WHOLE, "그럼 다음 질문", "다음 답입니다."] and turn.gate.calls == 2


def test_every_error_ending_has_one_closed_word():
    """오류로 끝내는 자리는 모두 정해진 말을 함께 적는다. 말은 자리마다 하나다."""
    app = Path(chat_routes.__file__).parent
    used = []
    for path in app.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "ended_in_error":
                used += [part.value for part in ast.walk(node.args[1]) if isinstance(part, ast.Constant)]
    assert set(used) == ENDINGS
    clock = ChatStreamTiming()
    ended_in_error(clock, "지어낸 말: C:/a.txt")
    assert "a.txt" not in clock.line() and clock.endings() == {}
    ended_in_error(clock, "unexpected")
    assert clock.line().endswith("outcome=error ended_by=unexpected")

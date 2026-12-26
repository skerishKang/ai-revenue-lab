"""끝 신호까지 온 답은 정상으로 끝나고, 끊긴 답은 끊겼다고 알린다. 서버가 스스로 한 번 더 이어 쓰는 일은 없다."""
from __future__ import annotations

import ast
import asyncio
from pathlib import Path

import pytest

from _support.answer_end_rig import ASK, MORE, REFUSED, STOP, WHOLE, Turn, shown
from app import chat_routes
from app.chat_stream_timing import ENDINGS, ChatStreamTiming, ended_in_error

QUESTION, ANSWER = ("user", ASK, "complete"), ("assistant", WHOLE, "complete")
NOT_OFFERED = "files_write"


def play(turn, scene):
    async def go():
        return await scene(turn)

    return asyncio.run(asyncio.wait_for(go(), timeout=30))


def asked(turn, **more):
    return play(turn, lambda one: one.ask(**more))


def test_an_answer_that_says_more_will_come_ends_as_it_came(monkeypatch):
    """"진행 중"이라고 적힌 답도 그대로 끝난다. 모델을 다시 부르지 않는다."""
    turn = Turn(monkeypatch, [WHOLE, MORE, STOP])
    frames = asked(turn)
    names = [name for name, _ in frames]
    assert names[-1] == "done" and "error" not in names and "continuation" not in names
    done = frames[-1][1]
    assert done["turn_status"] == "in_progress" and "answer_incomplete" not in done and "auto_continuation_count" not in done
    assert shown(frames) == WHOLE + MORE
    assert turn.saved() == [[QUESTION, ANSWER]] and done["conversation_id"]
    assert (turn.gate.calls, len(turn.server.asked)) == (1, 1)
    assert turn.timing()["outcome"] == "completed" and "ended_by" not in turn.timing()
    (summary,) = turn.summaries
    assert summary["code"] is None and "메모" not in str(turn.lines) + str(summary["metrics"])


# (모델이 보낸 차례들, 화면 오류 코드, 기록에 남는 갈래, 저장된 답의 상태)
CUT = {
    "no-end-mark": ([[WHOLE]], "malformed_upstream", "model_stopped", "partial"),
    "tool-not-offered": ([[WHOLE, {"tool": NOT_OFFERED, "arguments": {}}, {"end": "tool_calls"}]],
                         "chat_pc_tool_unsupported", "tool_not_offered", "partial"),
    "refused": ([[REFUSED]], "provider_server_error", "model_refused", "failed"),
    "silent": ([[STOP]], "malformed_upstream", "model_refused", "failed"),
}


@pytest.mark.parametrize("name", CUT)
def test_a_turn_that_really_stopped_is_told_and_named(monkeypatch, name):
    rounds, code, ending, status = CUT[name]
    turn = Turn(monkeypatch, *rounds)
    frames = asked(turn)
    assert frames[-1][0] == "error" and frames[-1][1]["error"]["code"] == code
    assert [row[2] for row in turn.saved()[0]] == ["complete", status]
    assert (turn.timing()["outcome"], turn.timing()["ended_by"]) == ("error", ending)
    (summary,) = turn.summaries
    assert summary["code"] == "stream_error" and summary["metrics"]["ended_by"] == ending and turn.gate.calls == 1


@pytest.mark.parametrize("more", [[], [MORE]], ids=["plain", "in-progress"])
def test_a_length_cut_answer_offers_to_go_on(monkeypatch, more):
    """길이로 끊긴 답은 오류가 아니라 "이어서 받기"로 끝난다. "진행 중"이라고 적혀 있어도 같다."""
    turn = Turn(monkeypatch, [WHOLE, *more, {"end": "length"}])
    frames = asked(turn)
    name, done = frames[-1]
    assert name == "done" and "error" not in [one for one, _ in frames]
    assert done["answer_incomplete"] is True and done["continuable"] is True and done["turn_status"] == "incomplete"
    assert turn.saved()[0][1][2] == "partial" and len(turn.server.asked) == 1
    assert turn.timing()["outcome"] == "completed"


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

"""PC 요청과 확인 응답에서만 도구를 요구한다."""
import asyncio

import pytest

from _support.pc_tool_lanes import PcLanes


@pytest.mark.parametrize("history,text,choice", [
    ([("user", "PC에 notes.txt 저장해줘"), ("assistant", "`notes.txt` 파일을 저장할까요?")],
     "네", "required"),
    ([("user", "안녕"), ("assistant", "안녕하세요. 무엇을 도와드릴까요?")], "네", "auto"),
    ([], "파일 형식 차이를 설명해 줘", "auto"),
    ([], "PC에 메모.txt 저장해줘", "required"),
])
def test_only_a_yes_to_a_pc_question_or_a_clear_pc_turn_requires_a_tool(
        monkeypatch, history, text, choice):
    sent: list[dict] = []
    messages = [{"role": role, "content": content} for role, content in [*history, ("user", text)]]
    pc = PcLanes(monkeypatch)
    original = pc.model.stream_text_auto

    async def record(messages, **options):
        sent.append(options)
        async for event in original(messages, **options):
            yield event

    monkeypatch.setattr(pc.model, "stream_text_auto", record)
    status, _ = asyncio.run(pc.frames("chat", messages=messages, tier="plus"))
    assert status == 200
    assert [call.get("tool_choice", "auto") for call in sent] == [choice]

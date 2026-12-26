"""첨부 자체를 거절하는 길과 확인 답을 모델로 보내는 길의 차이를 고정한다."""
import asyncio

import pytest
from _support.attachment_pc_compare import CHAT, FILE, MODEL, QUESTION, STREAM, observe
from _support.pc_attachment_save import CONVERSATION, OWNER

ASK = "`바탕화면/a.txt`에 첨부를 저장할까요? 저장하려면 '네'라고 답해 주세요."
SAVED = "PC에 저장하고 다시 읽어 확인했어요: C:/Users/owner/Desktop/a.txt (5바이트)."


def exchange(question, answer):
    return [("user", question, "complete"), ("assistant", answer, "complete")]


# 같은 빈 대화로 시작한다. 전송은 조각 한 번과 최종 쓰기 한 번을 구분한다.
EMPTY = {
    "http": 200, "error": None, "error_code": None, "turn": None,
    "answer": None, "conversation": CONVERSATION, "history": [[]], "links": [],
    "waiting": 0, "commands": 0, "writes": [], "model": 0, "usage": 0,
}
LINKED = [(FILE, OWNER, CONVERSATION)]
ASKED = {
    **EMPTY, "answer": ASK, "turn": "needs_confirmation", "waiting": 1,
    "history": [exchange(QUESTION, ASK)], "links": LINKED,
}
DIRECT = {
    **EMPTY, "answer": SAVED, "turn": "complete", "commands": 2, "writes": ["a.txt"],
    "history": [exchange(QUESTION, SAVED)], "links": LINKED,
}
CONFIRMED = {
    **DIRECT, "usage": 1, "history": [exchange(QUESTION, ASK) + exchange("네", SAVED)],
}
STREAM_REJECTS_ATTACHMENT = {
    **EMPTY, "http": 422, "error": "streaming_unsupported", "conversation": None,
}
CHAT_LEAVES_CARD_WAITING = {
    **ASKED, "answer": MODEL, "turn": None, "model": 1, "usage": 1,
    "history": [exchange(QUESTION, ASK) + exchange("네", MODEL)],
}
YES_WITHOUT_CARD = {
    **EMPTY, "answer": MODEL, "model": 1, "usage": 1, "history": [exchange("네", MODEL)],
}


@pytest.mark.parametrize("first,second,expected", [
    pytest.param(CHAT, None, [DIRECT], id="chat-direct-save"),
    pytest.param(STREAM, None, [STREAM_REJECTS_ATTACHMENT], id="stream-rejects-attachment"),
    pytest.param(CHAT, CHAT, [ASKED, CHAT_LEAVES_CARD_WAITING], id="chat-leaves-card-waiting"),
    pytest.param(CHAT, STREAM, [ASKED, CONFIRMED], id="stream-consumes-same-card"),
    pytest.param(STREAM, STREAM, [STREAM_REJECTS_ATTACHMENT, YES_WITHOUT_CARD], id="stream-no-card"),
    pytest.param(STREAM, CHAT, [STREAM_REJECTS_ATTACHMENT, YES_WITHOUT_CARD], id="chat-no-card"),
])
def test_pc_attachment(monkeypatch, first, second, expected):
    turns = observe(monkeypatch, first, second, confirm=second is not None)
    found = asyncio.run(asyncio.wait_for(turns, timeout=15))
    for actual, wanted in zip(found, expected, strict=True):
        assert actual == wanted

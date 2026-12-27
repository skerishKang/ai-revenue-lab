"""붙인 파일에 대한 다음 질문은 그 파일로 바로 답한다. 웹과 PC는 시킨 때와 모델이 고른 때에만 간다."""
from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest

from _support.attachment_followup import CHAT, STREAM, ask, first, three_pages, upload, world
from _support.turn_save import ANSWER, OWNER, QUESTION
from app import chat_routes
from app.auto_grounding import AutoGroundingService
from app.chat_attachment_followup import FILE_NOTE
from app.chat_pc_drive import pc_tools_for_turn
from app.evidence import Evidence
from app.history_constants import PRODUCT_SCOPE_CHAT

DEADLINE = "아까 그 파일에 적힌 기한이 언제야?"
WORD = "아까 붙인 파일에 적힌 확인 낱말이 뭐였지?"
PRICE = "아까 그 파일에 적힌 가격이 얼마야?"
CHECK = "그 파일 내용이 맞는지 웹에서 찾아 줘"
SAVE = "그 파일을 내 PC에 저장해 줘"


@pytest.fixture
def turn(world, monkeypatch):
    """웹 검색과 PC 도구가 켜진 채팅. 검색어, 모델에 건넨 도구, 고르기를 적어 둔다."""
    seen = SimpleNamespace(searches=[], tools=[], choices=[], answer=ANSWER, world=world)

    async def search(query, **_kwargs):
        seen.searches.append(query)
        return [Evidence(id="ev_1", title="바깥 자료", url="https://example.com/a", snippet="바깥 글", provider="test",
                         retrieved_at="2000-01-01T00:00:00Z", source_type="search")]

    async def pc_tools(_request, *, uid, model_id, user_text=None):
        return pc_tools_for_turn(user_text)

    def capture(messages, kwargs):
        seen.tools.append([tool.name for tool in kwargs.get("tools") or ()])
        seen.choices.append(kwargs.get("tool_choice"))
        world.model.contexts.append(kwargs.get("additional_system_context") or "")
        world.model.turns.append([seen.answer, "done"])

    provider = SimpleNamespace(search=search, fetch=None)
    world.app.state.auto_grounding = AutoGroundingService(provider)
    world.app.state.grounded_chat = chat_routes.GroundedChatService(world.model, provider)
    monkeypatch.setattr(world.model, "capture", capture)
    monkeypatch.setattr(chat_routes, "_chat_pc_tools_for_turn", pc_tools)
    return seen


async def with_files(turn, kind):
    marker = uuid4().hex
    files = {
        "text": [(marker.encode(), "메모.txt", "text/plain")],
        "pdf": [(three_pages(marker), "안내.pdf", "application/pdf")],
        "several": [(three_pages(uuid4().hex), "안내.pdf", "application/pdf"),
                    (marker.encode(), "메모.txt", "text/plain"), (b"a,b", "표.csv", "text/csv")],
    }[kind]
    cid = await first(turn.world, *[await upload(turn.world, *item) for item in files])
    turn.searches.clear()
    return cid, marker


async def no_file(turn):
    return await turn.world.store.append_exchange(OWNER, None, QUESTION, ANSWER, product_scope=PRODUCT_SCOPE_CHAT)


def answered_from_file(turn, marker, calls):
    context = turn.world.model.contexts[-1]
    assert marker in context and context.count(FILE_NOTE) == 1
    assert turn.world.model.calls == calls + 1


@pytest.mark.parametrize("path", [CHAT, STREAM])
@pytest.mark.parametrize("kind", ["text", "pdf", "several"])
async def test_a_question_about_the_file_is_not_searched(turn, path, kind):
    cid, marker = await with_files(turn, kind)
    calls = turn.world.model.calls
    result = await ask(turn.world, path, cid, DEADLINE)
    assert turn.searches == []
    assert "evidence" not in result and "tool" not in result
    answered_from_file(turn, marker, calls)


@pytest.mark.parametrize("kind", ["text", "pdf", "several"])
async def test_a_question_about_the_file_is_not_forced_to_the_pc(turn, kind):
    cid, marker = await with_files(turn, kind)
    calls = turn.world.model.calls
    await ask(turn.world, STREAM, cid, WORD)
    assert turn.choices[-1] == "auto"
    assert turn.tools[-1] == [tool.name for tool in pc_tools_for_turn(WORD)]
    answered_from_file(turn, marker, calls)


async def test_the_question_sent_with_the_file_is_not_searched(turn):
    ref = await upload(turn.world, b"note", "메모.txt")
    result = await ask(turn.world, CHAT, text="이 파일에 적힌 기한이 언제야?", attachments=[ref])
    assert turn.searches == [] and "evidence" not in result
    assert turn.world.model.contexts[-1].count(FILE_NOTE) == 1 and turn.world.model.calls == 1


@pytest.mark.parametrize("path", [CHAT, STREAM])
@pytest.mark.parametrize(("answer", "shown"), [("파일에는 3만원입니다.", False), ("지금은 4만원입니다 [1].", True)])
async def test_web_sources_show_only_when_the_answer_used_them(turn, path, answer, shown):
    cid, marker = await with_files(turn, "text")
    calls = turn.world.model.calls
    turn.answer = answer
    result = await ask(turn.world, path, cid, PRICE)
    assert len(turn.searches) == 1
    assert ("evidence" in result, "tool" in result) == (shown, shown)
    stored = turn.world.db.execute(
        "SELECT sources FROM messages WHERE role='assistant' ORDER BY rowid DESC LIMIT 1").fetchone()[0]
    assert ("example.com" in str(stored)) is shown
    # 작업 길은 찾기 전에 검색어를 다듬느라 전부터 한 번 더 부른다.
    answered_from_file(turn, marker, calls + (path == CHAT))


@pytest.mark.parametrize("path", [CHAT, STREAM])
async def test_asking_for_the_web_still_searches(turn, path):
    cid, marker = await with_files(turn, "text")
    turn.answer = "맞습니다 [1]."
    result = await ask(turn.world, path, cid, CHECK)
    assert turn.searches[0].startswith(CHECK) and result["evidence"]
    assert marker in turn.world.model.contexts[-1] and "바깥 글" in turn.world.model.contexts[-1]


@pytest.mark.parametrize("path", [CHAT, STREAM])
@pytest.mark.parametrize("question", [DEADLINE, WORD])
async def test_the_search_button_is_untouched(turn, path, question):
    cid, _ = await with_files(turn, "text")
    result = await ask(turn.world, path, cid, question, web_search=True)
    assert turn.searches and result["evidence"]


async def test_asking_for_the_pc_still_presses_the_tool(turn):
    cid, marker = await with_files(turn, "text")
    await ask(turn.world, STREAM, cid, SAVE)
    assert turn.choices[-1] == "required" and "files_write" in turn.tools[-1]
    assert marker in turn.world.model.contexts[-1]


@pytest.mark.parametrize("path", [CHAT, STREAM])
async def test_without_a_file_nothing_changes(turn, path):
    cid = await no_file(turn)
    result = await ask(turn.world, path, cid, DEADLINE)
    assert len(turn.searches) == 1 and result["evidence"]
    if path == STREAM:
        await ask(turn.world, path, cid, WORD)
        assert turn.choices[-1] == "required"
    assert all(FILE_NOTE not in context for context in turn.world.model.contexts)


async def test_a_file_whose_text_is_gone_does_not_count(turn):
    cid, marker = await with_files(turn, "text")
    for path in list(turn.world.bucket.root.rglob("*")):
        if path.is_file() and path.read_bytes() == marker.encode():
            path.unlink()
    result = await ask(turn.world, STREAM, cid, DEADLINE)
    assert len(turn.searches) == 1 and result["evidence"]
    await ask(turn.world, STREAM, cid, WORD)
    assert turn.choices[-1] == "required"
    assert FILE_NOTE not in turn.world.model.contexts[-1]


async def test_the_note_never_pushes_the_file_out(turn, monkeypatch):
    from app import documents

    cid, marker = await with_files(turn, "text")
    await ask(turn.world, STREAM, cid, QUESTION)
    full = len(turn.world.model.contexts[-1].encode())
    monkeypatch.setattr(documents, "MAX_ATTACHMENTS_CONTEXT_TOTAL_BYTES", full - len(FILE_NOTE.encode()))
    await ask(turn.world, STREAM, cid, DEADLINE)
    assert marker in turn.world.model.contexts[-1] and FILE_NOTE not in turn.world.model.contexts[-1]
    assert turn.searches == []

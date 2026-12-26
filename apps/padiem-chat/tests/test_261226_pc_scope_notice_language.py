"""PC 작업 범위 안내는 한국어로 저장되고, 회원 언어로 보인다. 옛 대화도 같다."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from _support.pc_choice_rig import DESK, Member
from _support.pc_listing import DONE, PLACE, PLAIN, page
from _support.pc_owner_crosscheck import verified_4139_owner  # noqa: F401
from app import chat_pc_drive, conversation_routes
from app.history_constants import PC_SCOPE_NOTICE_LABELS
from app.pc_scope_notice_language import ENGLISH_NOTICES, shown_notice, with_shown_notices

pytestmark = pytest.mark.no_model
KOREAN = PC_SCOPE_NOTICE_LABELS["files_list"]
ENGLISH = "Listing names only. File contents are not read."


def asking(language, **more):
    return SimpleNamespace(headers={"accept-language": language}, **more)


def test_every_notice_has_its_own_english():
    assert set(ENGLISH_NOTICES) == set(PC_SCOPE_NOTICE_LABELS)
    assert len(set(ENGLISH_NOTICES.values())) == len(ENGLISH_NOTICES)
    for scope, korean in PC_SCOPE_NOTICE_LABELS.items():
        assert shown_notice(asking("en-US"), korean) == ENGLISH_NOTICES[scope]
        assert shown_notice(asking("ko-KR"), korean) == korean
    assert shown_notice(asking("en"), "다른 글") == "다른 글"


def test_only_the_notice_itself_is_changed_in_a_loaded_conversation():
    rows = [{"role": "user", "content": KOREAN}, {"role": "assistant", "content": KOREAN},
            {"role": "assistant", "content": KOREAN + " 그리고 파일은 두 개입니다."}, {"role": "assistant", "content": "답", "status": "failed"}]
    talk = {"id": "chat_x", "messages": rows}
    shown = with_shown_notices(asking("en"), talk)
    assert [row["content"] for row in shown["messages"]] == [KOREAN, ENGLISH, rows[2]["content"], "답"]
    assert shown["messages"][3] == rows[3] and rows[1]["content"] == KOREAN
    assert with_shown_notices(asking("ko"), talk) == talk


@pytest.mark.parametrize("choice", [PLACE, PLAIN], ids=["model", "server"])
def test_the_live_turn_and_the_reopened_conversation_follow_the_member(monkeypatch, tmp_path, choice):
    member = Member(monkeypatch, tmp_path, names={DESK: "DESK-01"}, on=[DESK], steps=[DONE] * 2)
    member.model.choice, member.results = ("files_list", choice), {"list": page()}
    monkeypatch.setattr(conversation_routes, "current_user_id", chat_pc_drive.current_user_id)
    monkeypatch.setattr(conversation_routes, "auth_ready", lambda _request: True)

    async def go():
        seen = {}
        async with member.running():
            for language in ("en-US,en;q=0.9", "ko-KR"):
                _answer, last = await member.say("내 PC의 D드라이브 목록 보여줘", language=language)
                seen[language[:2]] = last["scope_notice"]
        cid = last["conversation_id"]
        for language in ("en", "ko"):
            opened = await conversation_routes.api_conversation_detail(asking(
                language, app=member.app, method="GET", path_params={"conversation_id": cid}, state=SimpleNamespace(), query_params={}))
            seen["opened " + language] = [row["content"] for row in json.loads(opened.body)["conversation"]["messages"]]
        return seen

    seen = asyncio.run(asyncio.wait_for(go(), timeout=120))
    assert (seen["en"], seen["ko"]) == (ENGLISH, KOREAN)
    assert ENGLISH in seen["opened en"] and KOREAN not in seen["opened en"]
    assert KOREAN in seen["opened ko"] and ENGLISH not in seen["opened ko"]
    stored = [row["content"] for row in member.db.execute("SELECT content FROM messages WHERE id LIKE '%\\_scope' ESCAPE '\\'")]
    assert len(stored) == 2 and all(text.startswith(KOREAN + "\n<!--pc_scope:") for text in stored)

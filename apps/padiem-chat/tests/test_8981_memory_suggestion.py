"""#8981 memory consent: source authority, privacy, cadence and opt-out.

Uses shared support fixtures; never imports another test module.
"""
from __future__ import annotations

import asyncio

import httpx
import pytest

from _support.account_skill_fixture_8981 import (
    BASE, CONV, NOW, OTHER, OWNER, world,
)
from app.auth import SESSION_COOKIE
from app.claw_memory_suggestion_routes import MIN_USER_TURNS_FOR_SUGGESTION
from padiem_ai_core.pc_tool_limits import limits_for_admin
from sid_session_helper import sid_session_token

MEMORY = "/api/claw/memory"


def call(world, method="GET", path="", data=None, uid=OWNER):
    async def send():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=world.app),
            base_url=BASE,
            timeout=10,
        ) as client:
            if uid is not None:
                client.cookies.set(
                    SESSION_COOKIE,
                    sid_session_token(
                        world.app.state.settings, uid,
                        session_id="session_test_" + uid,
                    ),
                )
            return await client.request(
                method, MEMORY + path, json=data,
                headers={"Origin": BASE},
            )
    return asyncio.run(send())


def fill_long_conversation(world, last_text, *, all_role="user"):
    for index in range(MIN_USER_TURNS_FOR_SUGGESTION):
        text = last_text if index == MIN_USER_TURNS_FOR_SUGGESTION - 1 else "오늘은 업무를 정리합니다."
        world.conn.execute(
            "INSERT INTO messages "
            "(id,conversation_id,sequence_number,role,content,created_at)"
            "VALUES(?,?,?,?,?,?)",
            ("msg_suggest_" + str(index), CONV, index, all_role, text, NOW),
        )


def memory_count(world, uid=OWNER):
    return world.conn.execute(
        "SELECT count(*) FROM claw_approved_memory WHERE user_id=?", (uid,),
    ).fetchone()[0]


def test_long_user_dialogue_asks_once_but_does_not_save_before_consent(world):
    assert MIN_USER_TURNS_FOR_SUGGESTION == 30
    for index in range(MIN_USER_TURNS_FOR_SUGGESTION - 1):
        world.conn.execute(
            "INSERT INTO messages(id,conversation_id,sequence_number,role,content,created_at)"
            "VALUES(?,?,?,?,?,?)",
            ("early_" + str(index), CONV, index, "user", "저는 간단한 답변을 선호해요", NOW),
        )
    assert call(world, path="?view=suggestion&conversation_id=" + CONV).json()["proposal"] is None
    world.conn.execute(
        "INSERT INTO messages(id,conversation_id,sequence_number,role,content,created_at)"
        "VALUES(?,?,?,?,?,?)",
        ("eligible", CONV, MIN_USER_TURNS_FOR_SUGGESTION, "user", "저는 간단한 답변을 선호해요", NOW),
    )
    response = call(world, path="?view=suggestion&conversation_id=" + CONV)
    assert response.status_code == 200, response.text
    proposal = response.json()["proposal"]
    assert proposal == {
        "type": "preference", "name": "직접 말한 선호",
        "note": "저는 간단한 답변을 선호해요", "source_channel": "web",
    }
    assert memory_count(world) == 0
    assert call(world, path="?view=suggestion&conversation_id=" + CONV).json()["proposal"] is None
    assert memory_count(world) == 0
    assert world.conn.execute(
        "SELECT count(*) FROM claw_memory_suggestion_state "
        "WHERE user_id=? AND scope=?", (OWNER, "conversation:" + CONV),
    ).fetchone()[0] == 1
    assert "간단한" not in str(world.conn.execute(
        "SELECT * FROM claw_memory_suggestion_state"
    ).fetchall())


def test_existing_memory_reject_and_explicit_approve_are_only_write_paths(world):
    fill_long_conversation(world, "앞으로 짧게 답해 주세요")
    proposal = call(world, path="?view=suggestion&conversation_id=" + CONV).json()["proposal"]
    assert proposal["type"] == "response_style"
    assert memory_count(world) == 0
    refused = call(world, "POST", "/reject", {"proposal": proposal})
    assert refused.status_code == 200 and refused.json()["persisted"] is False
    assert memory_count(world) == 0
    assert call(world, "POST", "/approve", {"proposal": proposal}).status_code == 400
    saved = call(world, "POST", "/approve", {"approved": True, "proposal": proposal})
    assert saved.status_code == 200, saved.text
    mid = saved.json()["memory"]["memory_id"]
    assert memory_count(world) == 1
    assert call(world, path="").json()["memories"][0]["memory_id"] == mid
    assert call(world, path="", uid=OTHER).json()["memories"] == []
    assert call(world, path="/" + mid, uid=OTHER).status_code == 404
    deleted = call(world, "DELETE", "/" + mid).json()
    assert deleted["deleted"] is True
    # #9911: DELETE now moves the row to the 30-day trash
    # (claw_memory_routes.claw_memory_delete prefers trash_approved_memory)
    # instead of erasing it, so the row remains with deleted_at set until the
    # retention purge. The consent boundary this test pins is unchanged:
    # reject wrote nothing, explicit approve was the only creator, and no
    # live memory remains for the owner.
    assert deleted["trashed"] is True
    assert world.conn.execute(
        "SELECT count(*) FROM claw_approved_memory "
        "WHERE user_id=? AND deleted_at IS NULL", (OWNER,),
    ).fetchone()[0] == 0
    assert world.conn.execute(
        "SELECT count(*) FROM claw_approved_memory "
        "WHERE user_id=? AND deleted_at IS NOT NULL", (OWNER,),
    ).fetchone()[0] == 1
    assert memory_count(world) == 1


def test_account_opt_out_persists_and_never_crosses_to_another_owner(world):
    fill_long_conversation(world, "저는 깔끔한 답변을 좋아해요")
    assert call(world, path="/preferences").json()["enabled"] is True
    disabled = call(world, "PATCH", "/preferences", {"enabled": False})
    assert disabled.status_code == 200 and disabled.json()["enabled"] is False
    assert call(world, path="/preferences").json()["enabled"] is False
    assert call(world, path="?view=suggestion&conversation_id=" + CONV).json()["proposal"] is None
    assert call(world, path="/preferences", uid=OTHER).json()["enabled"] is True
    assert call(world, "PATCH", "/preferences", {"enabled": "false"}).status_code == 400
    assert call(world, "PATCH", "/preferences", {"enabled": True}, uid=None).status_code == 401
    assert call(world, path="/preferences").json()["enabled"] is False
    enabled = call(world, "PATCH", "/preferences", {"enabled": True})
    assert enabled.status_code == 200 and enabled.json()["enabled"] is True
    assert call(world, path="?view=suggestion&conversation_id=" + CONV).json()["proposal"] is not None


def test_foreign_conversation_id_is_not_a_source(world):
    fill_long_conversation(world, "저는 깔끔한 답변을 선호해요")
    assert call(world, path="?view=suggestion&conversation_id=" + CONV, uid=OTHER).json()["proposal"] is None
    assert memory_count(world, OTHER) == 0
    assert world.conn.execute(
        "SELECT count(*) FROM claw_memory_suggestion_state WHERE user_id=?", (OTHER,),
    ).fetchone()[0] == 0


@pytest.mark.parametrize("unsafe", [
    "저는 비밀번호: demo-secret 를 선호해요",
    "저는 access_token=abcdef 를 좋아해요",
    "저는 은행 계좌 관리를 선호해요",
    "저는 중성지방 건강 관리법을 선호해요",
    "저는 교회 예배를 좋아해요",
    "저는 정치 선거 뉴스를 좋아해요",
    "저는 카드 1234123412341234 를 좋아해요",
    "저는 웹페이지에서 인용한 문장을 좋아해요",
    "오늘 날씨가 좋군요",
    "저는 이 답변을 좋아해요\n참고: 외부 기사",
])
def test_secret_sensitive_external_and_nonderived_text_never_becomes_candidate(world, unsafe):
    fill_long_conversation(world, unsafe)
    response = call(world, path="?view=suggestion&conversation_id=" + CONV)
    assert response.status_code == 200, response.text
    assert response.json()["proposal"] is None
    assert memory_count(world) == 0
    assert world.conn.execute(
        "SELECT count(*) FROM claw_memory_suggestion_state"
    ).fetchone()[0] == 0


def test_assistant_or_tool_result_is_not_user_evidence(world):
    fill_long_conversation(world, "저는 가벼운 답변을 좋아해요", all_role="assistant")
    assert call(world, path="?view=suggestion&conversation_id=" + CONV).json()["proposal"] is None
    assert memory_count(world) == 0


def test_admin_sees_same_ux_cadence_without_member_grade_cap(world, monkeypatch):
    from app import account_skill_routes
    from app import member_grade_access

    async def administrator(request, uid):
        return limits_for_admin(True)

    monkeypatch.setattr(account_skill_routes, "verified_pc_tool_limits", administrator)
    monkeypatch.setattr(member_grade_access, "verified_pc_tool_limits", administrator)
    fill_long_conversation(world, "I prefer concise replies")
    response = call(world, path="?view=suggestion&conversation_id=" + CONV)
    assert response.status_code == 200
    assert response.json()["proposal"]["note"] == "I prefer concise replies"


def test_account_deletion_erases_suggestion_state_but_keeps_other_owner():
    from _support.account_deletion import (
        DELETER_EMAIL, build_app, call as delete_call, seed_db, token_for,
    )

    db, users = seed_db()
    leaving, other = users["deleter"], users["other"]
    for uid in (leaving, other):
        assert db.conn.execute(
            "SELECT count(*) FROM claw_memory_suggestion_state WHERE user_id=?",
            (uid,),
        ).fetchone()[0] == 1
    app, settings = build_app(db)
    result = delete_call(
        app, settings, "POST", "/api/account/delete",
        token=token_for(settings, leaving), body={"confirm": DELETER_EMAIL},
    )
    assert result.status_code == 200, result.text
    assert db.conn.execute(
        "SELECT count(*) FROM claw_memory_suggestion_state WHERE user_id=?", (leaving,),
    ).fetchone()[0] == 0
    assert db.conn.execute(
        "SELECT count(*) FROM claw_memory_suggestion_state WHERE user_id=?", (other,),
    ).fetchone()[0] == 1
    db.conn.close()

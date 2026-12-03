"""#9097: the connector read's text as model context follows the caller's grade row."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from padiem_ai_core.tier_limits import ADMIN_LIMITS, MEMBER_LIMITS

import app.member_grade_access as grade_access
from app.connector_result_context import cut_connector_result, connector_result_context_chars
from app.connector_tool_continuation import _compose_resumed_connector_answer

LONG = "가" * 30_000
CUT_MARK = " …(잘림)"


def test_the_grade_rows_carry_the_connector_cut():
    assert MEMBER_LIMITS.connector_result_context_chars == 24_000
    assert ADMIN_LIMITS.connector_result_context_chars is None


def test_a_cut_keeps_short_text_and_marks_a_long_one():
    assert cut_connector_result("abc", 3) == "abc"
    assert cut_connector_result("abcd", 3) == "abc" + CUT_MARK
    assert cut_connector_result("abcd", None) == "abcd"


@pytest.fixture
def grade(monkeypatch):
    monkeypatch.setattr(grade_access, "_PC_TOOL_LIMITS_CACHE", {})

    def decide(answer):
        async def is_admin(request, user_id):
            if isinstance(answer, Exception):
                raise answer
            return answer
        monkeypatch.setattr(grade_access, "is_model_admin", is_admin)

    return decide


async def test_an_administrator_has_no_connector_cut(grade):
    grade(True)
    limit = await connector_result_context_chars(object(), "usr_admin_9097")
    assert limit is None
    assert cut_connector_result(LONG, limit) == LONG


async def test_a_member_keeps_the_24000_character_cut(grade):
    grade(False)
    limit = await connector_result_context_chars(object(), "usr_member_9097")
    assert limit == 24_000
    assert cut_connector_result(LONG, limit) == LONG[:24_000] + CUT_MARK


async def test_an_unreadable_grade_is_the_member_row_never_the_admin_row(grade):
    grade(RuntimeError("authority unavailable"))
    assert await connector_result_context_chars(object(), "usr_unknown_9097") == 24_000


class _Events:
    def __init__(self, sink):
        self._sink = sink

    def __aiter__(self):
        return self._events()

    async def _events(self):
        yield SimpleNamespace(delta_content="ok", done=True)


class _FakeB14:
    def __init__(self):
        self.context = None

    def stream_text_auto(self, messages, *, skill=None, additional_system_context=""):
        self.context = additional_system_context
        return _Events(self)


async def _model_context_for(grade_answer, grade, uid):
    grade(grade_answer)
    b14 = _FakeB14()
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(b14_client=b14)))
    await _compose_resumed_connector_answer(
        request,
        tool_name="gmail_search",
        tool_output={"rows": LONG},
        saved_request={"messages": [{"role": "user", "content": "찾아 줘"}]},
        fallback_user_text="찾아 줘",
        uid=uid,
    )
    return b14.context


async def test_the_resumed_answer_sends_an_administrator_the_whole_result(grade):
    context = await _model_context_for(True, grade, "usr_admin_9097")
    assert json.dumps({"rows": LONG}, ensure_ascii=False) in context
    assert CUT_MARK not in context


async def test_the_resumed_answer_cuts_a_member_result_at_24000(grade):
    context = await _model_context_for(False, grade, "usr_member_9097")
    whole = json.dumps({"rows": LONG}, ensure_ascii=False)
    assert context.count(CUT_MARK) == 1
    assert whole[:24_000] + CUT_MARK in context

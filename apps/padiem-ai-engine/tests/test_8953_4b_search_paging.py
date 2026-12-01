"""#8953 4B — 검색 쪽 나눔(cursor·page_size)의 엔진 경계 시험.

엔진은 PC가 돌려준 쪽 상태를 닫힌 칸으로만 받아들인다. 진행 중 쪽은 다음
커서를 주고, 끝난 쪽·옛 응답은 커서 없이 기존 모양을 그대로 유지한다.
"""
from __future__ import annotations

import json

import pytest

from app import claw_pc_query_step_driver as driver
from app.claw_pc_query_step_driver import ToolHandlerError

CURSOR = "a" * 32


def _output(**fields) -> str:
    base = {
        "ok": True, "entries": [], "count": 0, "engine": "list", "office": "none",
        "truncated": False, "scan_truncated": False, "has_more": False,
        "status": "completed", "truncation_reason": "none",
        "continuation_allowed": False,
    }
    base.update(fields)
    return json.dumps(base, ensure_ascii=False)


def _refused(code: str, call):
    with pytest.raises(ToolHandlerError) as caught:
        call()
    assert caught.value.code == code


def test_plain_search_arguments_keep_their_old_meaning():
    assert driver._pc_search_query({"query": "보고"}) == ("보고", "", None, None)


def test_paging_arguments_pass_through_when_well_formed():
    assert driver._pc_search_query(
        {"query": "보고", "path": "C:/work", "cursor": CURSOR, "page_size": 20},
    ) == ("보고", "C:/work", CURSOR, 20)


@pytest.mark.parametrize("extra", [
    {"cursor": "XYZ"},
    {"cursor": "a" * 31},
    {"cursor": "A" * 32},
    {"cursor": 7},
    {"page_size": True},
    {"page_size": 0},
    {"page_size": 51},
    {"page_size": "10"},
    {"job_id": "dsp_" + "b" * 32},
])
def test_malformed_paging_arguments_are_refused_before_the_pc(extra):
    _refused("pc_search_arguments_invalid",
             lambda: driver._pc_search_query({"query": "보고", **extra}))


def test_a_running_page_offers_its_next_cursor():
    result = driver._pc_search_projection(
        _output(status="running", truncation_reason="page_full", has_more=True,
                continuation_allowed=True, next_cursor=CURSOR),
        query="보고", mode="name",
    )
    assert result["has_more"] is True
    assert result["status"] == "running"
    assert result["continuation_allowed"] is True
    assert result["next_cursor"] == CURSOR


def test_a_finished_page_offers_no_cursor():
    result = driver._pc_search_projection(
        _output(), query="보고", mode="name",
    )
    assert result["status"] == "completed"
    assert result["continuation_allowed"] is False
    assert "next_cursor" not in result


def test_a_cut_search_with_more_rows_reports_has_more_without_continuation():
    result = driver._pc_search_projection(
        _output(status="truncated", truncation_reason="session_time_limit",
                truncated=True, has_more=True),
        query="보고", mode="name",
    )
    assert result["has_more"] is True
    assert "next_cursor" not in result


def test_an_old_pc_answer_without_paging_keeps_the_old_has_more():
    legacy = json.dumps({
        "ok": True, "entries": [], "count": 0, "engine": "list", "office": "none",
        "truncated": True, "scan_truncated": False,
    })
    result = driver._pc_search_projection(legacy, query="보고", mode="name")
    assert result["has_more"] is True
    assert "status" not in result


@pytest.mark.parametrize("fields", [
    {"status": "running", "truncation_reason": "page_full", "has_more": True,
     "continuation_allowed": True, "next_cursor": None},
    {"status": "completed", "truncation_reason": "none", "has_more": False,
     "continuation_allowed": False, "next_cursor": CURSOR},
    {"status": "paused", "truncation_reason": "none", "has_more": False,
     "continuation_allowed": False},
    {"status": "completed", "truncation_reason": "unknown_reason", "has_more": False,
     "continuation_allowed": False},
    {"status": "running", "truncation_reason": "page_full", "has_more": "yes",
     "continuation_allowed": True, "next_cursor": CURSOR},
])
def test_a_page_with_an_open_shape_is_refused(fields):
    _refused("pc_search_output_invalid",
             lambda: driver._pc_search_projection(
                 _output(**fields), query="보고", mode="name"))

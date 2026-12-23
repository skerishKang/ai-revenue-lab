"""실행 결과 요약 합병 (#7790 R6 세 번째 구역).

`app/history.py`에서 위치만 옮긴 요약 합병과 상한이다. 동작·응답 형식·DB 쿼리
결과는 변하지 않으며, 기존 경로는 `app/history.py`가 이 이름들을 다시 내보낸다.
"""
from __future__ import annotations

from typing import Any

from .history_constants import CONNECTOR_RUN_TITLE_PREFIX

MAX_RUN_RESULT_SUMMARY_CHARS = 200  # tier-limit-keep: 3 실행 목록에 보이는 요약 한 줄, 전체 답은 따로 저장

#: The titles of a run whose text went with its permanently deleted conversation
#: (``purged_conversation_text``). A connector run keeps the fixed words in front
#: of its title, because they are what lets the end of its command be recorded.
_CLEARED_TITLES = ("", CONNECTOR_RUN_TITLE_PREFIX)

#: The same two titles with one more space: the PC queue has not yet emptied what it
#: keeps about this run (``purged_conversation_pc_records``). The space goes when it has.
PC_RECORDS_LEFT = " "
_PENDING_TITLES = tuple(title + PC_RECORDS_LEFT for title in _CLEARED_TITLES)

#: The same test in SQL, for the writers that must not store text in such a run again.
RUN_TEXT_CLEARED = "(" + " OR ".join(
    f"title='{title}'" for title in (*_CLEARED_TITLES, *_PENDING_TITLES)) + ")"
PC_RECORDS_PENDING = "(" + " OR ".join(f"title='{title}'" for title in _PENDING_TITLES) + ")"


def is_listed_run(row: dict[str, Any]) -> bool:
    """A cleared run has nothing left to show, so it is listed only while it still works."""

    return row.get("title") not in (*_CLEARED_TITLES, *_PENDING_TITLES) or row.get("status") in (
        "pending", "running", "waiting_approval")


def _merge_run_result_summaries(stored: object, addition: str) -> str:
    """#5015 — the run's aggregate summary over its commands' own summaries.

    The aggregate keeps the order the commands finished in, never repeats one
    summary, and stays inside the run summary bound. A failure is never
    dropped: the caller stores the failing command's own summary, and this
    merge keeps it in the aggregate.
    """

    parts: list[str] = []
    if isinstance(stored, str) and stored:
        parts = [part for part in stored.split("; ") if part]
    if addition and addition not in parts:
        parts.append(addition)
    return "; ".join(parts)[:MAX_RUN_RESULT_SUMMARY_CHARS]

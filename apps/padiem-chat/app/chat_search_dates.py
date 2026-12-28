"""Resolve relative Korean dates against one server clock sample for answer guidance."""
from __future__ import annotations

from datetime import datetime, timezone

from padiem_ai_core.dispatch_preinstruction import ASIA_SEOUL, server_wall_clock


def local_today(now: datetime | None = None):
    moment = now or server_wall_clock()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(ASIA_SEOUL).date()


def resolved_search_dates(question: str, *, now: datetime | None = None) -> tuple[str, ...]:
    """Return KST date labels for the question's own relative date words."""
    if not isinstance(question, str) or not question.strip():
        return ()
    from .native_calendar_when import days_in

    _said, days = days_in(question, local_today(now))
    labels: list[str] = []
    for day in days:
        label = (day.start.isoformat() if day.start == day.end
                 else f"{day.start.isoformat()}~{day.end.isoformat()}")
        if label not in labels:
            labels.append(label)
    return tuple(labels)


def search_date_note(labels: tuple[str, ...]) -> str | None:
    if not labels:
        return None
    dates = ", ".join(labels)
    return (
        f"[검색 날짜] 질문이 가리키는 날짜는 한국 시간 기준 {dates}입니다. "
        "답에 이 날짜와 출처를 밝히세요. "
        "검색 근거마다 언제 나온 내용인지 확인하고, 다른 날짜의 내용을 이 날짜의 것처럼 말하지 마세요. "
        "이 날짜의 내용이 근거에 없으면 찾지 못했다고 말하고, "
        "근거에 있는 가장 가까운 내용을 그 날짜와 함께 알려 주세요."
    )


def with_date_note(context: str | None, note: str | None) -> str | None:
    if not note:
        return context
    return f"{context}\n\n{note}" if context else note


__all__ = [
    "local_today",
    "resolved_search_dates",
    "search_date_note",
    "with_date_note",
]

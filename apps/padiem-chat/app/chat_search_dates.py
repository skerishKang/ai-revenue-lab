"""Resolve relative Korean dates in a search query against one server clock sample."""
from __future__ import annotations

from datetime import datetime, timezone

from padiem_ai_core.dispatch_preinstruction import ASIA_SEOUL, server_wall_clock
from padiem_ai_core.web_runtime import MAX_QUERY_CHARS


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


def dated_search_query(question: str, *, now: datetime | None = None) -> tuple[str, tuple[str, ...]]:
    """Keep the user's original words and append the resolved date labels."""
    labels = resolved_search_dates(question, now=now)
    if not labels:
        return question, ()
    dated = f"{question} {' '.join(labels)}"
    if len(dated) > MAX_QUERY_CHARS:
        return question, labels
    return dated, labels


def search_date_note(labels: tuple[str, ...]) -> str | None:
    if not labels:
        return None
    dates = ", ".join(labels)
    return (
        f"[검색 날짜] 질문의 상대 날짜는 한국 시간 기준 {dates}입니다. "
        f"답에는 예보 날짜({dates})와 출처를 밝히세요. "
        f"검색 근거에 {dates}의 예보가 없으면 해당 날짜의 날씨를 지어내지 말고 "
        "근거에 그 날짜의 예보가 없다고 말하세요."
    )


def with_date_note(context: str | None, note: str | None) -> str | None:
    if not note:
        return context
    return f"{context}\n\n{note}" if context else note


__all__ = [
    "dated_search_query",
    "local_today",
    "resolved_search_dates",
    "search_date_note",
    "with_date_note",
]

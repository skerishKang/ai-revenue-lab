"""휴지통 한 쪽 읽기의 위치: (삭제 시각, id).

모든 휴지통 저장소, 각 `?trashed=1` 목록, `GET /api/trash` 가 같은 cursor 를 쓴다.
모양은 계정 스킬 휴지통이 먼저 쓰던 ``encode_project_cursor(deleted_at, id)`` 그대로이고,
정렬은 늘 ``deleted_at DESC, id DESC`` 이다. 같은 시각에 지운 것은 id 로 순서가
정해지므로 쪽 경계에서 빠지거나 겹치는 행이 없다. 쪽 크기는 각 저장소가 이미 쓰던
상한을 그대로 따른다 — 이 모듈은 크기를 정하지 않는다.
"""
from __future__ import annotations

from typing import Any, Callable

from .history_project_cursor import (
    ProjectCursorError,
    decode_project_cursor,
    encode_project_cursor,
)

TrashCursorError = ProjectCursorError


def trash_cursor(deleted_at: Any, item_id: Any) -> str:
    """이 행 바로 뒤(더 오래된 쪽)부터 읽게 하는 cursor."""
    return encode_project_cursor(str(deleted_at), str(item_id))


def trash_after(cursor: str | None) -> tuple[str, str] | None:
    """cursor 를 (삭제 시각, id) 로. 없으면 None, 잘못되면 ``TrashCursorError``."""
    if cursor is None or cursor == "":
        return None
    return decode_project_cursor(cursor)


def trash_after_sql(
    cursor: str | None, *, deleted: str = "deleted_at", key: str = "id",
) -> tuple[str, tuple[str, ...]]:
    """cursor 뒤만 남기는 WHERE 조각과 그 값. cursor 가 없으면 빈 조각."""
    after = trash_after(cursor)
    if after is None:
        return "", ()
    return (
        f" AND ({deleted}<? OR ({deleted}=? AND {key}<?))",
        (after[0], after[0], after[1]),
    )


def _row_position(row: Any) -> tuple[Any, Any]:
    return row["deleted_at"], row["id"]


def trash_page(
    rows: list[Any], size: int,
    position: Callable[[Any], tuple[Any, Any]] = _row_position,
) -> tuple[list[Any], str | None]:
    """한 쪽보다 하나 더 읽은 행을 (이 쪽, 다음 cursor 또는 None) 으로 나눈다."""
    page = list(rows[:size])
    if len(rows) > size and page:
        return page, trash_cursor(*position(page[-1]))
    return page, None

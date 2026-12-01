"""최근 대화 목록의 한 페이지: 위치(커서)와 외부 AI 작업 구분.

최근 대화는 첫 화면에서 한 번에 다 받지 않고 한 페이지(기본 20개)씩 받는다. 정렬은 고정된
목록과 같은 "고정한 대화 먼저, 그 안에서 최근 수정 순"이고, 같은 시각은 id 내림차순으로
끊어 페이지 경계에서 같은 행이 두 번 오거나 빠지지 않게 한다. 위치는 프로젝트 목록의
커서와 같은 모양의 불러 쓸 수 없는 문자열이며, 계정 조건은 위치와 상관없이 늘 쿼리에 붙는다.

외부 AI(MCP 커넥터)가 PC 도구를 부를 때 생기는 대화는 제목이 고정된 문구로 시작한다.
그 대화는 "대화"가 아니라 작업 기록이라 목록의 일반 대화와 따로 센다: ``kind=chat``은
그것들을 빼고, ``kind=tool``은 그것들만, ``kind=all``은 둘 다 돌려준다. 기록은 지우지 않는다.
"""
from __future__ import annotations

import base64
import binascii
import json
from typing import Any

#: 첫 화면이 받는 한 페이지의 개수와, 한 요청이 받을 수 있는 상한.
CONVERSATION_PAGE_DEFAULT = 20  # tier-limit-keep: 3 첫 화면 한 페이지(소유자 결정 2026-12-02)
CONVERSATION_PAGE_MAX = 50  # tier-limit-keep: 3 한 요청의 페이지 상한(응답 크기)
#: 커서 문자열 길이 상한. 이 상점이 발급한 커서는 훨씬 짧다.
CONVERSATION_CURSOR_MAX_CHARS = 512  # tier-limit-keep: 2 프로젝트 커서와 같은 길이 검사

#: 위치 안의 시각·id·개수 길이 상한. 이 상점이 발급한 값은 훨씬 짧고, 프로젝트 커서와 같은 검사다.
CURSOR_TIME_MAX_CHARS = 64  # tier-limit-keep: 2 프로젝트 커서와 같은 시각 길이 검사
CURSOR_ID_MAX_CHARS = 128  # tier-limit-keep: 2 프로젝트 커서와 같은 id 길이 검사
CURSOR_RETURNED_MAX = 1_000_000  # tier-limit-keep: 2 발급하지 않은 큰 개수를 거르는 검사

#: 외부 AI 작업 묶음이 있는지만 알면 되므로 한 줄이면 된다.
TOOL_PEEK_ROWS = 1  # tier-limit-keep: 4 묶음 줄을 보일지 정하는 데 한 행이면 충분하다

CONVERSATION_KINDS = ("chat", "tool", "all")

#: 커넥터가 만드는 대화 제목의 고정된 시작 문구(#7365 이후 한 곳). 제목이 이 문구로
#: 시작하면 외부 AI 작업이다. 사람이 제목을 이렇게 바꿔도 묶음 안에 보일 뿐 사라지지 않는다.
TOOL_CONVERSATION_PREFIXES = ("외부 AI 도구 요청", "외부 AI PC 작업")


class ConversationCursorError(ValueError):
    """이 상점이 발급하지 않은 대화 목록 위치. 호출자는 400으로만 옮긴다."""


def is_tool_conversation_title(title: Any) -> bool:
    return isinstance(title, str) and title.startswith(TOOL_CONVERSATION_PREFIXES)


def kind_clause(kind: str) -> tuple[str, list[str]]:
    """제목 시작 문구로 일반 대화와 외부 AI 작업을 가르는 SQL 조각과 묶음 값."""

    if kind == "all":
        return "", []
    tests = " OR ".join(f"substr(title, 1, {len(prefix)}) = ?" for prefix in TOOL_CONVERSATION_PREFIXES)
    values = list(TOOL_CONVERSATION_PREFIXES)
    return (f" AND ({tests})" if kind == "tool" else f" AND NOT ({tests})"), values


def encode_conversation_cursor(pinned: bool, updated_at: str, conversation_id: str, returned: int) -> str:
    raw = json.dumps(
        {"p": 1 if pinned else 0, "u": updated_at, "i": conversation_id, "n": returned},
        separators=(",", ":"), sort_keys=True,
    ).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_conversation_cursor(cursor: Any) -> tuple[int, str, str, int]:
    """커서를 (고정 여부, 수정 시각, id, 지금까지 돌려준 개수)로 되돌린다."""

    if not isinstance(cursor, str) or not cursor or len(cursor) > CONVERSATION_CURSOR_MAX_CHARS:
        raise ConversationCursorError("invalid conversation cursor")
    padding = "=" * (-len(cursor) % 4)
    try:
        payload = json.loads(base64.urlsafe_b64decode((cursor + padding).encode("ascii")).decode("utf-8"))
    except (UnicodeError, binascii.Error, ValueError):
        raise ConversationCursorError("invalid conversation cursor") from None
    if not isinstance(payload, dict) or set(payload) != {"p", "u", "i", "n"}:
        raise ConversationCursorError("invalid conversation cursor")
    pinned, updated_at, conversation_id, returned = (payload[key] for key in ("p", "u", "i", "n"))
    if (pinned not in (0, 1) or type(pinned) is not int
            or not isinstance(updated_at, str) or not updated_at or len(updated_at) > CURSOR_TIME_MAX_CHARS
            or not isinstance(conversation_id, str) or not conversation_id
            or len(conversation_id) > CURSOR_ID_MAX_CHARS
            or type(returned) is not int or not 0 <= returned <= CURSOR_RETURNED_MAX):
        raise ConversationCursorError("invalid conversation cursor")
    return pinned, updated_at, conversation_id, returned


def conversation_public(row: dict[str, Any]) -> dict[str, Any]:
    """목록 한 줄. 고정 열이 없는 예전 데이터베이스는 모두 고정하지 않은 것으로 낸다."""

    return {
        "id": str(row.get("id", "")), "title": str(row.get("title", "")),
        "project_id": str(row.get("project_id")) if row.get("project_id") is not None else None,
        "created_at": str(row.get("created_at", "")), "updated_at": str(row.get("updated_at", "")),
        "pinned": row.get("pinned") is not None and bool(row.get("pinned")),
    }


__all__ = [
    "CONVERSATION_CURSOR_MAX_CHARS", "CONVERSATION_KINDS", "CONVERSATION_PAGE_DEFAULT",
    "CONVERSATION_PAGE_MAX", "ConversationCursorError", "TOOL_CONVERSATION_PREFIXES",
    "TOOL_PEEK_ROWS",
    "conversation_public", "decode_conversation_cursor", "encode_conversation_cursor",
    "is_tool_conversation_title", "kind_clause",
]

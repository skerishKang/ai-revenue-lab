"""대화 검색 보조 (#7790 R6 두 번째 구역).

`app/history.py`에서 위치만 옮긴 질의 정규화·발췌와 검색 상한이다. 동작·응답
형식·DB 쿼리 결과는 변하지 않으며, 기존 경로는 `app/history.py`가 이 이름들을
다시 내보낸다.
"""
from __future__ import annotations

from padiem_ai_core.tier_limits import MEMBER_LIMITS

# #4471 conversation search bounds: query text, result rows, and how many
# message rows a single search may scan. These cap cost; they never truncate
# a stored conversation.
MAX_CONVERSATION_SEARCH_QUERY_CHARS = MEMBER_LIMITS.chat_search_query_chars
MAX_CONVERSATION_SEARCH_RESULTS = MEMBER_LIMITS.chat_search_results
MAX_CONVERSATION_SEARCH_SCAN_ROWS = MEMBER_LIMITS.chat_search_scan_rows
MAX_CONVERSATION_SEARCH_SNIPPET_CHARS = MEMBER_LIMITS.chat_search_snippet_chars


def _normalize_search_query(query: object, limit: int | None = MAX_CONVERSATION_SEARCH_QUERY_CHARS) -> str:
    """Trim, collapse whitespace and apply the verified row's query bound."""
    if not isinstance(query, str):
        return ""
    collapsed = " ".join(query.split())
    return collapsed if limit is None else collapsed[:limit]


def _search_snippet(
    hit: object, query: object, limit: int | None = MAX_CONVERSATION_SEARCH_SNIPPET_CHARS,
) -> str:
    """Excerpt around the first literal match, or the full hit for an unbounded row."""
    if not isinstance(hit, str) or not hit:
        return ""
    literal = _normalize_search_query(query, limit)
    if limit is None:
        return hit.replace("\n", " ")
    index = hit.casefold().find(literal.casefold()) if literal else -1
    if index < 0:
        index = 0
    start = max(0, index - limit // 3)
    end = min(len(hit), start + limit)
    excerpt = hit[start:end].replace("\n", " ")
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(hit) else ""
    return prefix + excerpt + suffix

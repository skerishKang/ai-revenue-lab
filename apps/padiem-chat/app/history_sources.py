"""답변 출처의 저장 모양 (#9824 후속).

실시간 답에만 실리던 검증된 출처를 메시지에 함께 저장해, 저장된
대화를 다시 열 때도 같은 출처 목록을 보이게 한다. 저장은 표시용
출처만 남긴다: http(s) 주소·제목·가져온 시각만 허용하고, 잘못된
항목은 버리며, 칸이 없는 DB에서는 턴 저장을 막지 않는다.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

MAX_ASSISTANT_SOURCES = 10  # tier-limit-keep: 3 저장 출처 표시 개수(받는 쪽 한계)
MAX_ASSISTANT_SOURCE_URL_CHARS = 2048  # tier-limit-keep: 3 저장 출처 주소 길이(받는 쪽 한계)
MAX_ASSISTANT_SOURCE_TITLE_CHARS = 200  # tier-limit-keep: 3 저장 출처 제목 길이(받는 쪽 한계)
MAX_ASSISTANT_SOURCE_RETRIEVED_CHARS = 64  # tier-limit-keep: 3 저장 출처 시각 길이(받는 쪽 한계)


def normalize_assistant_sources(raw: object) -> list[dict[str, str]] | None:
    """표시 가능한 출처 항목만 남긴다. 남는 것이 없으면 None."""
    if not isinstance(raw, (list, tuple)) or not raw:
        return None
    projected: list[dict[str, str]] = []
    for item in raw[:MAX_ASSISTANT_SOURCES]:
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        if not isinstance(url, str):
            continue
        url = url.strip()
        if not (url.startswith("https://") or url.startswith("http://")):
            continue
        title = item.get("title")
        retrieved_at = item.get("retrieved_at")
        projected.append({
            "url": url[:MAX_ASSISTANT_SOURCE_URL_CHARS],
            "title": title.strip()[:MAX_ASSISTANT_SOURCE_TITLE_CHARS] if isinstance(title, str) else "",
            "retrieved_at": retrieved_at.strip()[:MAX_ASSISTANT_SOURCE_RETRIEVED_CHARS] if isinstance(retrieved_at, str) else "",
        })
    return projected or None


def dump_assistant_sources(raw: object) -> str | None:
    normalized = normalize_assistant_sources(raw)
    if normalized is None:
        return None
    return json.dumps(normalized, ensure_ascii=False)


def parse_stored_sources(value: object) -> list[dict[str, Any]] | None:
    """저장된 출처 JSON을 읽어 다시 정규화한다. 없거나 깨졌으면 None."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = json.loads(value)
    except ValueError:
        return None
    return normalize_assistant_sources(parsed)


def sources_column_missing(exc: BaseException) -> bool:
    message = str(exc)
    return "no such column" in message and "sources" in message


def conversation_log_ref(conversation_id: object) -> str:
    """로그용 대화 참조: 원본 id 대신 짧은 해시만 남긴다."""
    return hashlib.sha256(str(conversation_id).encode("utf-8")).hexdigest()[:12]  # tier-limit-keep: 1 로그 참조 해시 앞부분(원본 대화 id 비공개)

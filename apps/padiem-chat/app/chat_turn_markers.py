"""Keep internal turn markers out of model input and turn them into a note."""
from __future__ import annotations

IMAGE_TURN_MARKER = "\n<!--image_turn:v1-->"
SEARCH_EVIDENCE_MARKER = "\n<!--search_evidence_used:v1-->"
_MARKERS = (IMAGE_TURN_MARKER, SEARCH_EVIDENCE_MARKER)

_IMAGE_GUIDE = (
    "아래 앞선 답변은 사용자가 첨부한 사진을 실제로 보고 만든 답입니다. "
    "사진 원본은 이번 차례에 다시 전달되지 않아 지금 다시 볼 수 없습니다. "
    "앞선 사진 내용을 묻는다면 그 답이 실제 사진을 보고 한 사실을 인정하고 앞의 맞은 답을 취소하지 마세요. "
    "앞선 답에 없는 세부 내용은 지금 확인할 수 없으므로 사진을 다시 올려 달라고 하세요. "
    "사진과 상관없는 질문에는 사진 이야기를 꺼내지 마세요."
)
_SEARCH_GUIDE = (
    "아래 앞선 답변은 검색으로 찾은 근거 자료를 사용해 작성했습니다. "
    "앞선 답변에서 검색하지 않았다고 말하지 마세요. "
    "같은 근거를 다시 볼 수 없으면 필요할 때 새로 찾거나 출처를 확인하세요."
)


def mark_image_turn(answer: str) -> str:
    """Keep the fact that this answer used an image; never keep image bytes."""
    return answer + IMAGE_TURN_MARKER


def strip_turn_markers(messages: list) -> tuple[list, str | None]:
    """Return a new message list without internal markers and the model note."""
    out = []
    images = []
    searches = []
    for message in messages:
        if not isinstance(message, dict):
            out.append(message)
            continue
        item = dict(message)
        content = item.get("content")
        if item.get("role") == "assistant" and isinstance(content, str):
            image = IMAGE_TURN_MARKER in content
            search = SEARCH_EVIDENCE_MARKER in content
            if image or search:
                clean = content
                for marker in _MARKERS:
                    clean = clean.replace(marker, "")
                item["content"] = clean
                prefix = " ".join(clean.split())[:60]  # tier-limit-keep: 3 어느 앞 답인지 가리키는 첫머리 길이, 등급 한도 아님
                if image:
                    images.append(prefix)
                if search:
                    searches.append(prefix)
        out.append(item)
    lines = []
    if images:
        lines.append("[이전 사진 대화] " + _IMAGE_GUIDE)
        lines.extend(f"- 「{prefix}」" for prefix in images[-3:])
    if searches:
        lines.append("[이전 검색] " + _SEARCH_GUIDE)
        lines.extend(f"- 「{prefix}」" for prefix in searches[-3:])
    return out, "\n".join(lines) if lines else None

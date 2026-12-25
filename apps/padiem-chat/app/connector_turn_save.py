"""연결 앱 도구(메일·드라이브·캘린더)로 만든 답도 보통 답과 같은 규칙으로 남긴다.

도구를 쓰는 차례는 자기 흐름을 스스로 내보낸다. 그 흐름이 오류로 끝나거나 도중에 끊겨도 질문과
받은 글이 남게, 지나가는 신호를 보고 턴 저장 가드에 알린다.
"""
from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable, Iterable, Mapping
from typing import Any

from .answer_save_truth import cut_answer_fields
from .chat_failed_turn import failed_stream_turn_payload


def turn_sources(drive_sources: Iterable[Mapping[str, str]], web_evidence: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """이 차례의 답에 붙는 출처. 드라이브 자료로 답하면 그것이 웹 출처를 대신한다."""
    drive = [
        {"id": f"drive-{at}", "title": source["title"], "url": source["url"],
         "retrieved_at": source["retrieved_at"], "source_type": "google_drive"}
        for at, source in enumerate(drive_sources, 1)
    ]
    return drive or web_evidence


async def keep_connector_turn(
    frames: AsyncIterator[bytes], *, guard: Any, received: list[str], public_sse: Callable[..., bytes],
) -> AsyncIterator[bytes]:
    """도구 차례의 신호를 그대로 내보내며, 실패하면 질문과 받은 글을 남긴다.

    ``received``에는 받은 글을 쌓는다. 받는 쪽이 떠나면 부른 쪽의 가드가 그 글을 일부 답으로 남긴다.
    """
    guard.assistant_sources = None  # 도구 결과로 만든 답이다. 앞서 찾은 웹 출처의 답이 아니다.
    try:
        async for frame in frames:
            name, value = _read(frame)
            if name == "delta":
                received.append(str(value.get("delta") or ""))
            elif name == "orchestration_pause":
                guard.settled = True  # 승인을 기다린다. 이어 간 뒤에 질문과 답을 남긴다.
            elif name == "error" and not guard.settled:
                error = value.get("error") or {}
                code = str(error.get("code") or "")
                kept = await failed_stream_turn_payload(
                    guard, code, started=bool(received), answer_parts=received, message=error.get("message"))
                cut = cut_answer_fields(guard, code, received, kept.get("conversation_id"))
                frame = public_sse("error", {**kept, **cut})
            yield frame
    finally:
        await frames.aclose()


def _read(frame: bytes) -> tuple[str, dict[str, Any]]:
    head, _, data = frame.decode("utf-8").partition("\ndata: ")
    return head.removeprefix("event: "), json.loads(data)


__all__ = ["keep_connector_turn", "turn_sources"]

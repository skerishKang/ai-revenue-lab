"""채팅 스트림에 실을 진행 표시를 차례대로 만든다."""

from __future__ import annotations


from typing import Any

PROGRESS_EVENT_KINDS = frozenset({
    "run_started",
    "context_prepared",
    "plan_created",
    "tool_started",
    "tool_completed",
    "tool_failed",
    "retry_started",
    "retry_completed",
    "answer_started",
})
PC_PROGRESS_STAGES = frozenset({"accepted", "picked_up", "executing", "result"})
PROGRESS_KINDS = PROGRESS_EVENT_KINDS | {"pc_progress", "heartbeat"}


_WEB_TOOL_IDS = frozenset({"web_search", "search_web"})
_PC_TOOL_IDS = frozenset({
    "pc_tool", "query_drives", "files_list", "files", "files_write", "files_edit",
    "files_search_contents", "files_info", "files_chunk", "browser",
    "claw.pc.query_drives", "claw.pc.list_files", "claw.pc.read_file", "claw.pc.write_file",
    "claw.pc.browser_open", "claw.pc.browser_read", "claw.pc.browser_screenshot", "claw.pc.browser_act",
})


def _elapsed_ms(value: Any) -> int | None:
    if type(value) is int and value >= 0:
        return value
    return None


def _progress_label(kind: str, *, stage: str | None = None, tool_name: Any = None) -> str:
    tool_id = tool_name if isinstance(tool_name, str) else ""
    if kind == "tool_started":
        if tool_id in _WEB_TOOL_IDS:
            return "웹 검색을 하는 중이에요"
        if tool_id in _PC_TOOL_IDS:
            # PR1.1 (나): selection is not execution. The PC row stays in its
            # preparing wording until a dispatch exists (pc_progress) or the
            # tool completes, so a pre-dispatch failure never reads as PC work.
            return "PC 작업을 준비하는 중이에요"
        return "도구를 사용하는 중이에요"
    if kind == "tool_completed":
        if tool_id in _WEB_TOOL_IDS:
            return "웹 검색을 마쳤어요"
        if tool_id in _PC_TOOL_IDS:
            return "PC 작업을 마쳤어요"
        return "도구 사용을 마쳤어요"
    if kind == "tool_failed":
        if tool_id in _WEB_TOOL_IDS:
            return "웹 검색을 하지 못했어요"
        if tool_id in _PC_TOOL_IDS:
            return "PC 작업을 하지 못했어요"
        return "도구 작업을 하지 못했어요"
    if kind == "retry_started":
        return "다시 시도하는 중이에요"
    if kind == "retry_completed":
        return "다시 시도했어요"
    if kind == "answer_started":
        return "답변을 만드는 중이에요"
    if kind == "run_started":
        return "질문을 확인하는 중이에요"
    if kind == "context_prepared":
        return "질문을 확인하는 중이에요"
    if kind == "plan_created":
        return "답변 방향을 정리하는 중이에요"
    if kind == "pc_progress":
        return {
            "accepted": "PC 요청을 받았어요",
            "picked_up": "PC가 작업을 시작했어요",
            "executing": "PC 작업을 하는 중이에요",
            "result": "PC 결과를 확인했어요",
        }[stage or ""]
    return "작업 중"


# PR1.1 (나): the one label a caller may pin instead of the catalog default.
# A PC window that ended with no dispatch visible at the check reads as an
# unconfirmed result, matching the notice copy the same lane sends as the
# delta; a late dispatch may still exist.
_PROGRESS_LABEL_OVERRIDES = {
    "tool_failed": frozenset({"PC 작업 결과를 확인하지 못했어요"}),
}


class ProgressFrameBuilder:
    """Project Engine progress records to a small, public-safe Chat frame."""

    def __init__(self) -> None:
        self._sequence = 0

    def frame(
        self,
        kind: str,
        *,
        stage: str | None = None,
        elapsed_ms: Any = None,
        tool_name: Any = None,
        label: str | None = None,
    ) -> dict[str, Any] | None:
        if not isinstance(kind, str) or kind not in PROGRESS_KINDS:
            return None
        if kind == "pc_progress":
            if not isinstance(stage, str) or stage not in PC_PROGRESS_STAGES:
                return None
        elif stage is not None:
            return None
        if label is not None and label not in _PROGRESS_LABEL_OVERRIDES.get(kind, frozenset()):
            return None
        self._sequence += 1
        frame: dict[str, Any] = {
            "type": "progress",
            "kind": kind,
            "sequence": self._sequence,
            "label": label if label is not None
            else _progress_label(kind, stage=stage, tool_name=tool_name),
        }
        if stage is not None:
            frame["stage"] = stage
        safe_elapsed = _elapsed_ms(elapsed_ms)
        if safe_elapsed is not None:
            frame["elapsed_ms"] = safe_elapsed
        return frame

"""끝까지 오지 않은 답과 저장하지 못한 답을 있는 그대로 알리는 공용 규칙.

작업 길(orchestration_routes)·채팅 길(chat_routes)·이어서 받기(chat_continue_routes)가 같이 쓴다.

* 길이 한도로 잘렸거나 끝 신호 없이 멈춘 답은 완성된 답이 아니다. 받은 글을 일부 답으로
  저장하고, 화면이 이미 있는 이어서 받기로 나머지를 받게 한다.
* 끝까지 온 답을 저장하지 못했으면 답은 그대로 보내고 저장되지 않았다고 알린다.
"""
from __future__ import annotations

import logging
from typing import Any

from .chat_failed_turn import COPY_INTERRUPTED, continuation_capable, save_failed_notice_fields
from .harness_tool_rules import strip_turn_status_footer
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

#: 모델이 할 말을 다 하지 못하고 길이 한도에서 멈췄다는 끝 이유.
CUT_FINISH_REASONS = frozenset({"length", "max_tokens"})
#: 흐름이 끝 신호 없이 끝났다는 오류.
NO_END_MARK_CODE = "malformed_upstream"


def answer_cut_short(last_event: Any) -> bool:
    """마지막 이벤트가 답의 끝을 말해 주지 않으면 잘린 답이다."""
    if last_event is None or not getattr(last_event, "done", False):
        return True
    reason = getattr(last_event, "finish_reason", None)
    return isinstance(reason, str) and reason.lower() in CUT_FINISH_REASONS


def ended_without_mark(code: Any, parts: list[str]) -> bool:
    """받은 글이 있는데 끝 신호 없이 끝난 흐름인가."""
    return code == NO_END_MARK_CODE and bool("".join(parts).strip())


def _cut_fields(guard: Any, saved: str | None) -> dict[str, Any]:
    notice = dict(guard.save_notice_fields)
    fields: dict[str, Any] = {
        "answer_incomplete": True,
        "turn_status": "incomplete",
        "continuable": bool(saved) and not notice and continuation_capable(guard.store),
        **notice,
    }
    if saved:
        fields["conversation_id"] = saved
    return fields


def cut_answer_fields(guard: Any, code: Any, parts: list[str], saved: str | None) -> dict[str, Any]:
    """이미 남긴 실패가 끝 신호 없이 멈춘 답이면, 오류 신호에 일부 답 표시를 더한다.

    흐름이 끝나지 않았으므로 완료 신호는 보내지 않는다.
    """
    return _cut_fields(guard, saved) if ended_without_mark(code, parts) else {}


async def keep_cut_answer(guard: Any, answer: str, sources: Any = None) -> dict[str, Any]:
    """받은 글을 일부 답으로 남기고, 화면이 알릴 칸을 돌려준다.

    일부 답이 저장된 대화에서만 이어서 받을 수 있다. 저장하지 못했으면 저장 실패 안내가 붙는다.
    """
    if sources:
        guard.assistant_sources = sources
    return _cut_fields(
        guard, await guard.fail(COPY_INTERRUPTED, partial=strip_turn_status_footer(answer)))


def stopped_answer_fields(guard: Any, code: Any, parts: list[str], saved: str | None) -> dict[str, Any]:
    """이어서 받다가 멈춘 오류에 실을 것: 대화 번호, 다시 이어 받을 수 있는지, 저장 실패 안내."""
    kept = _cut_fields(guard, saved)
    if not ended_without_mark(code, parts):
        del kept["answer_incomplete"], kept["turn_status"]
    return kept


def answer_not_saved(request: Any, exc: BaseException, *, stage: str) -> dict[str, str]:
    """저장하지 못한 까닭을 기록하고, 답에 붙일 안내를 돌려준다."""
    log_swallowed_failure(_LOG, event="answer_save_truth", stage=stage, exc=exc)
    return save_failed_notice_fields(request=request)


__all__ = [
    "NO_END_MARK_CODE", "answer_cut_short", "answer_not_saved", "cut_answer_fields",
    "ended_without_mark", "keep_cut_answer",
    "stopped_answer_fields",
]

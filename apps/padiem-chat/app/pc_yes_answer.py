"""PC 파일을 바꾸기 전에 서버가 물은 질문에 회원이 "네"라고 답한 차례.

도구를 건네는 것과 실행을 허락하는 것은 다르다. 여기서는 그 질문의 작업에 맞는 도구를 건네고, "네"가 어느
질문의 답인지만 가린다. 실행해도 되는지는 엔진이 질문과 작업·경로를 견주어 정한다.

* 대화의 마지막 글이 서버가 남긴 PC 질문일 때만 그 질문의 답이다. 사이에 다른 말이 끼었거나 모델이 지어낸
  질문이면, 엔진이 앞 질문의 허락으로 읽지 못하게 표시한다. 그러면 엔진이 다시 묻는다.
* 질문을 한 PC에서만 실행한다. 어느 PC였는지는 그 질문의 실행 기록에 남겨 둔다.
* 질문 하나는 한 번만 쓴다.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from .history_constants import PC_QUESTION_PREFIX
from .history_rows import _changed_rows
from .history_text import _now_iso
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)
#: 서버가 정해 둔 질문의 끝말과 그 작업의 도구.
_CHANGE_QUESTION = re.compile(r"(이렇게 바꿀까요)|(?:저장할까요|옮길까요|지울까요|만들까요|바꿀까요)")
_UNCONFIRMED = "[이 답으로 확인된 질문이 아님] "


@dataclass(frozen=True, slots=True)
class AskedChange:
    """지금 "네"가 답하는 서버의 질문 하나."""

    run_id: str
    summary: str

    @property
    def device_id(self) -> str | None:
        return self.summary.removeprefix(PC_QUESTION_PREFIX) or None


def change_tool(question: Any) -> str | None:
    """이 질문이 허락을 구하는 작업의 도구. 파일을 바꾸는 질문이 아니면 None."""
    found = _CHANGE_QUESTION.search(question) if isinstance(question, str) else None
    return None if found is None else "files_edit" if found[1] else "files_write"


def question_summary(device_id: str | None) -> str:
    """질문한 실행 기록에 남기는 값. 회원의 실행 목록에는 보이지 않는다."""
    return PC_QUESTION_PREFIX + (device_id or "")


async def asked_change(store: Any, *, uid: str, conversation_id: str) -> AskedChange | None:
    """대화의 마지막 글이 아직 답하지 않은 서버의 PC 질문이면 그 질문."""
    first = getattr(store, "_first", None)
    if not callable(first):
        return None
    try:
        row = await first(
            "SELECT r.run_id, r.result_summary FROM messages m JOIN claw_run_history r "
            "ON r.conversation_id=m.conversation_id AND m.id=r.run_id || '_answer' "
            "WHERE m.conversation_id=? AND r.user_id=? AND m.role='assistant' "
            "AND r.status IN ('waiting_approval','timed_out') AND m.sequence_number="
            "(SELECT MAX(sequence_number) FROM messages WHERE conversation_id=?)",
            conversation_id, uid, conversation_id)
    except Exception as exc:
        log_swallowed_failure(_LOG, event="pc_yes_answer", stage="read_question", exc=exc)
        return None
    summary = row.get("result_summary") if row is not None else None
    if not isinstance(summary, str) or not summary.startswith(PC_QUESTION_PREFIX):
        return None
    return AskedChange(str(row["run_id"]), summary)


async def take_question(store: Any, *, uid: str, asked: AskedChange) -> bool:
    """질문을 쓴다. 같은 질문에 "네"가 동시에 와도 하나만 True를 받는다."""
    written = await store._run(
        "UPDATE claw_run_history SET status='completed', result_summary=NULL, updated_at=? "
        "WHERE run_id=? AND user_id=? AND result_summary=? AND status IN ('waiting_approval','timed_out')",
        _now_iso(), asked.run_id, uid, asked.summary)
    return _changed_rows(written) == 1


def without_consent(context: Any) -> Any:
    """바로 앞 글을 허락받은 질문으로 읽지 못하게 표시한 맥락. 경로와 순서는 그대로 남는다."""
    if not isinstance(context, Sequence):
        return context
    said = next((at for at in range(len(context) - 1, 0, -1) if context[at].get("role") == "user"), 0)
    shown = context[said - 1] if said else {}
    if shown.get("role") != "assistant":
        return context
    marked = {**shown, "content": _UNCONFIRMED + str(shown.get("content") or "")}
    return [*context[:said - 1], marked, *context[said:]]  # tier-limit-keep: 1 앞 글을 허락으로 읽지 못하게 대화를 나누는 자리, 사용량 상한 아님


__all__ = ["AskedChange", "asked_change", "change_tool", "question_summary", "take_question", "without_consent"]

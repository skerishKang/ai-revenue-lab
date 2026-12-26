"""PC에서 읽기만 한 차례의 마지막 답을 쓰는 대로 화면에 보낸다.

엔진은 끝낸다고 정해진 답의 글만 보낸다. 여기서는 화면에 나온 글이 저장되는 글의 앞부분과 늘 같게
한다. 끝에서 떼는 턴 상태 줄이 될 수 있는 줄과 끝의 빈칸은 답이 다 온 뒤에 보낸다.

글을 보내던 차례가 끝까지 가지 못하면 끝난 답이 아니다. 화면에 나온 글을 일부 답으로 남긴다.
"""
from __future__ import annotations

import asyncio
import contextvars
import re
from collections.abc import AsyncIterator, Coroutine, Mapping
from typing import Any

from .chat_failed_turn import (
    COPY_INTERRUPTED, _mark_last_assistant_status, _refresh_last_partial, continuation_capable,
    continuation_turn, save_failed_notice_fields,
)
from .harness_tool_rules import strip_turn_status_footer
from .history_constants import PRODUCT_SCOPE_CHAT

#: 이 도구만 쓰는 일이면 답을 쓰는 대로 받는다. 나머지는 다 확인한 뒤 한꺼번에 받는다.
_READ_STEPS = frozenset({
    "claw.pc.query_drives", "claw.pc.list_files", "claw.pc.search_files",
    "claw.pc.read_file", "claw.pc.read_file_chunk",
})
#: 턴 상태 줄의 첫머리(harness_tool_rules).
_FOOTERS = ("[턴상태", "[turn-status")
#: ``splitlines``가 줄로 나누는 글자 가운데 줄바꿈이 아닌 것. 다듬을 때 줄바꿈으로 바뀐다.
_OTHER_BREAKS = re.compile("[\r\v\f\x1c-\x1e\x85\u2028\u2029]")


class PcAnswerCut(Exception):
    """화면에 답을 보내던 차례가 끝까지 가지 못했다."""


def reads_only(plan: Mapping[str, Any]) -> bool:
    steps = plan.get("steps") or ()
    return bool(steps) and all(
        isinstance(step, Mapping) and step.get("tool_id") in _READ_STEPS for step in steps)


def certain_text(answer: str) -> str:
    """여기까지 온 답에서, 답이 어떻게 이어져도 바뀌지 않는 앞부분."""
    text = answer.lstrip()
    if (other := _OTHER_BREAKS.search(text)) is not None:
        text = text[:other.start()]
    text = text.rstrip()
    before, _, last = text.rpartition("\n")
    line = last.strip().lower()
    if line and any(line.startswith(mark) or mark.startswith(line) for mark in _FOOTERS):
        return before.rstrip()
    return text


class PcLiveAnswer:
    """한 차례의 답. ``push``로 받아 ``texts``로 내보내고, 화면에 나온 글을 기억한다."""

    def __init__(self) -> None:
        self._answer = ""
        self._ready = ""
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._task: asyncio.Task[Any] | None = None
        self.shown = ""

    def push(self, text: str) -> None:
        self._answer += text
        ready = certain_text(self._answer)
        if len(ready) > len(self._ready):
            self._queue.put_nowait(ready[len(self._ready):])
            self._ready = ready

    @property
    def started(self) -> bool:
        return bool(self._ready)

    def begins(self, answer: Any) -> bool:
        """저장할 답이 화면에 나온(나올) 글로 시작하는가."""
        return isinstance(answer, str) and strip_turn_status_footer(answer.strip()).startswith(self._ready)

    def rest(self, answer: str) -> str:
        return strip_turn_status_footer(answer)[len(self.shown):]

    async def texts(self, call: Coroutine[Any, Any, Any]) -> AsyncIterator[str]:
        """``call``이 도는 동안 온 글을 낸다. 끝난 뒤의 값은 ``outcome``에 있다.

        ``call``이 문맥에 남긴 것(기다림이 끝난 까닭, 이어서 볼 실행 번호)은 부른 쪽에서도 보인다.
        """
        context = contextvars.copy_context()
        before = dict(context.items())
        self._task = task = asyncio.create_task(call, context=context)
        try:
            while not task.done():
                text = asyncio.ensure_future(self._queue.get())
                try:
                    await asyncio.wait({text, task}, return_when=asyncio.FIRST_COMPLETED)
                    if text.done():
                        self.shown += text.result()
                        yield text.result()
                finally:
                    text.cancel()
            while not self._queue.empty():
                text = self._queue.get_nowait()
                self.shown += text
                yield text
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        for variable, value in context.items():
            if variable not in before or before[variable] is not value:
                variable.set(value)

    def outcome(self) -> Any:
        return self._task.result()


async def keep_shown_answer(
    live: PcLiveAnswer, *, request: Any, store: Any, uid: str, run_id: str,
) -> dict[str, Any]:
    """화면에 나온 글을 이미 저장된 질문 옆에 일부 답으로 남기고, 화면에 알릴 칸을 돌려준다.

    PC 일이 남아 있으면 끝난 일로 적지 않는다. 이미 끝난 답이 저장됐으면 그대로 둔다.
    """
    from .chat_pc_drive import _append_lane_notice
    from .chat_pc_tool_turn import _command_still_open, staged_conversation

    fields: dict[str, Any] = {
        "answer_incomplete": True, "turn_status": "incomplete", "continuable": False}
    _staged, cid = await staged_conversation(store, uid, run_id)
    if cid is not None:
        fields["conversation_id"] = cid
    if await _command_still_open(store, uid, run_id):
        return fields

    async def kept() -> bool:
        return cid is not None and await store._first(
            "SELECT id FROM messages WHERE id=? AND conversation_id=?", run_id + "_notice", cid) is not None

    if await kept():
        return fields
    await _append_lane_notice(request, store, uid=uid, run_id=run_id, content=live.shown, status="failed")
    if not await kept():
        return {**fields, **save_failed_notice_fields(request=request)}
    if not await _mark_last_assistant_status(store, cid, "partial"):
        # 일부 답이라고 적지 못한 글은 끝난 답으로 읽히지 않게 한다.
        await _refresh_last_partial(store, cid, COPY_INTERRUPTED)
        return {**fields, **save_failed_notice_fields(request=request)}
    saved = await store.get_conversation(uid, cid, product_scope=PRODUCT_SCOPE_CHAT)
    fields["continuable"] = (
        continuation_capable(store) and continuation_turn((saved or {}).get("messages")) is not None)
    return fields


__all__ = ["PcAnswerCut", "PcLiveAnswer", "certain_text", "keep_shown_answer", "reads_only"]

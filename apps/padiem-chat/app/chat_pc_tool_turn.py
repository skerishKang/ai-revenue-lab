"""모델이 고른 PC 도구 한 번의 결과를 화면 신호로 바꾼다. 작업 길과 채팅 길이 같이 쓴다.

끝났다고 알리는 것은 결과를 확인한 때뿐이다. 실패, 확인 필요, 아직 일하는 중은 저마다 다른
신호로 끝난다. 두 길은 신호를 싸는 모양(NDJSON, SSE)만 다르다.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import aclosing
from typing import Any

from .answer_save_truth import NO_END_MARK_CODE
from .chat_pc_turn_state import model_first_turn_state
from .chat_stream_timing import ended_in_error
from .pc_dispatch_wait_window import (
    PC_DISPATCH_NO_RESULT_CODE, last_dispatch_state, last_wait_reason, note_result_still_pending,
    pc_wait_text, pending_run_id, result_still_pending,
)
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)


async def pc_tool_turn(
    call: Awaitable[Any], *, tool_name: str, progress: Any,
    answer_started: Callable[[], dict[str, Any] | None], live: Any = None,
) -> AsyncIterator[tuple[str, Any]]:
    """(종류, 값)을 차례로 낸다. 마지막은 언제나 pause, failed, cut, done 가운데 하나다.

    * ``progress`` — 진행 신호. 차례 번호는 넘겨받은 ``progress`` 하나가 매긴다.
    * ``settled`` — 도구 길이 결과를 스스로 저장했다. 값은 기다림이 끝난 까닭이다.
    * ``text`` — ``live``가 있을 때만. 아직 쓰고 있는 답의, 바뀌지 않을 글.
    * ``delta`` — 보여 줄 글. ``text``로 보낸 글까지 담은 답 전체다.
    * ``cut`` — ``text``를 보낸 뒤 답이 끝까지 오지 못했다.
    * ``pause`` — 승인을 기다리며 멈춤. ``failed`` — 결과 없이 끝난 오류(예외 또는 None).
    * ``done`` — 끝 신호의 칸.
    """
    from .chat_pc_errors import ChatPCApprovalPause

    if (frame := progress.frame("tool_started", tool_name=tool_name)) is not None:
        yield "progress", frame
    try:
        if live is None:
            outcome = await call
        else:
            async with aclosing(live.texts(call)) as texts:
                async for text in texts:
                    if (frame := answer_started()) is not None:
                        yield "progress", frame
                    yield "text", text
            outcome = live.outcome()
    except ChatPCApprovalPause as paused:
        yield "pause", paused
        return
    except Exception as exc:
        yield ("cut" if live is not None and live.shown else "failed"), exc
        return
    if outcome is None:
        yield "failed", None
        return
    reason = last_wait_reason()
    yield "settled", reason
    answer, saved_id = outcome
    pending, needs_confirmation, failed, error_code, _ = model_first_turn_state(
        outcome, reason, still_pending=result_still_pending(), no_result_code=PC_DISPATCH_NO_RESULT_CODE)
    shown = live is not None and live.shown
    if shown and (failed or not pending and not live.begins(answer)):
        yield "cut", None
        return
    done: dict[str, Any] = {"saved_id": saved_id, "save_notice": getattr(outcome, "save_notice", None)}
    if shown and pending:
        # 쓰던 답은 뒤에서 이어 저장된다. 화면의 글은 그대로 두고, 결과를 묻는 길이 끝난 답으로 바꾼다.
        yield "done", {**done, "turn_status": "in_progress", "pending_run_id": pending_run_id()}
        return
    if failed:
        # The server's verdict owns the card and the turn state, not the model's prose.
        # PR1.1 (나): no dispatch visible at the check may still register late, so the
        # card names only that the result was not confirmed.
        frame = progress.frame(
            "tool_failed", tool_name=tool_name,
            label=("PC 작업 결과를 확인하지 못했어요"
                   if reason == PC_DISPATCH_NO_RESULT_CODE and last_dispatch_state() == "none" else None))
        if frame is not None:
            yield "progress", frame
        yield "delta", answer
        yield "done", {**done, "turn_status": "failed", "error_code": error_code}
        return
    if not needs_confirmation and not pending:
        if (frame := progress.frame("tool_completed", tool_name=tool_name)) is not None:
            yield "progress", frame
    if (frame := answer_started()) is not None:
        yield "progress", frame
    yield "delta", answer
    if needs_confirmation:
        yield "done", {**done, "turn_status": "needs_confirmation"}
    elif pending:
        # Still working on the PC: the card stays open and the turn state matches the
        # waiting answer. Never mark the tool done.
        yield "done", {**done, "turn_status": "in_progress", "pending_run_id": pending_run_id()}
    else:
        yield "done", {**done, "turn_status": "complete"}


async def staged_conversation(store: Any, uid: str, run_id: str) -> tuple[bool, str | None]:
    """(도구 길이 질문을 이미 남겼는가, 그 대화). 읽지 못하면 남긴 것으로 본다.

    남겼는데 또 남기면 질문이 두 번 보인다.
    """
    try:
        row = await store.get_claw_run(uid, run_id)
    except Exception as exc:
        log_swallowed_failure(_LOG, event="chat_pc_tool_turn", stage="staged_conversation", exc=exc)
        return True, None
    if not isinstance(row, dict):
        return False, None
    cid = row.get("conversation_id")
    return True, cid if isinstance(cid, str) and cid else None


async def _command_still_open(store: Any, uid: str, run_id: str) -> bool:
    """이 일의 PC 명령이 아직 남아 있는가. 확인할 수 없으면 엔진의 답을 따른다."""
    reader = getattr(store, "get_oracle_mesh_run_open_state", None)
    if not callable(reader):
        return False
    try:
        state = await reader(user_id=uid, run_id=run_id)
    except Exception as exc:
        log_swallowed_failure(_LOG, event="chat_pc_tool_turn", stage="open_command", exc=exc)
        return False
    return isinstance(state, dict) and bool(state.get("pending_dispatch_id"))


async def settled_outcome(
    call: Awaitable[Any], *, request: Any, store: Any, uid: str, run_id: str,
) -> Any:
    """엔진이 답을 줬어도 PC 명령이 남아 있으면 끝난 것이 아니다. 일하는 중으로 바꾼다."""
    from .chat_pc_drive import _lane_outcome

    outcome = await call
    if getattr(outcome, "turn_status", None) != "complete" or not await _command_still_open(store, uid, run_id):
        return outcome
    note_result_still_pending(run_id)
    return _lane_outcome(
        pc_wait_text("waiting", request), outcome[1], turn_status="in_progress", pc_outcome="in_progress")


async def chat_pc_tool_frames(
    call: Awaitable[Any], *, request: Any, tool_name: str, run_id: str, progress: Any,
    answer_started: Callable[[], dict[str, Any] | None], guard: Any, store: Any, uid: str,
    timing: Any, done_fields: Callable[..., dict[str, Any]],
    scope_notice: Callable[[], Awaitable[str | None]], live: Any = None,
) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    """채팅 길의 (신호 이름, 값). 도중에 끊기면 질문과 화면에 나온 글만 남기고 끝났다고 적지 않는다."""
    async with aclosing(pc_tool_turn(
            settled_outcome(call, request=request, store=store, uid=uid, run_id=run_id),
            tool_name=tool_name, progress=progress, answer_started=answer_started, live=live)) as turn:
        async with aclosing(_turn_frames(
                turn, request=request, tool_name=tool_name, run_id=run_id, progress=progress, guard=guard,
                store=store, uid=uid, timing=timing, done_fields=done_fields, scope_notice=scope_notice,
                live=live)) as frames:
            async for frame in frames:
                yield frame


async def _turn_frames(
    turn: AsyncIterator[tuple[str, Any]], *, request: Any, tool_name: str, run_id: str, progress: Any,
    guard: Any, store: Any, uid: str, timing: Any, done_fields: Callable[..., dict[str, Any]],
    scope_notice: Callable[[], Awaitable[str | None]], live: Any,
) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    from .chat_failed_turn import COPY_GENERIC, COPY_INTERRUPTED
    from .harness_tool_rules import strip_turn_status_footer, turn_status_fields

    footer: dict[str, Any] = {}

    async def keep_shown() -> dict[str, Any]:
        from .pc_live_answer import keep_shown_answer
        from .turn_save_recovery import finish_save

        guard.settled = True
        return await finish_save(keep_shown_answer(live, request=request, store=store, uid=uid, run_id=run_id))

    try:
        async for kind, value in turn:
            if kind == "progress":
                yield "progress", value
            elif kind == "text":
                yield "delta", {"delta": value}
            elif kind == "cut":
                ended_in_error(timing, "pc_answer_cut")
                fields = await keep_shown()
                if not await _command_still_open(store, uid, run_id) and (
                        frame := progress.frame("tool_completed", tool_name=tool_name)) is not None:
                    yield "progress", frame  # PC 일은 끝났고, 끝까지 오지 못한 것은 답이다
                yield "error", {"error": {"code": NO_END_MARK_CODE, "message": COPY_INTERRUPTED}, **fields}
            elif kind == "settled":
                guard.settled = True  # #9673: PC 레인은 자기 결과를 스스로 저장한다
            elif kind == "delta":
                footer = turn_status_fields(value)
                if live is None or not live.shown:
                    yield "delta", {"delta": strip_turn_status_footer(value)}
                elif rest := live.rest(value):
                    yield "delta", {"delta": rest}
            elif kind == "pause":
                guard.settled = True
                timing.set_outcome("completed")
                pause: dict[str, Any] = {"orchestration": dict(value.orchestration)}
                if value.conversation_id is not None:
                    pause["conversation_id"] = value.conversation_id
                yield "orchestration_pause", pause
            elif kind == "failed":
                ended_in_error(timing, "pc_work_failed")
                staged, cid = await staged_conversation(store, uid, run_id)
                kept = {"conversation_id": cid} if cid is not None else {}
                if staged:
                    guard.settled = True
                    from .history_pc_run_state import fail_open_pc_run

                    await fail_open_pc_run(store, user_id=uid, run_id=run_id)
                else:
                    await guard.fail(COPY_GENERIC)
                    kept = guard.failure_fields
                if (frame := progress.frame("tool_failed", tool_name=tool_name)) is not None:
                    yield "progress", frame
                yield "error", {"error": _public_error(value), **kept}
            else:
                timing.set_outcome("tool_lane")
                pending_run = value.pop("pending_run_id", None)
                fields = {"done": True, **footer, **done_fields(**value)}
                if value["turn_status"] == "complete" and footer.get("turn_status"):
                    fields["turn_status"] = footer["turn_status"]  # 답이 스스로 덜 끝났다고 적었다
                if value["turn_status"] == "in_progress":
                    fields.update(pc_pending=True, run_id=pending_run)
                if (notice := await scope_notice()) is not None:
                    # #5573: the scope pinned before dispatch is its own field.
                    fields["scope_notice"] = notice
                yield "done", fields
    except (asyncio.CancelledError, GeneratorExit):
        if not guard.settled and live is not None and live.shown:
            await turn.aclose()  # 엔진의 일을 먼저 끝낸 뒤 화면에 나온 글을 남긴다
            await keep_shown()
        elif not guard.settled:
            staged, _cid = await staged_conversation(store, uid, run_id)
            guard.settled = staged
        raise


def _public_error(exc: BaseException | None) -> dict[str, Any]:
    if exc is None:
        return {"code": "chat_pc_lane_unavailable", "message": "PC 작업을 시작하지 못했습니다. 다시 시도해 주세요."}
    public = getattr(exc, "public_error", None)
    if callable(public):
        return public()
    log_swallowed_failure(_LOG, event="chat_pc_tool_turn", stage="tool_call", exc=exc)
    return {"code": "stream_error", "message": "스트리밍 답변을 계속하지 못했습니다. 다시 시도해 주세요."}


__all__ = ["chat_pc_tool_frames", "pc_tool_turn", "settled_outcome", "staged_conversation"]

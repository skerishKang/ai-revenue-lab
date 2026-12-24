"""승인한 뒤 이어 간 PC 일을 처음 남긴 질문과 실행 기록에 마무리한다. 두 길이 같이 쓴다.

* 질문은 멈추기 전에 이미 남았다. 이어 간 답만 같은 대화에 붙인다.
* PC로 명령이 나갔거나 나갔는지 알 수 없으면 같은 승인을 다시 받지 않는다. 일은 한 번만 한다.
* 화면이 떠나도 이어 가기와 저장은 끝까지 한다.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Mapping
from typing import Any

from .request_telemetry import background_scheduler
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

#: 엔진이 아직 일하고 있을 수 있는 오류. 명령이 안 보여도 끝났다고 하지 않는다.
_ENGINE_MAY_STILL_WORK = frozenset({"upstream_timeout"})
_OPEN_STATUSES = frozenset({"pending", "running", "waiting_approval"})
NO_ANSWER_TEXT = "PC 작업은 끝났지만 답을 정리하지 못했습니다. 이 대화에 남은 PC 결과를 확인해 주세요."

#: 화면이 떠난 뒤에도 돌고 있는 이어 가기. 이벤트 루프는 약한 참조만 가지므로 여기서 붙든다.
_RUNNING: set[asyncio.Task] = set()


async def finish_even_if_left(work: Awaitable[Any]) -> Any:
    """요청이 끊겨도 ``work``는 끝까지 한다. 끊김은 그대로 올린다."""
    task = asyncio.ensure_future(work)
    _RUNNING.add(task)
    task.add_done_callback(_finished)
    keep_alive = background_scheduler()
    if keep_alive is not None:
        waiting = _until_done(task)
        try:
            keep_alive(waiting)  # 요청이 끝나도 실행 환경이 이 일을 끊지 않게 맡긴다
        except Exception as exc:
            waiting.close()
            log_swallowed_failure(_LOG, event="pc_resume", stage="keep_alive", exc=exc)
    return await asyncio.shield(task)


async def _until_done(task: asyncio.Task) -> None:
    await asyncio.wait({task})


def _finished(task: asyncio.Task) -> None:
    _RUNNING.discard(task)
    if not task.cancelled() and (exc := task.exception()) is not None:
        log_swallowed_failure(_LOG, event="pc_resume", stage="resumed_work", exc=exc)


class ResumedPcRun:
    """이어 가는 일 하나의 실행 기록. PC 일이 아니면 아무것도 하지 않는다."""

    def __init__(self, request: Any, store: Any, uid: str) -> None:
        self.request, self.store, self.uid = request, store, uid
        self.run_id: str | None = None
        self.conversation_id: str | None = None
        self.agent_plan: Mapping[str, Any] = {}
        self._before: set[str] = set()
        self._uncertain = False
        self.sent = False

    async def bind(self, engine_request: Mapping[str, Any]) -> None:
        """멈출 때 저장한 요청에서 이 일의 실행 번호를 찾는다. 회원 자신의 기록만 본다."""
        from .chat_pc_drive import CHAT_PC_RUN_PREFIX

        run_id = engine_request.get("session_id")
        if not isinstance(run_id, str) or not run_id.startswith(CHAT_PC_RUN_PREFIX):
            return
        run = await self._run(run_id)
        if run is None:
            return
        self.run_id, self.conversation_id = run_id, run.get("conversation_id")
        plan = engine_request.get("agent_plan")
        self.agent_plan = plan if isinstance(plan, Mapping) else {}
        self._before = {row["dispatch_id"] for row in (await self._state()).get("dispatches") or ()}

    async def may_retry(self, code: str) -> bool:
        """오류로 끝난 이어 가기를 다시 승인받아도 되는가. PC로 아무것도 안 나간 것이 분명할 때만."""
        if self.run_id is None:
            return True
        state = await self._state()
        now = {row["dispatch_id"] for row in state.get("dispatches") or ()}
        self._uncertain = code in _ENGINE_MAY_STILL_WORK or not state
        self.sent = self._uncertain or bool(now - self._before)
        return not self.sent

    def answer_unreadable(self) -> None:
        """엔진은 일을 마쳤지만 답을 읽을 수 없다. 다시 시키지 않고 기록만 닫는다."""
        self.sent = self.run_id is not None

    async def close(self, status: str) -> None:
        """거절, 취소, 시간 지남. 끝난 기록은 고치지 않는다."""
        if self.run_id is None:
            return
        run = await self._run(self.run_id)
        if run is None or run.get("status") not in _OPEN_STATUSES:
            return
        try:
            await self.store.update_claw_run_status(self.uid, self.run_id, status)
        except Exception as exc:
            log_swallowed_failure(_LOG, event="pc_resume", stage="close", exc=exc)

    async def settle(self, result: Any, *, sources: Any = None) -> Any:
        """엔진의 답을 PC 도구 길과 같은 규칙으로 판정하고 저장한다."""
        from .chat_pc_drive import ChatPCDriveError, settle_pc_lane_result

        if (await self._state()).get("pending_dispatch_id"):
            return self._waiting()
        try:
            outcome = await settle_pc_lane_result(
                self.request, store=self.store, uid=self.uid, lane_run_id=self.run_id,
                agent_plan=self.agent_plan, outcome=result, staged_conversation_id=self.conversation_id,
                sources=sources)
        except ChatPCDriveError as exc:
            log_swallowed_failure(_LOG, event="pc_resume", stage="settle", exc=exc)
            return await self._keep(result.answer)
        if getattr(outcome, "turn_status", None) == "complete" and await self._still_open():
            return await self._keep(outcome[0])
        return outcome

    async def after_error(self) -> Any:
        """명령은 나갔는데 엔진이 답을 주지 못했다."""
        if self._uncertain or (await self._state()).get("pending_dispatch_id"):
            return self._waiting()
        return await self._keep(None)

    def _waiting(self) -> Any:
        from .chat_pc_drive import _lane_outcome
        from .pc_dispatch_wait_window import pc_wait_text

        return _lane_outcome(
            pc_wait_text("waiting", self.request), self.conversation_id,
            turn_status="in_progress", pc_outcome="in_progress")

    async def _keep(self, answer: str | None) -> Any:
        """확인된 결과만으로 기록을 닫고 답을 남긴다. 실패한 명령이 있으면 실패다."""
        from .chat_pc_drive import PC_WORK_FAILED_CODE, _lane_outcome, _save_pc_followup_answer

        failed = bool((await self._state()).get("failed_dispatch_id"))
        text = answer.strip() if isinstance(answer, str) and answer.strip() else NO_ANSWER_TEXT
        status = "failed" if failed else "completed"
        await _save_pc_followup_answer(
            self.request, self.store, uid=self.uid, run_id=self.run_id, answer=text, run_status=status)
        return _lane_outcome(
            text, self.conversation_id, failed=failed, turn_status="failed" if failed else "complete",
            error_code=PC_WORK_FAILED_CODE if failed else None)

    async def _still_open(self) -> bool:
        run = await self._run(self.run_id)
        return run is not None and run.get("status") in _OPEN_STATUSES

    async def _run(self, run_id: str | None) -> dict[str, Any] | None:
        reader = getattr(self.store, "get_claw_run", None)
        if not callable(reader):
            return None
        try:
            run = await reader(self.uid, run_id)
        except Exception as exc:
            log_swallowed_failure(_LOG, event="pc_resume", stage="read_run", exc=exc)
            return None
        return run if isinstance(run, dict) else None

    async def _state(self) -> dict[str, Any]:
        """PC로 나간 명령의 상태. 읽지 못하면 빈 값이다."""
        reader = getattr(self.store, "get_oracle_mesh_run_open_state", None)
        if not callable(reader):
            return {}
        try:
            state = await reader(user_id=self.uid, run_id=self.run_id)
        except Exception as exc:
            log_swallowed_failure(_LOG, event="pc_resume", stage="read_commands", exc=exc)
            return {}
        return state if isinstance(state, dict) else {}


__all__ = ["NO_ANSWER_TEXT", "ResumedPcRun", "finish_even_if_left"]

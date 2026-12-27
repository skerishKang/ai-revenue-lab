"""화면이 더 기다리지 않아도 엔진에 맡긴 PC 일 하나를 끝까지 받아 그 대화에 저장한다.

화면이 기다리는 시간은 그대로다. 그 시간이 끝나거나 화면이 닫혀도 엔진을 부른 요청은 끊지 않는다.
엔진은 처음 맡은 일을 이어서 하고, 여기서는 그 답을 기다렸다가 저장하기만 한다. 엔진이나 모델을 다시
부르지 않으므로 PC 일도 다시 하지 않는다.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import logging
from typing import Any

from .history_pc_answer import (
    clear_answer_coming, finished_commands, mark_answer_coming, saved_answer, unfinished_text,
)
from .pc_dispatch_wait_window import request_language
from .pc_resume import keep_working
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)


class EngineWork:
    """엔진에 맡긴 일 하나. 기다리기를 그만두어도 일은 이어진다."""

    def __init__(self, call: Awaitable[Any]) -> None:
        self._task = asyncio.ensure_future(call)

    async def result(self) -> Any:
        return await asyncio.shield(self._task)

    async def stop(self) -> None:
        self._task.cancel()
        await asyncio.gather(self._task, return_exceptions=True)


class LateAnswer:
    """기다리기를 그만둔 일의 답을 한 번 저장한다."""

    def __init__(self, request: Any, store: Any, *, uid: str, run_id: str, conversation_id: str | None,
                 action: str) -> None:
        self.request, self.store, self.uid = request, store, uid
        self.run_id, self.conversation_id, self.action = run_id, conversation_id, action

    def follow(self, work: EngineWork, *, settle: Callable[[Any], Awaitable[Any]],
               refused: Callable[[Exception, str], Awaitable[Any]]) -> None:
        """``settle``은 답을, ``refused``는 엔진의 오류를 평소와 같은 규칙으로 저장한다."""
        keep_working(self._finish(work, settle, refused))

    async def _stay_marked(self) -> None:
        """기다리는 동안 살아 있다고 거듭 적는다. 읽는 쪽이 믿는 시간의 절반마다 새로 적는다."""
        from .orchestration_routes import ANSWER_BUDGET_MARGIN_MS, DEFAULT_ANSWER_BUDGET_MS

        while True:
            await self._quietly("mark", mark_answer_coming(self.store, user_id=self.uid, run_id=self.run_id))
            await asyncio.sleep((DEFAULT_ANSWER_BUDGET_MS - ANSWER_BUDGET_MARGIN_MS) / 2 / 1000)

    async def _finish(self, work: EngineWork, settle: Any, refused: Any) -> None:
        marking = asyncio.ensure_future(self._stay_marked())
        answer = None
        try:
            try:
                outcome = await work.result()
            except Exception as exc:
                if not await self._stopped():
                    await refused(exc, await self._unfinished())
            else:
                if not await self._stopped():
                    settled = await settle(outcome)
                    if getattr(settled, "turn_status", None) == "complete":
                        answer = settled[0]
        except Exception as exc:
            log_swallowed_failure(_LOG, event="pc_late_answer", stage="settle", exc=exc)
        finally:
            marking.cancel()
            await asyncio.gather(marking, return_exceptions=True)
            await self._quietly("clear", clear_answer_coming(self.store, user_id=self.uid, run_id=self.run_id))
        await self._quietly("tell", self._tell(answer))

    async def _tell(self, answer: str | None) -> None:
        """평소 규칙으로 저장되지 않았으면 여기서 한 번 남긴다. 회원이 멈춘 일은 말하지 않는다."""
        if self.conversation_id is None or await self._stopped() or await saved_answer(
                self.store, user_id=self.uid, run_id=self.run_id, conversation_id=self.conversation_id):
            return
        await self.store.append_step_result_message(
            user_id=self.uid, run_id=self.run_id, message_id=self.run_id + "_final",
            content=answer or await self._unfinished())
        await self.store.update_claw_run_status(self.uid, self.run_id, "completed" if answer else "failed")

    async def _stopped(self) -> bool:
        run = await self.store.get_claw_run(self.uid, self.run_id)
        return not isinstance(run, dict) or run.get("status") == "cancelled"

    async def _unfinished(self) -> str:
        done = await self._quietly("count", finished_commands(self.store, user_id=self.uid, run_id=self.run_id))
        return unfinished_text(self.action, done or 0, language=request_language(self.request))

    async def _quietly(self, stage: str, work: Awaitable[Any]) -> Any:
        try:
            return await work
        except Exception as exc:
            log_swallowed_failure(_LOG, event="pc_late_answer", stage=stage, exc=exc)
            return None


__all__ = ["EngineWork", "LateAnswer"]

"""읽기로 시작한 PC 일이 파일을 바꿔야 하게 되면, 바꾸는 계획으로 처음부터 한 번 다시 한다.

실행 하나의 범위는 서명된 채로 고정되어 있고 도중에 넓히지 않는다. 그래서 앞 실행을 닫고 새 번호의 실행을 만든다.
새 실행은 바꾸는 도구를 처음부터 고른 차례와 같은 길, 같은 확인을 거친다.

* 엔진이 "회원이 이번 말로 시킨 일인데 이 범위로는 못 한다"고 알렸고, 이 차례에 바꾸는 도구를 건넨 때에만 한다.
* 앞 실행은 읽기만 했으므로 바뀐 것이 없다. 다시 시작한 실행은 쓰기 범위라 이 길로 다시 오지 않는다.
* 화면은 처음 번호만 안다. 처음 번호로 물으면 이어서 하는 실행으로 찾아간다(``run_now``).
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
import logging
from types import SimpleNamespace
from typing import Any
import uuid

from .history_constants import PC_CONTINUED_PREFIX
from .history_ids import _run_history_id
from .history_pc_answer import mark_answer_coming
from .history_rows import _changed_rows
from .history_text import _now_iso
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)
WRITE_TOOL = "files_write"
_READ_TOOLS = frozenset({"query_drives", "files_list", "files"})


def may_switch(request: Any, selected_tool: str) -> bool:
    """첫 모델이 읽는 도구를 골랐고, 바꾸는 도구도 함께 건넨 차례인가."""
    offered = getattr(getattr(request, "state", None), "offered_pc_tools", ())
    return selected_tool in _READ_TOOLS and WRITE_TOOL in offered


def _asks_for_write(outcome: Any) -> bool:
    told = getattr(outcome, "orchestration", None)
    return isinstance(told, Mapping) and told.get("pc_scope_needed") == WRITE_TOOL


class ScopeSwitch:
    """차례 하나의 엔진 일. ``lane``은 지금 실행의 번호와 계획이고, 다시 시작하면 새 실행의 것으로 바뀐다."""

    def __init__(self, request: Any, store: Any, *, uid: str, lane: dict[str, Any], allowed: bool) -> None:
        self.request, self.store, self.uid, self.lane, self.allowed = request, store, uid, lane, allowed
        self.late: Any = None  # 화면이 떠난 뒤 답을 기다리는 쪽

    async def run(self, start: Callable[[bool], Awaitable[Any]]) -> Any:
        """``start(False)``로 시작하고, 필요하면 ``start(True)``를 한 번만 부른다."""
        outcome = await start(False)
        if not self.allowed or not _asks_for_write(outcome):
            return outcome
        from .chat_pc_choice import pending_question

        # 파일을 바꾸는 일이면 어느 PC인지가 읽을 때보다 분명해야 한다.
        if (asked := pending_question(self.request, tool=WRITE_TOOL)) is not None:
            return SimpleNamespace(answer=asked, orchestration={"pc_outcome": "needs_info"})
        if not await self._hand_over():
            return outcome
        return await start(True)

    async def _hand_over(self) -> bool:
        from .chat_pc_drive import chat_pc_plan_for_tool
        from .identity_call_map import link_run

        first = self.lane["lane_run_id"]
        again = continued_run_id(first)
        try:
            moved = await _move(self.store, uid=self.uid, first=first, again=again)
        except Exception as exc:
            log_swallowed_failure(_LOG, event="pc_scope_switch", stage="hand_over", exc=exc)
            return False
        if not moved:
            return False
        self.lane.update(lane_run_id=again, agent_plan=chat_pc_plan_for_tool(WRITE_TOOL))
        self.request.state.pc_run_now = again
        link_run(again)
        if self.late is not None:
            self.late.run_id = again
            await mark_answer_coming(self.store, user_id=self.uid, run_id=again)
        return True


def continued_run_id(run_id: str) -> str:
    """이어서 할 실행의 번호. 처음 번호마다 하나로 정해져 있어 두 번 만들 수 없다."""
    return "chat_pcq_" + uuid.uuid5(uuid.NAMESPACE_OID, "pc_scope_switch:" + run_id).hex


async def _move(store: Any, *, uid: str, first: str, again: str) -> bool:
    """새 실행을 같은 대화에 만들고 앞 실행을 닫는다. 회원이 그사이 멈췄으면 만들지 않는다."""
    now, still_open = _now_iso(), "run_id=? AND user_id=? AND status IN ('pending','running')"
    made = await store._run(
        "INSERT INTO claw_run_history "
        "(id,user_id,run_id,channel,action,title,status,created_at,updated_at,conversation_id,workspace_id) "
        "SELECT ?,user_id,?,channel,'pc_files_query',title,'pending',?,?,conversation_id,workspace_id "
        "FROM claw_run_history WHERE " + still_open, _run_history_id(), again, now, now, first, uid)
    if _changed_rows(made) != 1:
        return False
    closed = await store._run(
        "UPDATE claw_run_history SET status='completed', result_summary=?, updated_at=? WHERE " + still_open,
        PC_CONTINUED_PREFIX + again, now, first, uid)
    if _changed_rows(closed) == 1:
        return True
    await store.update_claw_run_status(uid, again, "cancelled")
    return False


async def run_now(store: Any, *, uid: str, run_id: str, row: Any) -> tuple[str, Any]:
    """처음 번호로 물었어도 지금 답을 만드는 실행과 그 기록을 돌려준다."""
    summary = str(row.get("result_summary") or "") if isinstance(row, Mapping) else ""
    if summary != PC_CONTINUED_PREFIX + continued_run_id(run_id):
        return run_id, row
    again = continued_run_id(run_id)
    return again, await store.get_claw_run(uid, again)


__all__ = ["ScopeSwitch", "WRITE_TOOL", "continued_run_id", "may_switch", "run_now"]

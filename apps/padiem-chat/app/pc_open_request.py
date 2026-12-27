"""아직 시작하지 못한 PC 부탁. 모델이 지어낸 질문에 "네"라고 한 차례를 그 부탁으로 잇는다.

서버가 한 질문의 "네"는 여기로 오지 않는다(pc_yes_answer). 지어낸 질문은 어떤 일을 허락하는지 알 수 없으므로
허락으로 읽지 않는다. 회원이 바로 앞에 한 부탁을 다시 처리해, 엔진이 그 일과 자리를 견주고 서버의 말로 묻게 한다.
"""
from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)


def _asked_for(before: Sequence[dict], reply: str) -> str | None:
    """"네"만 이어진 차례를 거슬러 올라가 만나는 회원의 부탁. PC의 파일을 바꾸는 부탁일 때만이다."""
    from .chat_pc_drive import pc_task_intent, pc_write_intent
    from .pc_command_confirmation import is_affirmative_reply

    if not is_affirmative_reply(reply) or not before or before[-1].get("role") != "assistant":
        return None
    said = next((message.get("content") for message in reversed(before) if message.get("role") == "user"
                 and not is_affirmative_reply(message.get("content"))), None)
    return said if pc_task_intent(said) and pc_write_intent(said) else None


async def open_change_request(
    store: Any, *, uid: str, conversation_id: str, before: Sequence[dict], reply: str,
) -> str | None:
    """이 "네"가 이어야 할 회원의 부탁. 그 부탁으로 이미 한 일이나 하고 있는 일이 있으면 None."""
    said = _asked_for(before, reply)
    first = getattr(store, "_first", None)
    if said is None or not callable(first):
        return None
    try:
        begun = await first(
            "SELECT r.run_id FROM claw_run_history r JOIN messages m "
            "ON m.conversation_id=r.conversation_id AND instr(m.id, r.run_id)=1 "
            "WHERE r.conversation_id=? AND r.user_id=? AND r.status NOT IN ('waiting_approval','timed_out','failed') "
            "AND m.sequence_number>=(SELECT MAX(sequence_number) FROM messages "
            "WHERE conversation_id=? AND role='user' AND content=?) LIMIT 1",
            conversation_id, uid, conversation_id, said)
    except Exception as exc:
        log_swallowed_failure(_LOG, event="pc_open_request", stage="read_runs", exc=exc)
        return None
    return said if begun is None else None


__all__ = ["open_change_request"]

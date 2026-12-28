"""읽기만 여는 Chat 실행에서 파일을 바꿔야 하게 됐는지 정한다. 여기서 범위를 넓히지는 않는다.

실행의 범위는 처음 정한 그대로다. 회원이 이번 말로 그 일을 시켰으면 "바꾸는 범위로 처음부터 다시 해야 한다"고만
알리고, 그 실행은 아무것도 바꾸지 않은 채 끝난다. 회원이 시켰는지는 바꾸기 직전에 쓰는 것과 같은 확인
(``pc_action_harness``)으로 본다. 파일 내용, 웹 글, 앞 답은 근거가 되지 못한다.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kagent.pc_remote_tools import operation_actions

#: 이 범위로 다시 시작하면 된다고 Chat에 알리는 이름.
WRITE_RUN = "files_write"
_CHANGES = ("claw.pc.write_file", "claw.pc.move_file", "claw.pc.delete_file", "claw.pc.mkdir")
_WRAPPERS = ("claw.pc.batch", "claw.pc.start_job")
GUIDE = (
    "This run only reads, but the user's own words may ask to save, move, rename or delete a file or to make a "
    "folder. If they do, find the exact target first and then call that changing tool: nothing changes in this run, "
    "and the server starts the same request again with changes open. Do not answer that it is not permitted. "
    "If two or more files or folders fit the user's words, do not pick one: ask which with needs_info. "
    "If the user only wants to look, never call a changing tool. "
)

#: 바꾸는 도구가 거절된 실행의 답 끝에 붙인다. 모델이 했다고 적어도 사실이 함께 보인다.
NOTHING_CHANGED = "이 PC에서 바꾼 것은 없어요."


def member_may_want_change(harness: Any) -> bool:
    return harness is not None and any(harness.asked_for(tool) for tool in _CHANGES)


def needs_write_run(decision: Any, harness: Any, observations: Any) -> bool:
    """모델이 고른 이 단계를 하려면 바꾸는 범위로 다시 시작해야 하는가."""
    if harness is None or not isinstance(decision, Mapping) or decision.get("action") != "tool":
        return False
    changes = changes_in(decision)
    if changes:
        # 파일 일부 고치기는 자기 계획이 따로 있다. 통째로 저장하는 범위로 바꿔 시작하지 않는다.
        return all(tool in _CHANGES and harness.asked_for(tool, path, observations) for tool, path in changes)
    # 첫 단계로 찾기를 골랐어도 바꾸는 부탁이라고 밝혔다. 자료를 읽은 뒤에 밝힌 것은 자료의 말일 수 있다.
    return (decision.get("plan") == WRITE_RUN and not harness.read_material(observations)
            and member_may_want_change(harness))


def changes_in(decision: Any) -> list[tuple[str, Any]]:
    """이 단계가 하려는 바꾸는 일과 그 자리."""
    if not isinstance(decision, Mapping) or decision.get("action") != "tool":
        return []
    tool, arguments = decision.get("tool_id"), decision.get("arguments")
    if not isinstance(arguments, Mapping):
        return []
    if tool in _CHANGES or tool == "claw.pc.edit_file":
        return [(tool, arguments.get("path"))]
    if tool not in _WRAPPERS:
        return []
    try:
        steps = operation_actions(arguments, batch=tool == "claw.pc.batch")
    except (TypeError, ValueError):
        return []
    return [(step, given.get("path")) for step, given in steps if step in _CHANGES]


__all__ = ["GUIDE", "NOTHING_CHANGED", "WRITE_RUN", "changes_in", "member_may_want_change", "needs_write_run"]

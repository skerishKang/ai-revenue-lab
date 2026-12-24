"""달력이 맡은 차례의 답을 만든다. 맡을지는 native_calendar_turn 이 정한다."""
from __future__ import annotations

import hashlib

from .native_calendar_adapter import NativeCalendarAdapterError, execute_native_calendar_plan

# 되묻는 말. 답을 받아 앞 요청과 합치는 쪽(native_calendar_turn)도 이 값과 견준다.
ASK_DATE = "일정 날짜를 더 구체적으로 알려주세요."
ASK_START = "시작 시간을 알려주세요."
ASK_TITLE = "일정 제목을 알려주세요."
ASK_RANGE = "조회할 일정 범위(예: 오늘/이번 주/다음 주)를 알려주세요."
ASK_HALF = "오전인가요, 오후인가요?"
ASK_PAST = "이미 지난 때라 등록하지 않았습니다. 언제로 할까요?"
ASK_MIDNIGHT = (
    "밤 12시 무렵은 어느 날인지 헷갈릴 수 있습니다. 날짜와 시각을 \"12월 25일 오전 0시\"처럼 알려주세요.")
ASK_ZONE = "시간대(예: Asia/Seoul)를 먼저 알려주세요."
ASK_VALID_ZONE = "유효한 시간대를 알려주세요."
# 등록했다는 말의 앞부분. 바로 뒤에 온 "4시로 바꿔줘"가 이 일정을 가리키는지 볼 때도 쓴다.
REGISTERED = "일정을 등록했습니다: "
CHANGE_GUIDE = (
    "대화에서는 일정을 지우거나 바꿀 수 없어 그대로 두었습니다. "
    "왼쪽 메뉴의 \"캘린더\"를 열고 일정을 누르면 수정하거나 삭제할 수 있습니다.")


async def try_native_calendar_chat(request, store, uid, messages, timezone_name=None, turn_key=None):
    """Best-effort native Calendar execution for a clearly local calendar request."""
    from .native_calendar_turn import calendar_turn
    from .native_calendar_when import when_text

    # 유틸 요청은 부르는 쪽이 calendar_turn 으로 먼저 걸러 여기에 오지 않는다.
    turn = calendar_turn(messages, timezone_name=timezone_name, util_scope=None)
    text, plan = turn.text, turn.plan or {"op": "none"}
    if plan.get("op") == "none":
        return None
    if plan.get("op") == "clarify":
        return {"answer": plan.get("question", ""), "answer_status": "needs_clarification", "tool": "native_calendar"}

    if plan.get("op") == "guide":
        return {"answer": plan["answer"], "answer_status": "answered_with_native_calendar", "tool": "native_calendar"}

    if turn_key is None:
        turn_seed = "|".join(str(v) for v in (uid, text))
        turn_key = "chat-" + hashlib.sha256(turn_seed.encode("utf-8")).hexdigest()[:16]
    if store is None:
        raise NativeCalendarAdapterError("calendar_store_unavailable", "Calendar storage is unavailable", 503)
    result = await execute_native_calendar_plan(request, store, uid, plan, turn_key=turn_key)
    if result.get("operation") == "read":
        items = result.get("items", [])
        if not items:
            answer = "그 기간에 저장된 일정이 없습니다."
        else:
            lines = [f"- {item.get('title')} ({when_text(item, timezone_name)})" for item in items]
            answer = "일정 " + str(len(items)) + "건입니다:\n" + "\n".join(lines)
    elif result.get("operation") == "create_appointment":
        apt = result.get("appointment", {})
        answer = f"{REGISTERED}{apt.get('title')} ({when_text(apt, timezone_name)})"
    else:
        answer = str(result)
    return {"answer": answer, "answer_status": "answered_with_native_calendar", "native_calendar": result}

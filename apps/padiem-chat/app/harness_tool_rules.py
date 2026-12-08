"""#9615: harness tool-use rules for turns that carry tools.

The rules are rendered into the trusted dispatch context only when a turn
actually carries tools, so a plain question keeps its previous bytes. The
turn-end status is a small closed footer the model is asked to place at the
very end of its answer; the parser here is the single reader the next
surface change will consume.
"""
from __future__ import annotations

import re
from typing import Any

HARNESS_RULES_VERSION = "padiem-harness-tool-rules.v1"

# Short, explicit rules. Korean and English are both carried because the
# dispatcher may send either; the meaning is identical.
HARNESS_TOOL_RULES = (
    "[도구 사용 규칙]\n"
    "1. 마지막 수정 뒤 확인: 무엇을 바꾸는 작업은 마지막 수정 뒤 결과를 다시 확인한다"
    "(다시 읽기 또는 실행 결과 확인). 확인을 못 했으면 '확인 못 함'이라고 쓴다. "
    "'도구가 오류를 안 냈다'는 완료 근거로 쓰지 않는다. 결과(파일 내용·실행 출력)를 "
    "확인한 것을 근거로 쓴다.\n"
    "2. 최종 보고로 끝내기: 매 턴은 최종 보고로 끝낸다(한 것 / 확인 결과 / 남은 일). "
    "그리고 상태 하나를 분명히 남긴다: 완료 / 진행 중(다음 단계) / 확인 필요(무엇을).\n"
    "3. 오류·한도 뒤 복구: 오류나 한도에 걸리면 같은 턴에서 한 번은 다른 방법을 시도한다. "
    "그래도 안 되면 막힌 곳과 진행 상황을 남기고 멈춘다(사람이 '계속'만 치면 이어갈 수 있게).\n"
    "4. 셸은 한 번에 한 가지: 셸 한 줄에 여러 일을 길게 잇지 않는다. 파일 읽기·쓰기·고치기·찾기는 "
    "전용 도구(pc_read·pc_write·pc_edit·pc_search 등)를 먼저 쓰고, 셸은 실행(프로그램·시험·git)에만 "
    "한 번에 한 가지씩 쓰고 종료 코드와 오류 출력을 확인한다.\n"
    "5. 여러 단계 작업은 할 일 목록을 먼저 세우고 진행한다.\n"
    "6. 한도 직전 인계: 도구 호출 한도나 시간 한도에 가까워지면 진행 상황(한 것·남은 것·다음 단계)을 먼저 남긴다.\n"
    "7. 턴 끝 상태 형식: 답변 맨 마지막 줄에 아래 중 하나만 쓴다.\n"
    "   [턴상태: 완료]\n"
    "   [턴상태: 진행중] 다음 단계: <한 줄>\n"
    "   [턴상태: 확인필요] 무엇을: <한 줄>\n"
    "   [Tool rules]\n"
    "1. Verify after the last edit: re-read or check the execution result after the "
    "final change before finishing. If you could not verify, say so ('not verified'). "
    "Never treat 'the tool reported no error' as proof of completion; cite the "
    "checked result (file contents or execution output).\n"
    "2. End every turn with a final report (done / verified / remaining) and one clear "
    "state: complete / in progress (next step) / needs confirmation (what).\n"
    "3. On error or limit: try a different approach once in the same turn. If that still "
    "fails, record where you are stuck and stop so the person can continue by saying so.\n"
    "4. One shell step at a time: do not chain many jobs into one shell line. Prefer the "
    "dedicated file tools (pc_read, pc_write, pc_edit, pc_search) for reading, writing, "
    "editing and searching; use the shell only to run programs, tests and git, one job "
    "per call, and check the exit code and error output.\n"
    "5. For multi-step work, list the steps first, then work through them.\n"
    "6. Near a tool or time limit, leave a handover note first (done / remaining / next step).\n"
    "7. End-of-turn status line (exactly one, as the last line):\n"
    "   [turn-status: complete]\n"
    "   [turn-status: in-progress] next: <one line>\n"
    "   [turn-status: needs-confirmation] what: <one line>"
)

TURN_STATUS_COMPLETE = "complete"
TURN_STATUS_IN_PROGRESS = "in_progress"
TURN_STATUS_NEEDS_CONFIRMATION = "needs_confirmation"
TURN_STATUS_VALUES = frozenset({
    TURN_STATUS_COMPLETE,
    TURN_STATUS_IN_PROGRESS,
    TURN_STATUS_NEEDS_CONFIRMATION,
})

# The footer is the last non-empty line. Both the Korean surface form and the
# English wire form are accepted; the detail after the colon is free text.
_TURN_STATUS_RE = re.compile(
    r"^\s*\[턴상태\s*:\s*(완료|진행중|확인필요)\]\s*(.*)$"
    r"|^\s*\[turn-status\s*:\s*(complete|in-progress|needs-confirmation)\]\s*(.*)$",
    re.IGNORECASE,
)
_KO_STATUS = {
    "완료": TURN_STATUS_COMPLETE,
    "진행중": TURN_STATUS_IN_PROGRESS,
    "확인필요": TURN_STATUS_NEEDS_CONFIRMATION,
}
_EN_STATUS = {
    "complete": TURN_STATUS_COMPLETE,
    "in-progress": TURN_STATUS_IN_PROGRESS,
    "needs-confirmation": TURN_STATUS_NEEDS_CONFIRMATION,
}


def turn_status_fields(answer: Any) -> dict[str, Any]:
    """Done-frame fields for the turn-end status (empty when unknown)."""

    parsed = parse_turn_status(answer)
    if not parsed["found"]:
        return {}
    fields: dict[str, Any] = {"turn_status": parsed["status"]}
    if parsed["detail"]:
        fields["turn_status_detail"] = parsed["detail"]
    return fields


def parse_turn_status(answer: Any) -> dict[str, Any]:
    """Read the turn-end status footer from a finished answer.

    Only the last non-empty line may carry the footer. Returns a closed
    shape: ``{"status": ..., "detail": ..., "found": bool}`` where status is
    one of complete / in_progress / needs_confirmation, or ``unknown`` when
    no footer is present.
    """

    if not isinstance(answer, str):
        return {"status": "unknown", "detail": "", "found": False}
    lines = [line for line in answer.splitlines() if line.strip()]
    if not lines:
        return {"status": "unknown", "detail": "", "found": False}
    match = _TURN_STATUS_RE.match(lines[-1].strip())
    if not match:
        return {"status": "unknown", "detail": "", "found": False}
    if match.group(1):
        status = _KO_STATUS[match.group(1)]
        detail = (match.group(2) or "").strip()
    else:
        status = _EN_STATUS[match.group(3).lower()]
        detail = (match.group(4) or "").strip()
    return {"status": status, "detail": detail[:500], "found": True}  # tier-limit-keep: 3 bound the footer detail echo


# ── automatic continuation guard ─────────────────────────────────────────────
# A system-injected continuation turn is never a user turn. The server counts
# consecutive system continuations and stops at a small ceiling so a stuck
# loop cannot spin forever; every injected message is recorded with a system
# marker so it never mixes with the person's own words.

MAX_AUTO_CONTINUATIONS = 3  # tier-limit-keep: 6 bound consecutive system continuations
AUTO_CONTINUATION_MARKER = "[시스템 이어가기]"
_AUTO_CONTINUATION_PREFIX = AUTO_CONTINUATION_MARKER


def is_auto_continuation_message(message: Any) -> bool:
    """True when a stored message is a system-injected continuation."""

    if not isinstance(message, dict):
        return False
    content = message.get("content")
    return isinstance(content, str) and content.lstrip().startswith(_AUTO_CONTINUATION_PREFIX)


def count_trailing_auto_continuations(messages: Any) -> int:
    """Count consecutive system continuations at the tail of the thread."""

    if not isinstance(messages, (list, tuple)):
        return 0
    count = 0
    for message in reversed(messages):
        if is_auto_continuation_message(message):
            count += 1
        else:
            break
    return count


def auto_continuation_allowed(messages: Any) -> bool:
    """Whether one more system continuation may be injected."""

    return count_trailing_auto_continuations(messages) < MAX_AUTO_CONTINUATIONS


def make_auto_continuation_message(note: str) -> dict[str, str]:
    """Build the single marked system message a continuation turn carries."""

    clean = " ".join(str(note or "").split())[:500]  # tier-limit-keep: 3 bound the injected note
    return {
        "role": "system",
        "content": f"{AUTO_CONTINUATION_MARKER} {clean}".strip(),
    }


__all__ = [
    "AUTO_CONTINUATION_MARKER",
    "HARNESS_RULES_VERSION",
    "HARNESS_TOOL_RULES",
    "MAX_AUTO_CONTINUATIONS",
    "TURN_STATUS_COMPLETE",
    "TURN_STATUS_IN_PROGRESS",
    "TURN_STATUS_NEEDS_CONFIRMATION",
    "TURN_STATUS_VALUES",
    "auto_continuation_allowed",
    "count_trailing_auto_continuations",
    "is_auto_continuation_message",
    "make_auto_continuation_message",
    "parse_turn_status",
    "turn_status_fields",
]

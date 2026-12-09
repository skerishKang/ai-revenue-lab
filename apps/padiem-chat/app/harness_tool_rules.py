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

from .feature_usage import AUTO_CONTINUATION, record_for_request

HARNESS_RULES_VERSION = "padiem-harness-tool-rules.v1"

# Short, explicit rules in one language only. The wire status form is the
# English one; the Korean form stays readable for older answers.
HARNESS_TOOL_RULES = (
    "[Tool rules]\n"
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


def strip_turn_status_footer(answer: Any) -> str:
    """Return the answer without its turn-status footer line.

    The footer is machine-readable only: it must never reach the stored
    conversation body or the rendered answer. Only a footer on the last
    non-empty line is removed; anything else stays untouched.
    """

    if not isinstance(answer, str):
        return ""
    lines = answer.splitlines()
    for index in range(len(lines) - 1, -1, -1):
        if not lines[index].strip():
            continue
        if _TURN_STATUS_RE.match(lines[index].strip()):
            del lines[index]
        break
    return "\n".join(lines).rstrip()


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

MAX_AUTO_CONTINUATIONS = 3  # tier-limit-keep: 2 bound consecutive system continuations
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


async def fire_auto_continuation(
    request: Any,
    answer_parts: list[str],
    round_messages: list[dict[str, str]],
    *,
    round_text: str,
    round_fields: dict[str, Any],
    continuations_done: int,
    may_continue: bool,
) -> tuple[int, list[str], bool]:
    """자동 이어가기를 한 번 발동한다(#9659, #9679 기록 포함).

    호출부가 계산한 ``may_continue``가 참일 때만 횟수를 올리고 기록하며, 답
    조각을 정리하고 메시지 두 개를 붙인다. 발동하면 (새 횟수, 새 답 조각,
    True)을, 아니면 (원래 횟수, 원래 답 조각, False)을 돌려준다.
    """

    if not may_continue:
        return continuations_done, answer_parts, False
    continuations_done += 1
    await record_for_request(request, AUTO_CONTINUATION)
    answer_parts = [strip_turn_status_footer("".join(answer_parts)), "\n\n"]
    round_messages.append({"role": "assistant", "content": strip_turn_status_footer(round_text)})
    round_messages.append(make_auto_continuation_message(round_fields.get("turn_status_detail") or "이전 답변에서 멈춘 다음 단계를 이어서 진행하세요"))
    return continuations_done, answer_parts, True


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
    "fire_auto_continuation",
    "is_auto_continuation_message",
    "make_auto_continuation_message",
    "parse_turn_status",
    "strip_turn_status_footer",
    "turn_status_fields",
]

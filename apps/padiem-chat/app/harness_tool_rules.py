"""#9615: harness tool-use rules for turns that carry tools.

The rules are rendered into the trusted dispatch context only when a turn
actually carries tools, so a plain question keeps its previous bytes. The
turn-end status is a small closed footer the model is asked to place at the
very end of its answer; the parser here is the single reader the next
surface change will consume.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

HARNESS_RULES_VERSION = "padiem-harness-tool-rules.v1"

# Short, explicit rules in one language only. The wire status form is the
# English one; the Korean form stays readable for older answers.
# #9615: verify-after-edit, final-report and handover wording lives in the
# shared dispatch pre-instruction and only travels when a caller asks for it.
# Chat never does (#10585): its call either answers or picks one tool.
HARNESS_TOOL_RULES = (
    "[Tool rules]\n"
    "1. If you could not verify, say so ('not verified'). "
    "Never treat 'the tool reported no error' as proof of completion; cite the "
    "checked result (file contents or execution output).\n"
    "2. End every turn with one clear state: complete / in progress (next step) / "
    "needs confirmation (what).\n"
    "3. On error or limit: try a different approach once in the same turn. If that still "
    "fails, record where you are stuck and stop so the person can continue by saying so.\n"
    "4. One step at a time: one job per tool call.{files}\n"
    "5. For multi-step work, list the steps first, then work through them.\n"
    "6. End-of-turn status line (exactly one, as the last line):\n"
    "   [turn-status: complete]\n"
    "   [turn-status: in-progress] next: <one line>\n"
    "   [turn-status: needs-confirmation] what: <one line>"
)

# Only the tools this turn really offers are named; a name the model was not given
# sends it to a tool that does not exist. A Chat turn has no shell tool.
_FILE_TOOLS = (
    ("files_list", "to see what is in a folder"),
    ("files", "to find and read files"),
    ("files_write", "to save, move or delete a file"),
    ("files_edit", "to change part of a file"),
)
_FILE_TOOLS_WITH_WRITE = (
    ("files_list", "to see what is in a folder (choose files_write if the request ends with changing a file)"),
    ("files", "to find and read files (choose files_write if the request ends with changing a file)"),
    ("files_write", "to save, rename, move or delete a file, finding or reading it first if needed"),
    ("files_edit", "to change part of a file"),
)


def harness_tool_rules(tool_names: Iterable[str]) -> str:
    """The tool rules for a turn that offers these tools."""
    offered = set(tool_names)
    table = _FILE_TOOLS_WITH_WRITE if "files_write" in offered else _FILE_TOOLS
    named = ", ".join(f"{name} {use}" for name, use in table if name in offered)
    return HARNESS_TOOL_RULES.replace("{files}", f" For files on the user's PC use {named}." if named else "")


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


__all__ = [
    "HARNESS_RULES_VERSION",
    "HARNESS_TOOL_RULES",
    "harness_tool_rules",
    "TURN_STATUS_COMPLETE",
    "TURN_STATUS_IN_PROGRESS",
    "TURN_STATUS_NEEDS_CONFIRMATION",
    "TURN_STATUS_VALUES",
    "parse_turn_status",
    "strip_turn_status_footer",
    "turn_status_fields",
]

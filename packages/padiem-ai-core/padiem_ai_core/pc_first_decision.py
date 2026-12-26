"""The one step the Chat model already chose, on its way to the Engine's own step rules.

Only looking is ever carried: which drives a PC has, what one folder holds, files whose name holds
a text, and one file to read. It is a proposal by the Chat server, never a grant. The Engine puts
it through the same scope, argument and folder checks as a step of its own, and chooses for itself
when it does not pass.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .pc_plain_listing import parse_plain_listing

FIRST_DECISION_ARGUMENTS = {
    "claw.pc.query_drives": frozenset(),
    "claw.pc.list_files": frozenset({"path"}),
    "claw.pc.search_files": frozenset({"path", "query"}),
    "claw.pc.read_file": frozenset({"path"}),
}


def parse_pc_first_decision(value: Any) -> dict[str, Any]:
    """The closed step, or ValueError. Nothing is repaired and nothing is filled in."""
    if not isinstance(value, Mapping) or set(value) - {"plain"} != {"tool_id", "arguments"}:
        raise ValueError("invalid first PC decision")
    tool_id, arguments = value["tool_id"], value["arguments"]
    if (not isinstance(tool_id, str) or tool_id not in FIRST_DECISION_ARGUMENTS
            or not isinstance(arguments, Mapping) or set(arguments) != FIRST_DECISION_ARGUMENTS[tool_id]
            or any(not isinstance(item, str) or not item.strip() or not item.isprintable()
                   for item in arguments.values())):
        raise ValueError("invalid first PC decision")
    decision = {"tool_id": tool_id, "arguments": dict(arguments)}
    if "plain" in value:
        # The member wanted the names and nothing else: the server writes them from the result.
        if tool_id == "claw.pc.read_file":
            raise ValueError("a file is not a list of names")
        decision["plain"] = parse_plain_listing(value["plain"])
    return decision


__all__ = ["FIRST_DECISION_ARGUMENTS", "parse_pc_first_decision"]

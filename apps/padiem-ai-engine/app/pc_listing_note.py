"""One record line saying why a plain listing was left to the model (#10515).

Only the reason and the result shape enter the line: no file name, path,
PC name or question text is ever written into it.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from padiem_ai_core.pc_command_ending import TERMINATIONS

_FIELDS = (
    "ok", "truncated", "has_more", "execution_confirmed", "termination",
    "exit_code", "skipped_folders", "entry_count", "offset", "total",
)
#: Written only when it is there: the page came without the PC's own numbers.
_UNPROVEN = "page_unproven"


def _field_value(name: str, value: Any) -> str:
    if value is True:
        return "True"
    if value is False:
        return "False"
    if value is None:
        return "None"
    if type(value) is int:
        return str(value)
    if name == "termination" and isinstance(value, str) and value in TERMINATIONS:
        return value
    return type(value).__name__


def listing_note(plain, refusal, observations) -> str:
    """Name the reason a plain listing did not answer from the server, plus its shape."""
    if not plain:
        return "listing=not_marked"
    if refusal is not None:
        return "listing=refused"
    try:
        count = len(observations)
    except TypeError:
        count = 0
    if count != 1:
        return f"listing=steps count={count}"
    first = observations[0]
    output = first.get("output") if isinstance(first, Mapping) else None
    if not isinstance(output, dict):
        return "listing=result shape=" + type(output).__name__
    parts = ["listing=result"]
    for name in _FIELDS:
        parts.append(name + "=" + _field_value(name, output.get(name)))
    if output.get(_UNPROVEN) is True:
        parts.append(_UNPROVEN + "=True")
    items = output.get("items")
    parts.append("items=" + (str(len(items)) if isinstance(items, list) else type(items).__name__))
    return " ".join(parts)

"""One record line saying why a plain listing was left to the model (#10515).

Only the reason and the result shape enter the line: no file name, path,
PC name or question text is ever written into it.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

_FIELDS = (
    "ok", "truncated", "has_more", "execution_confirmed", "termination",
    "exit_code", "skipped_folders", "entry_count", "offset", "total",
)


def _field_value(name: str, value: Any) -> str:
    if value is True:
        return "True"
    if value is False:
        return "False"
    if value is None:
        return "None"
    if type(value) is int:
        return str(value)
    if name == "termination" and value == "exited":
        return "exited"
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
    items = output.get("items")
    parts.append("items=" + (str(len(items)) if isinstance(items, list) else type(items).__name__))
    return " ".join(parts)

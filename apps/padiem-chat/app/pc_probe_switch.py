"""One switch for every place the server asks a PC something on its own.

The server does not ask a PC anything unless a person or a command did: no readiness
round, no status file download, no scheduled update round. ``MESH_QUEUE_PC_PROBE`` set to
``1``, ``true`` or ``on`` brings the old rounds back; unset or any other value is the new
behaviour. The executor reads the same name from its own environment.
"""
from __future__ import annotations

from typing import Any

PC_PROBE_SWITCH = "MESH_QUEUE_PC_PROBE"


def pc_probe_enabled(env: Any) -> bool:
    getter = getattr(env, "get", None)
    value = getter(PC_PROBE_SWITCH, "") if callable(getter) else ""
    return isinstance(value, str) and value.strip().lower() in {"1", "true", "on"}


__all__ = ["PC_PROBE_SWITCH", "pc_probe_enabled"]

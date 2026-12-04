"""Extract the typed text value from a desktop dispatch."""
from __future__ import annotations

def _desktop_dispatch_text(dispatch: "OracleMeshDispatch") -> str | None:
    """The typed value for a type op, and only from the claim that carried it.

    A missing value is None: the caller refuses the op rather than typing the
    marker or a value remembered from an earlier dispatch.
    """
    try:
        from .local_agent_meshcentral_desktop_port import parse_desktop_op

        op, _arg = parse_desktop_op(dispatch.command_text or "")
    except Exception:
        return None
    if op != "type":
        return None
    text = dispatch.desktop_text
    return text if isinstance(text, str) and text else None

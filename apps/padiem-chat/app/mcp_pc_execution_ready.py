"""One MCP PC preflight verdict shared by pc_devices and executable tools.

This only explains the existing gates. It never creates a Mesh grant or selects
an owner/device. A checked active owner pairing is the grant at the existing
chat_pc_drive._check_mesh_grant boundary.
"""
from __future__ import annotations

from typing import Any


async def pc_execution_denial(
    request: Any, *, session: Any, owner_id: str, device_id: str,
    context: Any, check_mesh_grant: Any,
) -> str | None:
    """Return a closed failure code, or None when all execution checks pass."""
    if not context.selected_confirmed:
        return "selected_device_unconfirmed"
    if not context.tool_available:
        return "pc_tool_unavailable"
    if context.execution_device_id != device_id:
        return "execution_device_mismatch"
    denied: list[str] = []
    permitted = await check_mesh_grant(
        request, session, device_id=device_id, owner_ref=owner_id,
        denied_reason=denied,
    )
    if not permitted:
        return denied[0] if denied else "mesh_grant_unavailable"
    return None

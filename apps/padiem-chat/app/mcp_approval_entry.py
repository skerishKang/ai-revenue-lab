"""#10306: one public entry address for a pending PC-work approval.

The address carries only the approval id. A guest is sent through the existing
common login with the existing same-origin login-return cookie; the signed-in
browser lands on the Chat screen with that approval selected. Opening the
address never decides anything.
"""
from __future__ import annotations

import re

from starlette.responses import RedirectResponse

from .auth_routes import current_user_id

MCP_APPROVAL_ENTRY_PATH = "/approval/{approval_id}"
MCP_APPROVAL_ENTRY_PREFIX = "/approval/"
APPROVAL_SCREEN_PARAM = "approval_id"
_APPROVAL = re.compile(r"mcpa_[0-9a-f]{32}\Z")
_NO_STORE = {"Cache-Control": "no-store, max-age=0", "Pragma": "no-cache"}


def approval_screen_target(approval_id: str) -> str:
    """The Chat screen address: the approval id and the mark that it came from here.

    The mark is always present, so the screen never sends the browser back to
    this address again.
    """
    return "/?" + APPROVAL_SCREEN_PARAM + "=" + approval_id + "&approval_entry=1"


async def mcp_approval_entry(request):
    approval_id = request.path_params.get("approval_id")
    if not isinstance(approval_id, str) or not _APPROVAL.fullmatch(approval_id):
        return RedirectResponse("/", status_code=302, headers=_NO_STORE)
    target = approval_screen_target(approval_id)
    if current_user_id(request):
        return RedirectResponse(target, status_code=302, headers=_NO_STORE)
    if getattr(request.app.state, "shared_login_flow", None) is not None:
        from .shared_login_flow import set_login_return_cookie

        response = RedirectResponse("/auth/shared/start", status_code=302, headers=_NO_STORE)
        set_login_return_cookie(response, MCP_APPROVAL_ENTRY_PREFIX + approval_id)
        return response
    return RedirectResponse(target, status_code=302, headers=_NO_STORE)


__all__ = [
    "APPROVAL_SCREEN_PARAM",
    "MCP_APPROVAL_ENTRY_PATH",
    "MCP_APPROVAL_ENTRY_PREFIX",
    "approval_screen_target",
    "mcp_approval_entry",
]

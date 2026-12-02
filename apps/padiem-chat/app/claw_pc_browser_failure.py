"""A browser step that ended non-zero still carries the PC's own reason.

The browser child refuses with exit code 1 (no Chrome or Edge, no Node.js, a
rejected address). The console reports that exit, so the queue records the
step as failed. Reading the stored answer of that step is what turns "result
unavailable" into the stage and the reason a caller can act on.
"""
from __future__ import annotations

import json

from padiem_ai_core.pc_browser_failure import failed_browser_step_code


def failed_browser_dispatch(dispatch) -> bool:
    """A finished browser step whose console reported a non-zero exit."""
    return (isinstance(dispatch, dict) and dispatch.get("state") == "failed"
            and dispatch.get("termination") == "exited"
            and type(dispatch.get("exit_code")) is int and dispatch["exit_code"] != 0)


async def failed_browser_code(store, uid, dispatch, op) -> str:
    """The closed reason of a failed browser step, from its verified original."""
    from .claw_pc_browser_routes import BrowserReceiptError, public_browser_receipt

    try:
        receipt = await public_browser_receipt(store, uid, dispatch, op)
    except BrowserReceiptError as exc:
        # Output that is not the child's JSON answer never came from the child.
        if exc.code != "browser_original_json_invalid":
            raise
        receipt = None
    text = None if receipt is None else json.dumps(receipt, ensure_ascii=False)
    return failed_browser_step_code(dispatch, dispatch_id=dispatch.get("dispatch_id"),
                                    run_id=dispatch.get("run_id"), text=text)


__all__ = ["failed_browser_code", "failed_browser_dispatch"]

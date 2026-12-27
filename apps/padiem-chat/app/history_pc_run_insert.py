"""Build the new-run row inserted in the same batch as a Chat PC question."""
from __future__ import annotations

from .history_ids import _run_history_id


def pc_run_insert(*, user_id: str, run_id: str, action: str, title: str,
                  conversation_id: str, workspace_id: str, now: str) -> tuple[str, tuple]:
    """The pending claw_run_history insert for one newly staged Chat PC turn."""
    return (
        "INSERT INTO claw_run_history "
        "(id,user_id,run_id,channel,action,title,status,created_at,updated_at,conversation_id,workspace_id) "
        "VALUES (?,?,?,'web',?,?,?,?,?,?,?)",
        (_run_history_id(), user_id, run_id, action, title, "pending", now, now,
         conversation_id, workspace_id),
    )

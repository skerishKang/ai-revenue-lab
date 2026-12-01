"""Which saved conversations are Claw threads.

The sidebar labels a saved conversation as a Claw thread when it holds a
completed Claw turn, and that label decides which screen the conversation opens
on. It used to look for the turn among the owner's newest runs, so an account
whose newest runs were all PC work found none and lost every label. This module
answers the question for exactly the conversations on screen.
"""
from __future__ import annotations

from typing import Any

from .history_conversation_page import CONVERSATION_PAGE_MAX
from .history_errors import HistoryError
from .history_ids import validate_conversation_id
from .history_rows import _run_history_public

#: The newest run of one conversation that makes it a Claw thread: a completed
#: turn from the web, either a general Claw turn or one titled as Claw's. The
#: screen applies the same rule to the rows it receives.
#:
#: The unary plus on ``status`` keeps the planner on the conversation's own
#: index. Without it the (user_id, status, created_at) index looks just as good
#: to the planner, and that one walks every completed run of the owner to find
#: the few that belong to this conversation. The status is still read from the
#: conversation index, so only rows that pass it are fetched.
_NEWEST_THREAD_RUN = (
    "SELECT * FROM (SELECT run_id, channel, action, title, status, created_at, updated_at, "
    "result_summary, artifact_document_id, artifact_filename, artifact_media_type, conversation_id "
    "FROM claw_run_history WHERE user_id=? AND conversation_id=? AND +status='completed' "
    "AND channel='web' AND (action='general' OR substr(title, 1, 5)='Claw:') "
    "ORDER BY created_at DESC LIMIT 1)"
)


async def claw_thread_runs(store: Any, user_id: str, conversation_ids: list[str]) -> list[dict[str, Any]]:
    """For each named conversation, the run that makes it a Claw thread, if it has one.

    At most one row per conversation, newest first, in one statement. Every
    branch is narrowed to the owner, so another owner's conversation yields no
    row, exactly as one that does not exist. The work follows the conversations
    asked about, not how much other work the account has done.
    """
    if not isinstance(user_id, str) or not user_id:
        raise HistoryError("user_id is required")
    wanted: list[str] = []
    for value in conversation_ids:
        conversation_id = validate_conversation_id(value)
        if conversation_id is None:
            raise HistoryError("conversation_id is required")
        if conversation_id not in wanted:
            wanted.append(conversation_id)
    if len(wanted) > CONVERSATION_PAGE_MAX:
        raise HistoryError("too many conversations for one read")
    if not wanted:
        return []
    rows = await store._all(
        " UNION ALL ".join(_NEWEST_THREAD_RUN for _ in wanted),
        *(value for conversation_id in wanted for value in (user_id, conversation_id)),
    )
    rows.sort(key=lambda row: str(row.get("created_at") or ""), reverse=True)
    return [_run_history_public(row) for row in rows]

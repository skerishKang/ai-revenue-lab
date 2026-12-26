"""What a permanently deleted conversation leaves behind in other tables.

Deleting a conversation for good removes its messages, but rows kept for other
reasons still carried its words: a run's title and result preview, a paused
approval's request, a produced file's name. The callers that remove the
conversation row run these statements in the same batch, after that delete.

* Nothing here runs for a conversation that still has its row, so the trash
  keeps everything and a restored conversation reads as before. A failed batch
  changes nothing, and the next attempt computes the same statements again.
* Rows stay; only their text goes. The run id refuses a repeated run, and the
  status, action, dates and links serve usage counts and work still running.
* Every statement names both the conversation and its owner.

A cleared run is recognised by its title (``RUN_TEXT_CLEARED`` in
``history_run_summary``). A run that is still working when its conversation goes
may finish and change its status, and the writers use that mark to store no
text again.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any, Iterable

from .history_constants import CONNECTOR_RUN_TITLE_PREFIX, MAX_HISTORY_TITLE_CHARS
from .history_run_summary import PC_RECORDS_LEFT

_CLEARED_TITLE = (
    f"CASE WHEN substr(title,1,{len(CONNECTOR_RUN_TITLE_PREFIX)})='{CONNECTOR_RUN_TITLE_PREFIX}' "
    f"THEN '{CONNECTOR_RUN_TITLE_PREFIX}' ELSE '' END"
)
_CLEAR_RUN = (
    "UPDATE claw_run_history SET title=%s, result_summary=NULL, artifact_filename=NULL WHERE user_id=? "
)

_LINKED = (
    # The PC queue is another service: the run stays marked until it has let go too.
    ("claw_run_history",
     _CLEAR_RUN % f"{_CLEARED_TITLE} || '{PC_RECORDS_LEFT}'" + "AND conversation_id=?"),
    # The stored fingerprint no longer matches, so an open approval cannot be used.
    ("claw_approval_handoff",
     "UPDATE claw_approval_handoff SET trusted_request_json='{}' "
     "WHERE user_id=? AND conversation_id=?"),
    ("orchestration_continuations",
     "UPDATE orchestration_continuations SET request_json='{}', user_text='', "
     "state=CASE WHEN state='active' THEN 'cancelled' ELSE state END "
     "WHERE user_id=? AND conversation_id=?"),
    # Migration 026 removes these with the conversation. Said here too, for a
    # database that does not enforce that cascade.
    ("claw_conversation_artifact_index",
     "DELETE FROM claw_conversation_artifact_index WHERE user_id=? AND conversation_id=?"),
)

#: A Chat turn's run is written right after its answer, without the
#: conversation's id. It is found by what it repeats and by when it was written.
_SAME_TURN = timedelta(minutes=10)
_TITLE_PREFIXES = ("Chat: ", "Claw: ")


def _rows(result: Any) -> list[dict[str, Any]]:
    if isinstance(result, dict):
        result = result.get("results")
    return [dict(row) for row in result] if isinstance(result, (list, tuple)) else []


async def _all(binding: Any, sql: str, *values: Any) -> list[dict[str, Any]]:
    return _rows(await binding.prepare(sql).bind(*values).run())


def _moment(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _is_turn_of(run: dict[str, Any], question: Any, answer: Any, answered_at: Any) -> bool:
    """Whether this run row repeats exactly this question and this answer."""

    title, summary = str(run.get("title") or ""), str(run.get("result_summary") or "").strip()
    written, answered = _moment(run.get("created_at")), _moment(answered_at)
    if not summary or written is None or answered is None or abs(written - answered) > _SAME_TURN:
        return False
    words = " ".join(str(question or "").split())
    return bool(words) and str(answer or "").strip().startswith(summary) and any(
        title == (prefix + words)[:MAX_HISTORY_TITLE_CHARS] for prefix in _TITLE_PREFIXES)


_TURNS = (
    "SELECT a.content AS answer, a.created_at AS answered_at, (SELECT q.content FROM messages q "
    "WHERE q.conversation_id=a.conversation_id AND q.role='user' "
    "AND q.sequence_number<a.sequence_number ORDER BY q.sequence_number DESC LIMIT 1) AS question "
    "FROM messages a "
)


async def _unlinked_run_ids(binding: Any, user_id: str, conversation_id: str) -> list[str]:
    """The owner's runs that repeat a turn of this conversation without naming it.

    A run that a turn of another conversation of the owner matches just as well
    is left alone; it goes when the last conversation holding that turn does.
    """

    turns = await _all(
        binding, _TURNS + "WHERE a.conversation_id=? AND a.role='assistant'", conversation_id)
    moments = [moment for turn in turns if (moment := _moment(turn.get("answered_at")))]
    if not moments:
        return []

    def day(moment: datetime) -> str:
        return moment.strftime("%Y-%m-%dT%H:%M:%S")

    runs = await _all(
        binding,
        "SELECT id, title, result_summary, created_at FROM claw_run_history "
        "WHERE user_id=? AND conversation_id IS NULL AND created_at>=? AND created_at<=? "
        "AND result_summary IS NOT NULL",
        user_id, day(min(moments) - _SAME_TURN), day(max(moments) + _SAME_TURN + timedelta(seconds=1)),
    )
    found: list[str] = []
    for run in runs:
        if not any(_is_turn_of(run, t["question"], t["answer"], t["answered_at"]) for t in turns):
            continue
        written = _moment(run["created_at"])
        others = await _all(
            binding,
            _TURNS + "JOIN conversations c ON c.id=a.conversation_id WHERE c.user_id=? AND c.id<>? "
            "AND c.created_at<=? AND c.updated_at>=? AND a.role='assistant' "
            "AND a.created_at>=? AND a.created_at<=?",
            user_id, conversation_id,
            *(day(written + _SAME_TURN + timedelta(seconds=1)), day(written - _SAME_TURN)),
            *(day(written - _SAME_TURN), day(written + _SAME_TURN + timedelta(seconds=1))),
        )
        if not any(_is_turn_of(run, t["question"], t["answer"], t["answered_at"]) for t in others):
            found.append(str(run["id"]))
    return found


async def leftover_text_statements(
    binding: Any, user_id: Any, conversation_ids: Iterable[str],
) -> list[tuple[str, tuple[Any, ...]]]:
    """Statements to run after the conversations' rows are deleted, in the same batch.

    Call this while the messages still exist. A table an older environment does
    not have yet is left out.
    """

    ids = [str(value) for value in conversation_ids if value]
    if binding is None or not ids or not isinstance(user_id, str) or not user_id:
        return []
    present = {row["name"] for row in await _all(
        binding, "SELECT name FROM sqlite_master WHERE type='table' AND name IN (?,?,?,?)",
        *(table for table, _ in _LINKED))}
    gone = " AND NOT EXISTS (SELECT 1 FROM conversations WHERE id=?)"
    statements: list[tuple[str, tuple[Any, ...]]] = []
    for conversation_id in ids:
        statements.extend(
            (sql + gone, (user_id, conversation_id, conversation_id))
            for table, sql in _LINKED if table in present)
        if "claw_run_history" not in present:
            continue
        unlinked = await _unlinked_run_ids(binding, user_id, conversation_id)
        if unlinked:
            statements.append((
                _CLEAR_RUN % _CLEARED_TITLE + "AND conversation_id IS NULL AND id IN (SELECT value FROM json_each(?))" + gone,
                (user_id, json.dumps(unlinked), conversation_id),
            ))
    return statements


__all__ = ["leftover_text_statements"]

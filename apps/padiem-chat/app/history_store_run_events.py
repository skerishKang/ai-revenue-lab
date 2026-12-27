"""명령·로컬 작업 결과 기록과 상관관계 (O구역 나머지, #7813 H6-2).

`app/history.py`의 `D1HistoryStore`에서 위치만 옮긴 실행 기록의 결과 기록·확정·
상관관계 메서드다. 동작·응답 형식·DB 쿼리 결과는 변하지 않으며, 기존 경로는
`app/history.py`가 `D1HistoryStore`를 조합으로 다시 내보낸다.
이 모듈은 `history.py`도 `history_store_runs.py`도 모듈 수준에서 import 하지 않는다.
"""
from __future__ import annotations

import logging
from typing import Any

from .history_append_reason import APPEND_REASON_SAME_MESSAGE, APPEND_REASON_SUMMARY_GUARD, APPEND_REASON_SUMMARY_SAME, refused as _refused, stored as _stored
from .history_constants import CONNECTOR_RUN_TITLE_PREFIX
from .history_errors import HistoryConflict, HistoryError, HistoryForbidden, HistoryRunTerminal
from .history_ids import _message_id, _run_history_id
from .history_rows import _batch_returned_row, _changed_rows
from .history_store_core import _original_key_message_id
from .history_text import _bounded_text, _now_iso
from .history_run_summary import MAX_RUN_RESULT_SUMMARY_CHARS, RUN_TEXT_CLEARED, _merge_run_result_summaries
from .history_sources import conversation_log_ref, dump_assistant_sources, sources_column_missing
from .history_store_core import StoreCore
from .workspace_storage import _safe_identifier

_LOG = logging.getLogger(__name__)


def _private_store_ready(bucket: Any) -> bool:
    return bucket is not None and callable(getattr(bucket, "put", None))


async def _batch_with_original(
    store: "RunEventStore", statements: list[Any], *, conversation_id: str,
    message_id: str | None = None, source: str | None = None,
    message_chars: int | None = None,
) -> list[dict[str, Any]]:
    """Run one row's batch with its private original staged beside it (#9098).

    A member's bounded preview lands only beside its full original: the original
    is written before the batch and removed again when the row did not land. A
    verified admin row has no preview (`message_chars` None), and a call without
    a message stages nothing, so the statements run exactly as before.
    """
    staged = None
    if message_id is not None and source is not None:
        if _private_store_ready(store.full_context_bucket):
            staged = await store._put_full_message(
                conversation_id, _original_key_message_id(message_id), source,
                preview_limit=message_chars,
            )
        elif message_chars is not None and len(source) > message_chars:
            # No private original store is attached to this host. The row keeps its
            # bounded preview, which every reader already marks as partial, so the PC
            # result is not lost and the missing original stays visible (#9098).
            _LOG.warning("pc result kept as its bounded preview: no private original store")
    keys = [] if staged is None else [(message_id, staged)]
    try:
        return await store.db.batch(statements)
    finally:
        # A landed row keeps its original; an unlanded one leaves nothing behind.
        await store._delete_orphan_full_keys(keys)


class RunEventStore(StoreCore):
    """명령 결과·로컬 작업 상관관계 (O구역 나머지)."""

    async def claim_new_chat_pc_run(
        self, *, user_id: str, run_id: str, workspace_id: str,
    ) -> None:
        """Atomically claim one new Chat PC run id before staging its turn.

        Two screens sending the same choice at once share one deterministic run id.
        The unique run id lets exactly one request create the pending row; the other
        raises HistoryConflict and answers that the choice was already sent.
        """
        workspace = _safe_identifier("workspace_id", workspace_id)
        now = _now_iso()
        result = await self._run(
            "INSERT INTO claw_run_history "
            "(id,user_id,run_id,channel,action,title,status,created_at,updated_at,workspace_id) "
            "VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(run_id) DO NOTHING",
            _run_history_id(), user_id, run_id, "web", "pc_files_query", "PC 작업",
            "pending", now, now, workspace,
        )
        if _changed_rows(result) != 1:
            raise HistoryConflict("PC run already exists")

    async def append_command_result(
        self,
        *,
        user_id: str,
        run_id: str,
        message_id: str,
        command_id: str,
        summary: str,
        content: str,
        status: str,
        preserve_edges: bool = False,
    ) -> bool:
        """#5015 — append one bounded per-command result of a multi-tool-call run.

        A PC tool-call run stores every command it executed, correlated by the
        dispatch's existing ``command_id``. The command's own terminal record
        stays the dispatch row (state/termination/exit_code/result digest) and
        its message row; the run row carries only the aggregate. Individual
        command completion is therefore distinct from overall work completion,
        which only the run's owner may seal through :meth:`seal_run_terminal`.

        No new result store is introduced: the per-command projection is the
        message row the caller already derives from the command identity, and
        the aggregate lives on the existing run row.

        Same structural guarantees as :meth:`append_local_task_result`, scoped
        to the command rather than the run:

        * **Exactly once per command.** The message id is derived by the caller
          from the command identity and the insert is ``INSERT OR IGNORE``
          against the ``messages.id`` primary key, so a repeat append is a
          no-op rather than a second row.
        * **Per-command terminal immutability.** A command that already carries
          a different terminal outcome is refused before any statement is
          issued, so one command can never be rewritten by another outcome.
        * **Aggregate truthfulness.** A command result never seals the run:
          every command result leaves an open run ``running``, whether the
          command completed or failed, so a failed command can still be
          followed by another command or by the model's answer in the same
          turn. The overall terminal status belongs to the run owner's
          settlement after the turn has ended.
        """

        if not isinstance(user_id, str) or not user_id:
            raise HistoryError("user_id is required")
        if not isinstance(run_id, str) or not run_id:
            raise HistoryError("run_id is required")
        if not isinstance(message_id, str) or not message_id or len(message_id) > 128:
            raise HistoryError("message_id must be a bounded safe reference")
        if not isinstance(command_id, str) or not command_id or len(command_id) > 128:
            raise HistoryError("command_id must be a bounded safe reference")
        if status not in ("completed", "failed"):
            raise HistoryError("command result status must be completed or failed")
        # #9098: the bound is the caller's grade. A verified admin row is None, so the
        # whole result is stored; a member keeps the preview and the private original.
        message_chars = await self._history_message_limit(user_id)
        body = _bounded_text(
            content, "local_task_result", max_chars=message_chars, preserve_edges=preserve_edges,
        )
        if message_chars is not None and len(body) > message_chars:
            raise HistoryError("local_task_result is not bounded")
        source = content if preserve_edges else content.strip()
        owned = await self._first(
            "SELECT id, conversation_id, result_summary, status FROM claw_run_history "
            "WHERE run_id=? AND user_id=?",
            run_id, user_id,
        )
        if owned is None:
            raise HistoryForbidden("claw run is not owned by current user")
        conversation_id = owned.get("conversation_id")
        if not isinstance(conversation_id, str) or not conversation_id:
            raise HistoryError("claw run has no originating conversation")
        # The command scope must name a command this owner dispatched inside
        # this run: a result can never be attached to a command of another run
        # or of another owner.
        dispatched = await self._dispatch(
            "get_oracle_mesh_run_command", user_id=user_id, run_id=run_id,
            command_id=command_id)
        if dispatched is None:
            raise HistoryError("claw run command is not dispatched for this run")
        bounded_summary = summary[:MAX_RUN_RESULT_SUMMARY_CHARS]
        already = await self._first(
            "SELECT id, content FROM messages WHERE id=? AND conversation_id=?",
            message_id, conversation_id,
        )
        if already is not None:
            # The command's projection is already durable. The identical result
            # is inert; a different outcome for the same command is refused, so
            # one command can never carry two contradictory results.
            if str(already.get("content") or "") != body:
                raise HistoryError(
                    "claw run command already carries a different terminal result"
                )
            return _refused(APPEND_REASON_SAME_MESSAGE)
        now = _now_iso()
        aggregate_status = "running"
        aggregate_summary = _merge_run_result_summaries(
            owned.get("result_summary"), bounded_summary,
        )
        statements = [
            # The message insert is scoped to a conversation owned by user_id
            # through the conversations join, so a run pointing at someone
            # else's conversation inserts nothing and discloses nothing.
            self.db.prepare(
                "INSERT OR IGNORE INTO messages (id, conversation_id, sequence_number, role, content, created_at) "
                "SELECT ?, c.id, "
                "(SELECT COALESCE(MAX(sequence_number), -1) + 1 FROM messages WHERE conversation_id = c.id), "
                "'assistant', ?, ? FROM conversations c "
                "JOIN claw_run_history r ON r.id = ? "
                "WHERE c.id = ? AND c.user_id = ? AND c.deleted_at IS NULL RETURNING id"
            ).bind(message_id, body, now, str(owned.get("id")),
                   conversation_id, user_id),
            # The aggregate only moves when the command's own message actually
            # landed, so a refused insert can never leave a run claiming a
            # command result that was never stored. A run that is already
            # completed keeps that terminal: a late command result never
            # reopens it.
            self.db.prepare(
                "UPDATE claw_run_history SET status=CASE WHEN status IN ('failed','cancelled','timed_out') "
                "THEN status ELSE ? END, updated_at=?, "
                "result_summary=CASE WHEN status IN ('cancelled','timed_out') THEN result_summary "
                "WHEN status='failed' AND result_summary='pc_read_failed' "
                "THEN result_summary ELSE ? END "
                "WHERE id=? AND status != 'completed' "
                "AND EXISTS (SELECT 1 FROM messages WHERE id=? AND conversation_id=?)"
            ).bind(aggregate_status, now, aggregate_summary, str(owned.get("id")),
                   message_id, conversation_id),
        ]
        results = await _batch_with_original(
            self, statements, conversation_id=conversation_id, message_id=message_id,
            source=source, message_chars=message_chars,
        )
        if _batch_returned_row(results, 0) is None:
            return _refused(APPEND_REASON_SUMMARY_GUARD)
        await self._run(
            "UPDATE conversations SET updated_at=? WHERE id=? AND user_id=?",
            now, conversation_id, user_id,
        )
        return _stored()

    async def seal_run_terminal(
        self,
        *,
        user_id: str,
        run_id: str,
        message_id: str | None = None,
        summary: str,
        content: str | None = None,
        status: str,
        sources: object = None,
    ) -> bool:
        """#5015 — record the overall completion of a multi-command run.

        Only the run's owner may seal the aggregate, and the seal is refused
        while the run's own commands have not all reached a terminal result. A
        run can therefore never read as completed while a command is pending.
        A failed command does not block the owner's final answer: mixed results
        are settled as failed after the turn only when no answer was stored.

        An already-completed run keeps its first terminal (terminal
        immutability). A run that already failed stays failed: a later success
        never upgrades it.
        """

        if not isinstance(user_id, str) or not user_id:
            raise HistoryError("user_id is required")
        if not isinstance(run_id, str) or not run_id:
            raise HistoryError("run_id is required")
        if status not in ("completed", "failed"):
            raise HistoryError("run terminal status must be completed or failed")
        if message_id is not None and (
            not isinstance(message_id, str) or not message_id or len(message_id) > 128
        ):
            raise HistoryError("message_id must be a bounded safe reference")
        owned = await self._first(
            "SELECT id, conversation_id, result_summary, status FROM claw_run_history "
            "WHERE run_id=? AND user_id=?",
            run_id, user_id,
        )
        if owned is None:
            raise HistoryForbidden("claw run is not owned by current user")
        conversation_id = owned.get("conversation_id")
        if not isinstance(conversation_id, str) or not conversation_id:
            raise HistoryError("claw run has no originating conversation")
        if str(owned.get("status") or "") == "completed":
            # The first terminal of a completed run is never rewritten.
            return False
        if status == "completed":
            if str(owned.get("status") or "") == "failed":
                # A command of this run already failed: the work can never
                # read as an overall success.
                raise HistoryError("claw run carries a failed command")
            open_state = await self._dispatch(
                "get_oracle_mesh_run_open_state", user_id=user_id, run_id=run_id)
            if open_state.get("pending_dispatch_id"):
                raise HistoryError("claw run has commands without a terminal result")
        now = _now_iso()
        bounded_summary = summary[:MAX_RUN_RESULT_SUMMARY_CHARS]
        statements = [self.db.prepare(
            "UPDATE claw_run_history SET status=CASE WHEN status IN ('cancelled','timed_out') "
            "THEN status ELSE ? END, updated_at=?, "
            f"result_summary=CASE WHEN status IN ('cancelled','timed_out') THEN result_summary "
            f"WHEN {RUN_TEXT_CLEARED} THEN NULL WHEN ? = 'pc_read_failed' AND ? = 'failed' THEN ? "
            "WHEN result_summary IS NULL THEN ? ELSE result_summary END "
            "WHERE id=? AND status != 'completed'"
        ).bind(status, now, bounded_summary, status, bounded_summary, bounded_summary, str(owned.get("id")))]
        message_chars = None
        if message_id is not None and content is not None:
            # #9098: the grade bound, as in append_command_result.
            message_chars = await self._history_message_limit(user_id)
            body = _bounded_text(content, "local_task_result", max_chars=message_chars)
            if message_chars is not None and len(body) > message_chars:
                raise HistoryError("local_task_result is not bounded")
            statements.append(self.db.prepare(
                "INSERT OR IGNORE INTO messages (id, conversation_id, sequence_number, role, content, created_at) "
                "SELECT ?, c.id, "
                "(SELECT COALESCE(MAX(sequence_number), -1) + 1 FROM messages WHERE conversation_id = c.id), "
                "'assistant', ?, ? FROM conversations c "
                "JOIN claw_run_history r ON r.id = ? "
                "WHERE c.id = ? AND c.user_id = ? AND c.deleted_at IS NULL"
            ).bind(message_id, body, now, str(owned.get("id")),
                   conversation_id, user_id))
        results = await _batch_with_original(
            self, statements, conversation_id=conversation_id, message_id=message_id,
            source=content.strip() if content is not None else None, message_chars=message_chars,
        )
        if _batch_returned_row(results, 0) is None:
            return False
        await self._run(
            "UPDATE conversations SET updated_at=? WHERE id=? AND user_id=?",
            now, conversation_id, user_id,
        )
        # #9672: 메시지가 실제로 들어갔을 때만 출처를 따로 찍는다. 처음 종결이 이긴다.
        if message_id is not None and content is not None and _batch_returned_row(results, 1) is not None:
            await self._stamp_assistant_sources(sources, message_id, conversation_id)
        return True

    async def seal_connector_run(
        self, *, user_id: str, run_id: str, summary: str, status: str,
    ) -> bool:
        """Close a connector run at the moment its PC command is known to have ended.

        A command result alone never seals a multi-command run: the lane that
        owns the run seals it with its answer. A connector run has no such lane
        once its call has returned a job id, so nothing closed it and it read as
        ``running`` for good. This closes exactly those runs — the ones the
        connector gateway staged — and nothing else; another lane's run answers
        ``False`` untouched.

        ``completed`` and ``failed`` go through :meth:`seal_run_terminal`, so
        its guards still decide: a run with a command still open is never
        closed as completed. ``cancelled`` records an
        owner's own stop. A run that is already closed keeps what it has, so
        this may be called every time an ended job is read.
        """

        if status not in ("completed", "failed", "cancelled"):
            raise HistoryError("connector run status must be completed, failed or cancelled")
        if not isinstance(user_id, str) or not user_id:
            raise HistoryError("user_id is required")
        if not isinstance(run_id, str) or not run_id:
            raise HistoryError("run_id is required")
        row = await self._first(
            "SELECT title, status FROM claw_run_history WHERE run_id=? AND user_id=?",
            run_id, user_id,
        )
        if row is None or not str(row.get("title") or "").startswith(CONNECTOR_RUN_TITLE_PREFIX):
            return False
        if row.get("status") not in ("pending", "running"):
            # Already closed. Reading an ended job again must not restamp the run
            # or move its conversation up the list.
            return False
        if status == "cancelled":
            written = await self._run(
                "UPDATE claw_run_history SET status=?, updated_at=? "
                "WHERE run_id=? AND user_id=? AND status IN ('pending', 'running')",
                status, _now_iso(), run_id, user_id,
            )
            return _changed_rows(written) > 0
        return await self.seal_run_terminal(
            user_id=user_id, run_id=run_id, summary=summary, status=status,
        )

    async def append_local_task_result(
        self,
        *,
        user_id: str,
        run_id: str,
        message_id: str,
        summary: str,
        content: str,
        status: str,
        preserve_edges: bool = False,
        command_scope: str | None = None,
        sources: object = None,
    ) -> bool:
        """#3139 — append one bounded Local Runner result to the run's conversation.

        Returns ``True`` when this call is the one that appended the message and
        ``False`` when the identical result was already durable, which is what an
        exact retry, a duplicate observation and a restart reread all produce.

        Two guarantees, both structural:

        * **Exactly once.** The message id is derived by the caller from the
          projection identity, and the insert is ``INSERT OR IGNORE`` against the
          ``messages.id`` primary key, so a repeat append is a no-op rather than
          a second row. The message insert is additionally scoped to a
          conversation owned by ``user_id`` through a ``SELECT`` on
          ``conversations``, so a run pointing at someone else's conversation
          inserts nothing and discloses nothing.
        * **Terminal immutability.** The run row is updated only when its stored
          summary is absent or identical, so a projected run cannot be rewritten
          with a different outcome.

        #5015: a command scope makes this a per-command result of a
        multi-tool-call run. Such a result is stored beside the other commands
        of the same run and never seals the run row; the run's overall
        completion is the run owner's own decision, sealed through
        :meth:`seal_run_terminal`. Without a command scope the single-command
        contract above is unchanged for every other lane.
        """

        if not isinstance(user_id, str) or not user_id:
            raise HistoryError("user_id is required")
        if not isinstance(run_id, str) or not run_id:
            raise HistoryError("run_id is required")
        if not isinstance(message_id, str) or not message_id or len(message_id) > 128:
            raise HistoryError("message_id must be a bounded safe reference")
        if command_scope is not None:
            if (
                not isinstance(command_scope, str)
                or not command_scope
                or len(command_scope) > 128
            ):
                raise HistoryError("command_scope must be a bounded safe reference")
            return await self.append_command_result(
                user_id=user_id, run_id=run_id, message_id=message_id,
                command_id=command_scope, summary=summary, content=content,
                status=status, preserve_edges=preserve_edges,
            )
        # #9098: the same verified-grade message bound #9272 uses elsewhere.
        # A member keeps the bounded preview; a verified admin row is None and
        # the original local-task-result text is stored in full.
        message_chars = await self._history_message_limit(user_id)
        body = _bounded_text(
            content, "local_task_result", max_chars=message_chars, preserve_edges=preserve_edges,
        )
        if message_chars is not None and len(body) > message_chars:
            raise HistoryError("local_task_result is not bounded")
        source = content if preserve_edges else content.strip()
        owned = await self._first(
            "SELECT id, conversation_id, result_summary FROM claw_run_history WHERE run_id=? AND user_id=?",
            run_id, user_id,
        )
        if owned is None:
            raise HistoryForbidden("claw run is not owned by current user")
        conversation_id = owned.get("conversation_id")
        if not isinstance(conversation_id, str) or not conversation_id:
            raise HistoryError("claw run has no originating conversation")
        # A contradictory result must mutate nothing, so the refusal happens
        # before any statement is issued rather than after the batch.
        stored_summary = owned.get("result_summary")
        bounded_summary = summary[:MAX_RUN_RESULT_SUMMARY_CHARS]
        if stored_summary is not None and stored_summary != bounded_summary:
            # Permanent refusal: the run is sealed and a resend can never land.
            raise HistoryRunTerminal("claw run already carries a different terminal result")
        if stored_summary == bounded_summary:
            # The identical terminal result is already durable. Returning here
            # is what makes an exact retry genuinely inert: no run-row update,
            # no message, no conversation timestamp.
            already = await self._first(
                "SELECT id FROM messages WHERE id=? AND conversation_id=?",
                message_id, conversation_id,
            )
            if already is not None:
                return _refused(APPEND_REASON_SUMMARY_SAME)
        now = _now_iso()
        statements = [
            self.db.prepare(
                "UPDATE claw_run_history SET status=CASE WHEN status IN ('cancelled','timed_out') "
                "THEN status ELSE ? END, updated_at=?, "
                f"result_summary=CASE WHEN status IN ('cancelled','timed_out') THEN result_summary "
                f"WHEN {RUN_TEXT_CLEARED} THEN NULL ELSE ? END "
                "WHERE id=? AND (result_summary IS NULL OR result_summary=?)"
            ).bind(status, now, summary[:MAX_RUN_RESULT_SUMMARY_CHARS], str(owned.get("id")), summary[:MAX_RUN_RESULT_SUMMARY_CHARS]),
            # The message insert carries the SAME guard as the run update, so a
            # second, contradictory outcome cannot append a contradicting
            # message even if a caller hands it a fresh message id.
            self.db.prepare(
                "INSERT OR IGNORE INTO messages (id, conversation_id, sequence_number, role, content, created_at) "
                "SELECT ?, c.id, "
                "(SELECT COALESCE(MAX(sequence_number), -1) + 1 FROM messages WHERE conversation_id = c.id), "
                "'assistant', ?, ? FROM conversations c "
                "JOIN claw_run_history r ON r.id = ? "
                "WHERE c.id = ? AND c.user_id = ? AND c.deleted_at IS NULL "
                "AND (r.result_summary IS NULL OR r.result_summary = ?) RETURNING id"
            ).bind(message_id, body, now, str(owned.get("id")), conversation_id, user_id, bounded_summary),
        ]
        results = await _batch_with_original(
            self, statements, conversation_id=conversation_id, message_id=message_id,
            source=source, message_chars=message_chars,
        )
        if _batch_returned_row(results, 1) is None:
            # The identical result was already durable: an exact retry touches
            # nothing at all — no message, no timestamp, no state.
            return _refused(APPEND_REASON_SUMMARY_GUARD)
        # The ordering touch runs only when a message actually landed, so a
        # retry can never reorder or restamp the conversation.
        await self._run(
            "UPDATE conversations SET updated_at=? WHERE id=? AND user_id=?",
            now, conversation_id, user_id,
        )
        # #9824 후속: 출처는 메시지가 들어간 뒤에 따로 찍는다. 칸이 없는
        # DB에서는 조용히 빠뜨리고, 그 밖의 오류도 턴을 막지 않되 경고
        # 한 줄을 남긴다(오류 종류와 대화 해시만).
        sources_json = dump_assistant_sources(sources)
        if sources_json is not None:
            try:
                await self._run(
                    "UPDATE messages SET sources=? WHERE id=? AND conversation_id=?",
                    sources_json, message_id, conversation_id,
                )
            except Exception as exc:
                if not sources_column_missing(exc):
                    _LOG.warning(
                        "assistant sources save skipped error_type=%s conversation=%s",
                        type(exc).__name__, conversation_log_ref(conversation_id),
                    )
        return _stored()

    async def append_step_result_message(
        self, *, user_id: str, run_id: str, message_id: str, content: str,
    ) -> bool:
        """#6460 — one step's message of a model-driven PC loop.

        A loop step is evidence of what happened on the PC, not the run's
        overall outcome: it lands in the originating conversation and touches
        only the run's ``updated_at``. The run row's terminal stays the
        verified final answer, so an earlier step can neither seal the run nor
        refuse that answer as a contradictory result.
        """
        if not isinstance(user_id, str) or not user_id:
            raise HistoryError("user_id is required")
        if not isinstance(run_id, str) or not run_id:
            raise HistoryError("run_id is required")
        if not isinstance(message_id, str) or not message_id or len(message_id) > 128:
            raise HistoryError("message_id must be a bounded safe reference")
        # #9098: the grade bound; a member's preview keeps its original beside it.
        message_chars = await self._history_message_limit(user_id)
        body = _bounded_text(content, "local_task_result", max_chars=message_chars)
        if message_chars is not None and len(body) > message_chars:
            raise HistoryError("local_task_result is not bounded")
        source = content.strip()
        owned = await self._first(
            "SELECT id, conversation_id FROM claw_run_history WHERE run_id=? AND user_id=?",
            run_id, user_id,
        )
        if owned is None:
            raise HistoryForbidden("claw run is not owned by current user")
        conversation_id = owned.get("conversation_id")
        if not isinstance(conversation_id, str) or not conversation_id:
            raise HistoryError("claw run has no originating conversation")
        already = await self._first(
            "SELECT id, content FROM messages WHERE id=? AND conversation_id=?",
            message_id, conversation_id,
        )
        if already is not None:
            if str(already.get("content") or "") != body:
                raise HistoryError(
                    "claw run step already carries a different result"
                )
            return _refused(APPEND_REASON_SAME_MESSAGE)
        now = _now_iso()
        statements = [
            self.db.prepare(
                "INSERT OR IGNORE INTO messages (id, conversation_id, sequence_number, role, content, created_at) "
                "SELECT ?, c.id, "
                "(SELECT COALESCE(MAX(sequence_number), -1) + 1 FROM messages WHERE conversation_id = c.id), "
                "'assistant', ?, ? FROM conversations c "
                "WHERE c.id = ? AND c.user_id = ? AND c.deleted_at IS NULL RETURNING id"
            ).bind(message_id, body, now, conversation_id, user_id),
            self.db.prepare(
                "UPDATE claw_run_history SET updated_at=? "
                "WHERE id=? AND user_id=? AND status!='completed'"
            ).bind(now, str(owned.get("id")), user_id),
        ]
        results = await _batch_with_original(
            self, statements, conversation_id=conversation_id, message_id=message_id,
            source=source, message_chars=message_chars,
        )
        appended = _batch_returned_row(results, 0) is not None
        if not appended:
            return _refused(APPEND_REASON_SUMMARY_GUARD)
        await self._run(
            "UPDATE conversations SET updated_at=? WHERE id=? AND user_id=?",
            now, conversation_id, user_id,
        )
        return _stored()

    async def record_local_task_correlation(
        self,
        *,
        user_id: str,
        run_id: str,
        command_id: str,
        tool_request_ref: str,
        request_id: str,
        revision_ref: str,
        request_fingerprint: str,
        evidence_ref: str | None = None,
    ) -> bool:
        """#3139 — bind one run to the exact command the server obtained for it.

        This is the smallest bounded server-side mapping the return leg needs:
        the canonical correlations a terminal projection must echo are written
        once, here, and never by a browser or a device. A second record for the
        same owner+run+command is a no-op; a *different* one for the same
        owner+run fails closed, because two commands claiming one run is
        precisely the confusion this mapping exists to prevent.
        """

        if not isinstance(user_id, str) or not user_id:
            raise HistoryError("user_id is required")
        if not isinstance(run_id, str) or not run_id:
            raise HistoryError("run_id is required")
        for name, value in (
            ("command_id", command_id),
            ("tool_request_ref", tool_request_ref),
            ("request_id", request_id),
            ("revision_ref", revision_ref),
            ("request_fingerprint", request_fingerprint),
        ):
            if not isinstance(value, str) or not value or len(value) > 512:
                raise HistoryError(f"{name} must be a bounded reference")
        if evidence_ref is not None and (not isinstance(evidence_ref, str) or len(evidence_ref) > 512):
            raise HistoryError("evidence_ref must be a bounded reference or absent")
        owned = await self._first(
            "SELECT id FROM claw_run_history WHERE run_id=? AND user_id=?",
            run_id, user_id,
        )
        if owned is None:
            raise HistoryForbidden("claw run is not owned by current user")
        existing = await self.get_local_task_correlation(user_id, run_id)
        candidate = {
            "command_id": command_id,
            "tool_request_ref": tool_request_ref,
            "request_id": request_id,
            "revision_ref": revision_ref,
            "evidence_ref": evidence_ref,
            "request_fingerprint": request_fingerprint,
        }
        if existing is not None:
            # One correlation per run. An identical rebinding is a no-op; any
            # difference is two commands claiming one run, which is exactly the
            # confusion this mapping prevents.
            same = all(existing.get(name) == value for name, value in candidate.items())
            if same:
                return False
            if (
                existing.get("evidence_ref") is None
                and isinstance(candidate.get("evidence_ref"), str)
                and candidate["evidence_ref"]
                and all(
                    existing.get(name) == value
                    for name, value in candidate.items()
                    if name != "evidence_ref"
                )
            ):
                # #4139: the trigger pre-writes the correlation before Broker
                # admission mints the evidence; the first verified identity
                # afterwards fills exactly that one unknown field. Anything
                # else differing is still two commands claiming one run.
                await self._run(
                    "UPDATE claw_local_task_correlation SET evidence_ref=? "
                    "WHERE user_id=? AND run_id=? AND command_id=? AND evidence_ref IS NULL",
                    candidate["evidence_ref"], user_id, run_id, command_id,
                )
                return True
            raise HistoryError("claw run is already bound to a different command correlation")
        await self._run(
            "INSERT INTO claw_local_task_correlation "
            "(id, user_id, run_id, command_id, tool_request_ref, request_id, revision_ref, evidence_ref, request_fingerprint, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            _message_id(), user_id, run_id, command_id, tool_request_ref,
            request_id, revision_ref, evidence_ref, request_fingerprint, _now_iso(),
        )
        return True

    async def get_local_task_correlation(self, user_id: str, run_id: str) -> dict[str, Any] | None:
        """#3139 — the exact command correlation bound to one run, if any."""

        if not isinstance(user_id, str) or not user_id:
            raise HistoryError("user_id is required")
        if not isinstance(run_id, str) or not run_id:
            raise HistoryError("run_id is required")
        return await self._first(
            "SELECT command_id, tool_request_ref, request_id, revision_ref, evidence_ref, request_fingerprint "
            "FROM claw_local_task_correlation WHERE user_id=? AND run_id=?",
            user_id, run_id,
        )

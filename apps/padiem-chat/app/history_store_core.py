"""저장 공통·풀 원문 (#7813 H4).

`app/history.py`의 `D1HistoryStore`에서 위치만 옮긴 저장 공통 도우미와
R2 풀 원문이다. 동작·응답 형식·DB 쿼리 결과는 변하지 않으며, 기존 경로는
`app/history.py`가 `D1HistoryStore`를 조합으로 다시 내보낸다.
"""
from __future__ import annotations

import hashlib
import inspect
import logging
import re
from typing import Any

from padiem_ai_core.tier_limits import ADMIN_LIMITS as TIER_ADMIN_LIMITS, MEMBER_LIMITS, for_pc_limits
from .chat_failed_turn import COPY_INTERRUPTED, category_for_copy
from .history_constants import PRODUCT_SCOPE_CHAT
from .swallowed_failure_log import log_swallowed_failure

from .history_constants import MAX_HISTORY_MESSAGE_CHARS, MAX_MODEL_CONTEXT_BYTES, SEARCH_EVIDENCE_MARKER, _require_product_scope, strip_pc_session_confirmation_marker
from .history_errors import HistoryContextIncomplete, HistoryError
from .history_ids import validate_conversation_id
from .history_mesh_original import ORACLE_MESH_ORIGINAL_MAX_BYTES, _MESH_RESULT_MESSAGE_ID_RE, _oracle_mesh_original_max_bytes
from .history_rows import _row_to_dict, _rows_from_result
from .history_sources import conversation_log_ref, dump_assistant_sources, parse_stored_sources, sources_column_missing
from .history_text import _bounded_text, _is_bounded_preview
from .history_types import VerifiedDispatch, _VERIFIED_FOR

_LOG = logging.getLogger(__name__)


#: #9098: the run-scoped ids that the terminal, notice, session, step and answer
#: writers derive from a run id (`<run id>_final` and friends) are not canonical
#: message identities. Their private original is keyed by a server-derived
#: canonical id instead, so the key validator itself stays strict and no key of an
#: existing canonical message moves.
_RUN_SCOPED_MESSAGE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}_(?:final|notice|session|result|answer)")
_CANONICAL_MESSAGE_ID_RE = re.compile(r"msg_[0-9a-f]{32}")
_ORIGINAL_KEY_SALT = "claw-model-context-original:v1"
#: The hex width of a canonical result id (`msg_ltr_` + 40 hex): an identity width, not a limit.
_CANONICAL_RESULT_HEX_DIGITS = 40


def _original_key_message_id(message_id: Any) -> Any:
    """The canonical id that names a message's private original (#9098).

    A canonical id maps to itself, and so does any id that is not a run-scoped
    one: the key validator in `_context_key` refuses those as before.
    """
    if not isinstance(message_id, str) or _CANONICAL_MESSAGE_ID_RE.fullmatch(message_id) \
            or _MESH_RESULT_MESSAGE_ID_RE.fullmatch(message_id) or not _RUN_SCOPED_MESSAGE_ID_RE.fullmatch(message_id):
        return message_id
    digest = hashlib.sha256((_ORIGINAL_KEY_SALT + ":" + message_id).encode("utf-8")).hexdigest()[:_CANONICAL_RESULT_HEX_DIGITS]
    return "msg_ltr_" + digest


class StoreCore:
    """저장 공통·풀 원문 (L구역)."""

    def __init__(self, db: Any, *, full_context_bucket: Any = None,
                 run_ownership: Any = None,
                 mesh_command_output_max_bytes: int | None = ORACLE_MESH_ORIGINAL_MAX_BYTES):
        if db is None:
            raise ValueError("D1 binding is required")
        if mesh_command_output_max_bytes is not None and (
            isinstance(mesh_command_output_max_bytes, bool)
            or not isinstance(mesh_command_output_max_bytes, int)
            or mesh_command_output_max_bytes < 1
        ):
            raise ValueError("mesh_command_output_max_bytes must be positive or None")
        self.db = db
        self._verified_pc_limits_for_owner = None
        self.mesh_command_output_max_bytes = mesh_command_output_max_bytes
        # Existing private workspace R2 binding, never an incoming browser key.
        self.full_context_bucket = full_context_bucket
        # Where "does this run belong to this user" is answered. Absent, it is answered
        # from `claw_run_history` — the D1 that owns conversation rows. The 컴2 queue
        # deliberately does not own that table, so it supplies its own answer; without
        # this seam every dispatch creation on the queue died on `no such table` and the
        # PC lane stopped working the moment the switch went live (2026-10-30 14:11).
        self.run_ownership = run_ownership
        # Which store answers dispatch-row reads. It is this store until the queue is
        # wired in as the authority (com2), because that is where `oracle_mesh_dispatch`
        # lives then. Without the seam the conversation read-back re-read a table that is
        # no longer in D1 and answered `run_result_unavailable` (503) to the browser.
        self.dispatch_authority: Any = None

    async def _history_tier_limits(self, user_id: str, product_scope: str = PRODUCT_SCOPE_CHAT):
        if product_scope != PRODUCT_SCOPE_CHAT or self._verified_pc_limits_for_owner is None:
            return MEMBER_LIMITS
        try:
            verified = await self._verified_pc_limits_for_owner(user_id)
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="history_store_core", stage="history_tier_limits", exc=exc)
            # A failed or unreadable grade is the member row, never the admin row.
            return MEMBER_LIMITS
        return for_pc_limits(verified)

    async def _history_message_limit(self, user_id: str, product_scope: str = PRODUCT_SCOPE_CHAT) -> int | None:
        """The member message bound; a verified admin uses the same table's None."""
        return (await self._history_tier_limits(user_id, product_scope)).ui_chat_message_chars

    async def local_task_result_char_limit(self, user_id: str) -> int | None:
        """The member local-task-result projection bound; a verified admin uses None."""
        return (await self._history_tier_limits(user_id)).local_task_result_chars

    async def _command_original_max_bytes(self, user_id: str, row: Any) -> int | None:
        """The byte ceiling of one stored PC command original, by the caller's grade (#9098).

        A verified administrator's command output has no ceiling of ours. A member
        keeps the host-configured limit, which the local host leaves unset (no
        ceiling) and the store default bounds otherwise. The host setting therefore
        only ever bounds a member. Other original kinds keep their own bounds.
        """
        if isinstance(row, dict) and row.get("kind") == "command":
            if (await self._history_tier_limits(user_id)) is TIER_ADMIN_LIMITS:
                return None
        return _oracle_mesh_original_max_bytes(row, self.mesh_command_output_max_bytes)

    def set_dispatch_authority(self, authority: Any) -> None:
        if authority is None or authority is self:
            return
        self.dispatch_authority = authority

    async def _dispatch(self, name: str, **arguments: Any) -> Any:
        source = self.dispatch_authority if self.dispatch_authority is not None else self
        return await getattr(source, name)(**arguments)

    @staticmethod

    @staticmethod
    def _verified(row: Any, user_id: str) -> "VerifiedDispatch | None":
        if not isinstance(row, dict):
            return None
        owner = row.get("user_id")
        if owner is not None and owner != user_id:
            return None
        marked = VerifiedDispatch(row)
        marked[_VERIFIED_FOR] = user_id
        return marked

    @staticmethod
    def _context_key(conversation_id: str, message_id: str) -> str:
        try:
            valid_conversation = validate_conversation_id(conversation_id)
        except ValueError:
            raise HistoryError("invalid canonical history object identity")
        if valid_conversation is None or not (
            isinstance(message_id, str)
            and (
                re.fullmatch(r"msg_[0-9a-f]{32}", message_id)
                or _MESH_RESULT_MESSAGE_ID_RE.fullmatch(message_id)
            )
        ):
            raise HistoryError("invalid canonical history object identity")
        return f"claw-model-context/v1/{conversation_id}/{message_id}.utf8"

    async def _put_full_message(self, conversation_id: str, message_id: str, raw: str, *, max_bytes: int | None = MAX_MODEL_CONTEXT_BYTES, preview_limit: int | None = MAX_HISTORY_MESSAGE_CHARS) -> str | None:
        if preview_limit is None or len(raw) <= preview_limit:
            return None
        data = raw.encode("utf-8")
        if max_bytes is not None and len(data) > max_bytes:
            raise HistoryError("full text exceeds the bounded storage envelope")
        bucket = self.full_context_bucket
        if bucket is None or not callable(getattr(bucket, "put", None)):
            raise HistoryError("private full model-context storage is unavailable")
        key = self._context_key(conversation_id, message_id)
        result = bucket.put(key, data, httpMetadata={"contentType": "text/plain; charset=utf-8"})
        if inspect.isawaitable(result):
            await result
        return key

    async def _delete_full_keys(self, keys: list[str]) -> None:
        bucket = self.full_context_bucket
        if bucket is None:
            return
        failed: list[str] = []
        for key in keys:
            try:
                result = bucket.delete(key)
                if inspect.isawaitable(result):
                    await result
            except Exception as exc:
                # DB owner/row authority remains independent of R2 cleanup;
                # the key waits in the existing daily cleanup pending table.
                log_swallowed_failure(
                    _LOG, event="history_store_core",
                    stage="delete_full_keys", exc=exc)
                failed.append(key)
        if failed:
            from .account_object_cleanup import queue_failed_object_keys

            await queue_failed_object_keys(
                getattr(self, "db", None), failed, logger=_LOG,
                event="history_store_core", stage="queue_failed_object_keys",
            )

    async def _delete_orphan_full_keys(self, keys: list[tuple[str, str]]) -> None:
        """Remove only the originals whose own message row never landed.

        A row that DID land keeps its R2 original, so a stored message never
        degrades into a preview-only row with a missing full text. The check is
        per message id, because the run-scoped answer id of #5015 is
        deterministic: a repeated completion event collides on the
        ``messages.id`` primary key, and that collision must not strip the
        original of the record that is already stored.

        A row that cannot be read is treated as landed: an original that might
        belong to a stored row is never destroyed on an unproven guess.
        """
        orphan_keys: list[str] = []
        for message_id, key in keys:
            try:
                landed = await self._first("SELECT id FROM messages WHERE id=?", message_id)
            except Exception as exc:
                log_swallowed_failure(
                    _LOG, event="history_store_core",
                    stage="delete_orphan_full_keys", exc=exc)
                continue
            if not isinstance(landed, dict):
                orphan_keys.append(key)
        await self._delete_full_keys(orphan_keys)

    async def _read_full_message(self, conversation_id: str, row: dict[str, Any]) -> str:
        preview = str(row.get("content", ""))
        if not _is_bounded_preview(preview):
            return preview
        bucket = self.full_context_bucket
        if bucket is None or not callable(getattr(bucket, "get", None)):
            raise HistoryContextIncomplete("full model-context storage is unavailable")
        key = self._context_key(conversation_id, _original_key_message_id(row.get("id")))
        obj = bucket.get(key)
        if inspect.isawaitable(obj):
            obj = await obj
        if obj is None:
            # Never pass a truncated preview to a model as the full history.
            raise HistoryContextIncomplete("saved full model context is unavailable")
        if getattr(obj, "size", 0) > MAX_MODEL_CONTEXT_BYTES:
            raise HistoryError("saved model context exceeds transport envelope")
        from .workspace_storage import _read_r2_object_bytes
        data = await _read_r2_object_bytes(obj)
        if len(data) > MAX_MODEL_CONTEXT_BYTES:
            raise HistoryError("saved model context exceeds transport envelope")
        try:
            full = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise HistoryError("saved model context is not UTF-8") from exc
        # #9098: the preview may keep its edge whitespace (a terminal result), so the
        # comparison re-applies the same edge rule the preview was written with.
        if _bounded_text(full, "saved_model_context", preserve_edges=True) != preview:
            raise HistoryContextIncomplete("saved model context preview does not match")
        return full

    async def get_conversation_model_context(
        self, user_id: str, conversation_id: str, *, product_scope: str,
    ) -> dict[str, Any] | None:
        """Owner- and product-scoped full messages for model only.

        Browser APIs keep bounded previews; the canonical full-original (R2)
        restoration is only ever reachable through this product-scoped read.

        #4317 perf: this used to call :meth:`get_conversation` first, which
        reads the conversation row *and* the bounded message preview, and then
        read the same message rows again for the full-original bodies. The
        preview read was pure waste on this path, so the conversation row is
        read directly here and the message rows are read once. The returned
        shape is unchanged.
        """
        scope = _require_product_scope(product_scope)
        conv = await self._first(
            "SELECT id, title, project_id, created_at, updated_at FROM conversations "
            "WHERE id=? AND user_id=? AND product_scope=? AND deleted_at IS NULL",
            conversation_id, user_id, scope,
        )
        if not conv:
            return None
        rows = await self._all(
            "SELECT * FROM messages "
            "WHERE conversation_id=? ORDER BY sequence_number ASC", conversation_id,
        )
        full_messages: list[dict[str, str]] = []
        byte_total = 0
        for row in rows:
            if row.get("role") not in ("user", "assistant"):
                continue
            # #9632 후속: 실패 안내 문구는 지난 답이 아니다. 모델 맥락에서 빼고
            # 그 턴의 사용자 질문은 그대로 남긴다.
            # #9591: 부분 답(partial)과 상태 칸의 실패도 지난 답이 아니다.
            if row.get("role") == "assistant" and (
                row.get("status") in ("partial", "failed")
                or category_for_copy(row.get("content"))
            ):
                continue
            content = strip_pc_session_confirmation_marker(
                await self._read_full_message(conversation_id, row))
            if row.get("role") == "assistant" and parse_stored_sources(row.get("sources")):
                content += SEARCH_EVIDENCE_MARKER
            byte_total += len(content.encode("utf-8"))
            if byte_total > MAX_MODEL_CONTEXT_BYTES:
                raise HistoryError("conversation context exceeds transport envelope")
            full_messages.append({"role": row["role"], "content": content})
        return {
            "id": str(conv.get("id", "")),
            "title": str(conv.get("title", "")),
            "project_id": (
                str(conv.get("project_id"))
                if conv.get("project_id") is not None
                else None
            ),
            "created_at": str(conv.get("created_at", "")),
            "updated_at": str(conv.get("updated_at", "")),
            "messages": full_messages,
        }

    async def _batch_run(self, statements: list[tuple[str, tuple]]) -> None:
        """Run several writes in one atomic batch (one D1 round trip, one transaction).

        D1's ``batch`` is atomic; stores without it (in-memory fakes) fall back to
        the same statements in order so behavior never depends on the driver.
        """
        batch = getattr(self.db, "batch", None)
        if not callable(batch):
            for sql, values in statements:
                await self._run(sql, *values)
            return
        await batch([self.db.prepare(sql).bind(*values) for sql, values in statements])

    async def _first(self, sql: str, *values: Any) -> dict[str, Any] | None:
        try:
            statement = self.db.prepare(sql)
            if values:
                statement = statement.bind(*values)
            row = await statement.first()
        except Exception as exc:
            # user_mode column compat (migration 102). 102 배포 완료 후 제거 가능.
            if 'no such column: user_mode' in str(exc) and 'oracle_mesh_dispatch' in sql and 'user_mode' in sql:
                sql2 = sql.replace('COALESCE(user_mode,0) AS user_mode', '0 AS user_mode')
                sql2 = sql2.replace(', COALESCE(user_mode,0) AS user_mode', ', 0 AS user_mode')
                sql2 = sql2.replace(' COALESCE(user_mode, 0) AS user_mode', ' 0 AS user_mode')
                statement = self.db.prepare(sql2)
                if values:
                    statement = statement.bind(*values)
                row = await statement.first()
            else:
                raise
        return _row_to_dict(row)

    async def _run(self, sql: str, *values: Any) -> Any:
        try:
            statement = self.db.prepare(sql)
            if values:
                statement = statement.bind(*values)
            return await statement.run()
        except Exception as exc:
            # user_mode column compat (migration 102). 102 배포 완료 후 제거 가능.
            emsg=str(exc)
            if ('no such column: user_mode' in emsg or 'has no column named user_mode' in emsg) and 'oracle_mesh_dispatch' in sql and 'user_mode' in sql:
                vals = list(values)
                sql2 = sql
                if 'INSERT INTO oracle_mesh_dispatch' in sql and ', created_at, user_mode)' in sql:
                    sql2 = sql.replace(', created_at, user_mode)', ', created_at)')
                    if sql2.count('?') == sql.count('?') - 1 and vals:
                        vals = vals[:-1]
                elif 'UPDATE oracle_mesh_dispatch' in sql and 'tool_call_ref=?, user_mode=?,' in sql:
                    sql2 = sql.replace('tool_call_ref=?, user_mode=?,', 'tool_call_ref=?,')
                    # value order includes tool_call_ref, user_mode before nonce/state in that update
                    # find param positions by rebuilding? easier: reconstruct from known shape not safe; try removing second-to-last in that segment impossible.
                    # Fallback: re-raise only for rare pre-102 update-replace path; reads/inserts are main compatibility need.
                    raise
                else:
                    sql2 = sql.replace(', user_mode=?,', ',').replace(', user_mode,', ',')
                statement = self.db.prepare(sql2)
                if vals:
                    statement = statement.bind(*tuple(vals))
                return await statement.run()
            raise

    async def _all(self, sql: str, *values: Any) -> list[dict[str, Any]]:
        try:
            statement = self.db.prepare(sql)
            if values:
                statement = statement.bind(*values)
            result = await statement.run()
        except Exception as exc:
            # user_mode column compat (migration 102). 102 배포 완료 후 제거 가능.
            if 'no such column: user_mode' in str(exc) and 'oracle_mesh_dispatch' in sql and 'user_mode' in sql:
                sql2 = sql.replace('COALESCE(user_mode,0) AS user_mode', '0 AS user_mode')
                sql2 = sql2.replace(', COALESCE(user_mode,0) AS user_mode', ', 0 AS user_mode')
                sql2 = sql2.replace(' COALESCE(user_mode, 0) AS user_mode', ' 0 AS user_mode')
                statement = self.db.prepare(sql2)
                if values:
                    statement = statement.bind(*values)
                result = await statement.run()
            else:
                raise
        return _rows_from_result(result)

    async def _stamp_assistant_status(
        self, status: str, message_id: str, conversation_id: str,
    ) -> bool:
        """Stamp partial/failed on a stored answer without hiding a failure.

        One retry; a persistent failure is logged and the body is replaced with
        the interrupted copy legacy readers already recognize, so the row never
        reads as a complete answer.
        """
        last_exc: Exception | None = None
        for _attempt in range(2):
            try:
                await self._run(
                    "UPDATE messages SET status=? WHERE id=? AND conversation_id=?",
                    status, message_id, conversation_id,
                )
                return True
            except Exception as exc:
                last_exc = exc
        log_swallowed_failure(
            _LOG, event="history_store_core",
            stage="stamp_assistant_status", exc=last_exc)
        last_exc = None
        for _attempt in range(2):
            try:
                await self._run(
                    "UPDATE messages SET content=? WHERE id=? AND conversation_id=?",
                    COPY_INTERRUPTED, message_id, conversation_id,
                )
                return False
            except Exception as exc:
                last_exc = exc
        log_swallowed_failure(
            _LOG, event="history_store_core",
            stage="stamp_assistant_failure_copy", exc=last_exc)
        return False

    async def _stamp_assistant_sources(self, sources: object, message_id: Any, conversation_id: str, status: str | None = None) -> None:
        """#9672: 들어간 메시지에 출처를 따로 찍는다. 칸이 없는 DB에서는 조용히
        빠뜨리고, 그 밖의 오류도 턴을 막지 않되 경고 한 줄만 남긴다.
        #9673: 상태(partial/failed)도 같은 자리에서 찍는다."""
        if status in ("partial", "failed") and isinstance(message_id, str) and message_id:
            await self._stamp_assistant_status(status, message_id, conversation_id)
        sources_json = dump_assistant_sources(sources)
        if sources_json is None or not isinstance(message_id, str) or not message_id:
            return
        try:
            await self._run("UPDATE messages SET sources=? WHERE id=? AND conversation_id=?", sources_json, message_id, conversation_id)
        except Exception as exc:
            if not sources_column_missing(exc):
                _LOG.warning("assistant sources save skipped error_type=%s conversation=%s", type(exc).__name__, conversation_log_ref(conversation_id))

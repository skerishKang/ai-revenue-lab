"""The one stored result of a Chat attachment save, however late it ends.

Each saved attachment is one run, and each run leaves one assistant message.
The live turn and the PC's own result report both write it through this module
under the same id, so the first one stores it and the other changes nothing.
"""
from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from .history_pc_answer import answer_of_run
from .mcp_pc_attachment import CHAT_SAVE_REF, parse_pc_write_account
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

ATTACHMENT_SAVE_ANSWER_FAILED = "PC에 저장하지 못했어요. 다시 시도해 주세요."
ORIGINAL_UNAVAILABLE_PREFIX = "원본을 읽을 수 없어 저장하지 못한 첨부: "
ATTACHMENT_SAVE_ORIGINAL_UNAVAILABLE = (
    "원본을 읽을 수 없어 저장하지 못했어요. 파일을 다시 첨부해 요청해 주세요."
)
FAILED_NAMES_PREFIX = "저장하지 못한 첨부: "
SAVE_TITLE_PREFIX = "PC 파일 저장: "
UNCONFIRMED_NAMES_PREFIX = "PC에서 저장 결과를 받지 못한 첨부: "


def saved_answer(target_path: Any, size: int) -> str:
    return (f"PC에 저장하고 다시 읽어 확인했어요: {target_path} "
            f"({size}바이트, SHA-256 일치).")


def existing_answer(target_path: Any) -> str:
    return (f"PC에 같은 이름의 파일이 이미 있어서 덮어쓰지 않았어요: {target_path}. "
            "다른 이름으로 저장할까요? 다른 이름을 적어 다시 보내 주세요.")


def saved_failure_reason(output: Any) -> str | None:
    """The PC's closed failure reason for one attachment save, if it reported one."""
    account = parse_pc_write_account(output or "")
    if not isinstance(account, Mapping) or account.get("ok") is not False:
        return None
    reason = account.get("reason")
    return reason if isinstance(reason, str) and reason else None


def failed_answer(name: str) -> str:
    return ATTACHMENT_SAVE_ANSWER_FAILED + "\n" + FAILED_NAMES_PREFIX + name


def original_unavailable_answer(name: str) -> str:
    return ATTACHMENT_SAVE_ORIGINAL_UNAVAILABLE + "\n" + ORIGINAL_UNAVAILABLE_PREFIX + name


def saved_message_id(run_id: str) -> str:
    return run_id + "_saved"


def verified_saved_bytes(output: Any, *, expected_bytes: Any, expected_sha256: Any) -> int | None:
    """The byte size the PC re-read, only when it is the attachment itself."""
    account = parse_pc_write_account(output or "")
    verification = account.get("verification") if isinstance(account, Mapping) else None
    if not isinstance(account, Mapping) or not isinstance(verification, Mapping):
        return None
    digest, size = verification.get("target_sha256"), verification.get("target_bytes")
    if (account.get("ok") is not True or account.get("op") != "write"
            or verification.get("status") != "observed"
            or not isinstance(digest, str)
            or digest.lower() != str(expected_sha256).lower()
            or type(size) is not int or size != expected_bytes):
        return None
    return size


async def settle_attachment_save(
    store: Any, *, uid: str, run_id: str, answer: str, status: str,
) -> None:
    """End one save run with its answer; a repeat keeps the first record."""
    message_id = saved_message_id(run_id)
    try:
        await store.seal_run_terminal(
            user_id=uid, run_id=run_id, message_id=message_id,
            summary=answer, content=answer, status=status,
        )
        return
    except Exception as exc:
        log_swallowed_failure(_LOG, event="chat_attachment_pc_result", stage="seal_run", exc=exc)
    # The run could not be ended this way (one of its parts was refused). What
    # was measured on the PC is still told in the conversation.
    try:
        await store.append_step_result_message(
            user_id=uid, run_id=run_id, message_id=message_id, content=answer,
        )
        await store.update_claw_run_status(uid, run_id, status)
    except Exception as exc:
        log_swallowed_failure(_LOG, event="chat_attachment_pc_result", stage="append_answer", exc=exc)


def is_chat_save_part(dispatch: Mapping[str, Any]) -> bool:
    """One transfer command of a save Chat started.

    Its receipt is kept as the stored original only. The conversation shows the
    one answer of the save, never a receipt per part.
    """
    call = dispatch.get("tool_call_ref")
    return isinstance(call, str) and ":attachment:" + CHAT_SAVE_REF in call


async def settle_attachment_result(
    store: Any, dispatch: Mapping[str, Any], *, outcome: str, output: Any,
) -> None:
    """The PC reported the last command of an attachment save.

    Called for every stored PC result, so anything that is not that command
    returns before a read. An outside connector's save keeps its own ending.
    """
    if not is_chat_save_part(dispatch) or not dispatch["tool_call_ref"].endswith(":commit"):
        return
    try:
        row = await store.get_pc_output_dispatch_for_owner(
            user_id=dispatch["user_id"], dispatch_id=dispatch["dispatch_id"],
        )
        operation = row.get("job_operation") if isinstance(row, Mapping) else None
        chat_save = operation.get("chat_save") if isinstance(operation, Mapping) else None
        if not isinstance(operation, Mapping) or not isinstance(chat_save, Mapping):
            return
        size = None
        if outcome != "failed":
            size = verified_saved_bytes(
                output, expected_bytes=operation.get("expected_bytes"),
                expected_sha256=operation.get("expected_sha256"),
            )
        existing = size is None and saved_failure_reason(output) == "target_exists"
        await settle_attachment_save(
            store, uid=dispatch["user_id"], run_id=dispatch["run_id"],
            answer=(existing_answer(chat_save.get("target_path")) if existing
                    else failed_answer(str(chat_save.get("name") or "첨부")) if size is None
                    else saved_answer(chat_save.get("target_path"), size)),
            status="failed" if size is None else "completed",
        )
    except Exception as exc:
        log_swallowed_failure(_LOG, event="chat_attachment_pc_result", stage="late_result", exc=exc)


def run_result_reader(store: Any, *, language: str = "ko") -> Any:
    """The store's run-result reader. A run that stores its own answer is read by that answer."""
    base = getattr(store, "get_claw_run_result", None)
    first = getattr(store, "_first", None)
    if not callable(base) or not callable(first):
        return base

    async def read(user_id: str, run_id: str, conversation_id: str) -> Any:
        row = await first(
            "SELECT m.content FROM messages m JOIN conversations c ON c.id=m.conversation_id "
            "JOIN claw_run_history r ON r.conversation_id=c.id AND r.user_id=c.user_id "
            "WHERE m.id=? AND m.role='assistant' AND c.id=? AND c.user_id=? "
            "AND c.deleted_at IS NULL AND r.run_id=?",
            saved_message_id(run_id), conversation_id, user_id, run_id,
        )
        if isinstance(row, Mapping) and row.get("content"):
            return {"answer": row["content"], "answer_source": "pc_command_result"}
        run = await first(
            "SELECT title FROM claw_run_history WHERE run_id=? AND user_id=? "
            "AND action='pc_files_query'", run_id, user_id,
        )
        if isinstance(run, Mapping) and str(run.get("title") or "").startswith(SAVE_TITLE_PREFIX):
            return None  # its other messages are transfer receipts, not an answer
        told = await answer_of_run(
            store, user_id=user_id, run_id=run_id, conversation_id=conversation_id, language=language)
        return told if told is not None else await base(user_id, run_id, conversation_id)

    return read


__all__ = [
    "ATTACHMENT_SAVE_ANSWER_FAILED",
    "ATTACHMENT_SAVE_ORIGINAL_UNAVAILABLE",
    "FAILED_NAMES_PREFIX",
    "ORIGINAL_UNAVAILABLE_PREFIX",
    "SAVE_TITLE_PREFIX",
    "UNCONFIRMED_NAMES_PREFIX",
    "existing_answer",
    "failed_answer",
    "is_chat_save_part",
    "original_unavailable_answer",
    "run_result_reader",
    "saved_answer",
    "saved_failure_reason",
    "saved_message_id",
    "settle_attachment_result",
    "settle_attachment_save",
    "verified_saved_bytes",
]

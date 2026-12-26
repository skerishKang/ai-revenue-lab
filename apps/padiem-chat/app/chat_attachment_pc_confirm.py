"""The question before a Chat attachment save, and the "네" that answers it.

The question is stored as one card row per attachment. A row keeps the PC the
question was about, which question it belongs to and a digest of the path it
showed, never a browser-supplied value. "네" follows the same rules as the PC
command card: same conversation, inside the same confirm window, and only when
the stored turn right before it is the one the question was asked for.
"""
from __future__ import annotations

import hashlib
import json
import logging
import secrets
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from . import chat_attachment_pc_save as save
from .chat_attachment_pc_paths import plan_attachment_paths
from .chat_attachment_pc_result import (
    ATTACHMENT_SAVE_ANSWER_FAILED,
    ORIGINAL_UNAVAILABLE_PREFIX,
    original_unavailable_answer,
)
from .chat_pc_drive import PC_WORK_FAILED_CODE, pc_execution_readiness
from .history_constants import MAX_HISTORY_TITLE_CHARS, PRODUCT_SCOPE_CHAT
from .history_run_summary import MAX_RUN_RESULT_SUMMARY_CHARS
from .pc_command_confirmation import (
    ACTION_PC_COMMAND,
    STATUS_AWAITING_CONFIRMATION,
    STATUS_EXPIRED,
    binds_row_to_turn,
    is_affirmative_reply,
    select_pending_command_row,
)
from .pc_helper_away import HELPER_AWAY_TEXT, offline_words
from .pc_work_context import resolve_pc_work_context
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)
PENDING_PREFIX = "attachment-save:"
#: 저장할지 묻는 카드의 끝. 이미 답한 카드인지 가릴 때도 이 값과 견준다.
ASK_SAVE_SUFFIX = "에 첨부를 저장할까요? 저장하려면 '네'라고 답해 주세요."
NOT_KEPT_PREFIX = (
    "확인을 받은 뒤에는 원본을 다시 읽을 수 없어 저장할 수 없는 첨부: "
)
ATTACHMENT_SAVE_PC_OFFLINE = (
    "물어볼 때 고른 PC가 지금 연결돼 있지 않아 저장하지 않았어요. "
    "다른 PC에는 저장하지 않았어요. 그 PC를 연결하고 파일을 다시 첨부해 요청해 주세요."
)
ATTACHMENT_SAVE_PC_AWAY = (
    f"물어볼 때 고른 PC에 저장하지 않았어요. {HELPER_AWAY_TEXT} "
    "다른 PC에는 저장하지 않았어요. 그 PC를 연결하고 파일을 다시 첨부해 요청해 주세요."
)
ATTACHMENT_SAVE_PC_REFUSED = (
    "물어볼 때 고른 PC에서 저장을 진행할 수 없어 저장하지 않았어요. "
    "다른 PC에는 저장하지 않았어요. PC 연결 설정을 확인해 주세요."
)
ATTACHMENT_SAVE_CARD_CHANGED = (
    "물어본 저장 내용을 그대로 다시 확인하지 못해 저장하지 않았어요. "
    "파일을 다시 첨부해 요청해 주세요."
)
ATTACHMENT_SAVE_CARD_EXPIRED = (
    "확인할 수 있는 시간이 지나 저장하지 않았어요. 파일을 다시 첨부해 요청해 주세요."
)
ATTACHMENT_SAVE_SEND_KEPT_ONLY = (
    "저장할 수 있는 첨부만 이름과 함께 따로 보내 주세요."
)


def _path_mark(path: str) -> str:
    return hashlib.blake2s(path.encode("utf-8"), digest_size=6).hexdigest()


def _pending_summary(card: Mapping[str, Any]) -> str | None:
    summary = PENDING_PREFIX + json.dumps(
        {"a": card["attachment_id"], "d": card["device_id"], "q": card["question"],
         "n": card["count"], "i": card["index"], "h": _path_mark(card["path"])},
        ensure_ascii=False, separators=(",", ":"),
    )
    # The store cuts a longer summary, and a cut record cannot be read back.
    return summary if len(summary) <= MAX_RUN_RESULT_SUMMARY_CHARS else None


def _parse_pending_summary(summary: Any) -> dict[str, Any] | None:
    if not isinstance(summary, str) or not summary.startswith(PENDING_PREFIX):
        return None
    try:
        value = json.loads(summary[len(PENDING_PREFIX):])
    except ValueError:
        return None
    if (not isinstance(value, dict)
            or any(not isinstance(value.get(key), str) or not value[key] for key in "adqh")
            or type(value.get("n")) is not int or type(value.get("i")) is not int):
        return None
    return value


async def _stage_card(
    store: Any, *, uid: str, workspace_id: str, conversation_id: str | None,
    user_text: str, summary: str, first: bool,
) -> tuple[str | None, str | None]:
    run_id, cid = await save._stage_run(
        store, uid=uid, workspace_id=workspace_id, conversation_id=conversation_id,
        user_text=user_text, first=first,
    )
    if run_id is None or cid is None:
        return None, None
    try:
        await store.record_claw_run(
            user_id=uid, run_id=run_id, channel="web", action=ACTION_PC_COMMAND,
            title=("Chat: " + user_text.strip())[:MAX_HISTORY_TITLE_CHARS],
            status=STATUS_AWAITING_CONFIRMATION, result_summary=summary,
            conversation_id=cid, workspace_id=workspace_id,
        )
    except Exception as exc:
        log_swallowed_failure(_LOG, event="chat_attachment_pc_confirm", stage="stage_card", exc=exc)
        await save._set_run_status(store, uid, run_id, "failed")
        return None, cid
    return run_id, cid


def _failed(answer: str, conversation_id: str | None = None) -> dict[str, Any]:
    payload = {"answer": answer, "turn_status": "failed", "error_code": PC_WORK_FAILED_CODE}
    if conversation_id:
        payload["conversation_id"] = conversation_id
    return payload


async def ask_attachment_save(
    request: Any, store: Any, *, uid: str, workspace_id: str, device_id: str,
    roots: Any, user_text: str, entries: list[dict[str, Any]], conversation_id: str | None,
) -> dict[str, Any]:
    """Store the question with the PC it is about; nothing is sent to the PC."""
    kept = [entry for entry in entries
            if not entry.get("load_failed") and entry.get("attachment_id")]
    notes = []
    unread = [entry["name"] for entry in entries if entry.get("load_failed")]
    not_kept = [entry["name"] for entry in entries
                if not entry.get("load_failed") and not entry.get("attachment_id")]
    if unread:
        notes.append(ORIGINAL_UNAVAILABLE_PREFIX + ", ".join(unread))
    if not_kept:
        notes.append(NOT_KEPT_PREFIX + ", ".join(not_kept))
    if not kept:
        if unread and not not_kept:
            return _failed(original_unavailable_answer(", ".join(unread)))
        return _failed("\n".join([ATTACHMENT_SAVE_ANSWER_FAILED, *notes]))
    if notes:
        # "네" plans the paths again from the kept files alone. A name written
        # for a file that is not kept must not move to one that is.
        again, _unclear = plan_attachment_paths(
            roots, user_text, [entry["name"] for entry in kept],
        )
        if again != [entry["path"] for entry in kept]:
            return _failed("\n".join([
                ATTACHMENT_SAVE_ANSWER_FAILED, *notes, ATTACHMENT_SAVE_SEND_KEPT_ONLY]))
    question = secrets.token_hex(4)
    cards = [_pending_summary({
        **entry, "device_id": device_id, "question": question,
        "count": len(kept), "index": index,
    }) for index, entry in enumerate(kept)]
    staged: list[str] = []
    cid = conversation_id
    for index, summary in enumerate(cards):
        run_id = None
        if summary is not None:
            run_id, cid = await _stage_card(
                store, uid=uid, workspace_id=workspace_id, conversation_id=cid,
                user_text=user_text, summary=summary, first=index == 0,
            )
        if run_id is None:
            # A question that names every file but could keep only some of them
            # would save fewer files than the owner agreed to.
            for taken in staged:
                await save._set_run_status(store, uid, taken, "cancelled")
            return _failed(ATTACHMENT_SAVE_ANSWER_FAILED, cid)
        staged.append(run_id)
    paths = ", ".join(entry["path"] for entry in kept)
    answer = "\n".join([
        f"`{paths}`{ASK_SAVE_SUFFIX}", *notes,
    ])
    try:
        await store.append_step_result_message(
            user_id=uid, run_id=staged[0], message_id=staged[0] + "_question", content=answer,
        )
    except Exception as exc:
        log_swallowed_failure(_LOG, event="chat_attachment_pc_confirm", stage="question", exc=exc)
    return {"answer": answer, "turn_status": "needs_confirmation",
            "conversation_id": cid, "recorded": True}


async def _question_cards(
    store: Any, uid: str, conversation_id: str,
) -> tuple[list[tuple[str, dict[str, Any]]], str] | None:
    """The cards of the one question this turn answers, and its stored text.

    No cards means the question is this turn's, but its window has closed.
    """
    rows = await store.list_recent_claw_runs(uid, conversation_id=conversation_id)
    lead = select_pending_command_row(
        rows, conversation_id=conversation_id, now=datetime.now(timezone.utc),
    )
    if lead is None:
        # The window closed on this question. It is only told, never run.
        lead = next((row for row in rows if row.get("action") == ACTION_PC_COMMAND
                     and row.get("status") == STATUS_EXPIRED), None)
    asked = _parse_pending_summary(lead.get("result_summary")) if lead is not None else None
    if lead is None or asked is None:
        return None
    context = await store.get_conversation_model_context(
        uid, conversation_id, product_scope=PRODUCT_SCOPE_CHAT,
    )
    messages = context.get("messages") if isinstance(context, Mapping) else None
    turn = next(
        (item.get("content") for item in reversed(messages or [])
         if isinstance(item, Mapping) and item.get("role") == "user"
         and isinstance(item.get("content"), str)),
        None,
    )
    if not isinstance(turn, str) or not binds_row_to_turn(lead, turn):
        return None
    if lead.get("status") == STATUS_EXPIRED:
        return [], turn
    cards: dict[int, tuple[str, dict[str, Any]]] = {}
    for row in rows:
        card = _parse_pending_summary(row.get("result_summary"))
        if (card is not None and card["q"] == asked["q"]
                and row.get("status") == STATUS_AWAITING_CONFIRMATION
                and isinstance(row.get("run_id"), str)):
            cards[card["i"]] = (row["run_id"], card)
    return [cards[index] for index in sorted(cards)], turn


async def _take_cards(store: Any, uid: str, cards: list[tuple[str, dict[str, Any]]]) -> bool | None:
    """True when every card was taken, None when another "네" already took them."""
    taken = 0
    for run_id, _card in cards:
        try:
            consumed = await store.consume_pc_command_confirmation(uid, run_id)
        except Exception as exc:
            log_swallowed_failure(_LOG, event="chat_attachment_pc_confirm", stage="consume", exc=exc)
            consumed = False
        if consumed is True:
            taken += 1
        elif not taken:
            return None
    return taken == len(cards)


async def _run_confirmed(
    request: Any, store: Any, *, uid: str, conversation_id: str, reply: str,
    turn: str, cards: list[dict[str, Any]],
) -> dict[str, Any]:
    device_id = cards[0]["d"]
    session, _subject_id, workspace_id = await save._resolve_chat_owner(request, uid)
    if session is None:
        return _failed(ATTACHMENT_SAVE_ANSWER_FAILED, conversation_id)
    # The PC is the one stored with the question. The screen's choice may have
    # moved since, and a PC that is off is not replaced by another one.
    context = await resolve_pc_work_context(
        request, owner_id=uid, workspace_id=workspace_id,
        session_id=session.session_id, execution_device_id=device_id,
    )
    ready, reason = await pc_execution_readiness(
        request, session, owner_ref=uid, device_id=device_id, context=context,
    )
    if not ready:
        words = ATTACHMENT_SAVE_PC_REFUSED
        if reason == "device_offline":
            words = await offline_words(request.app.state, device_id, ATTACHMENT_SAVE_PC_OFFLINE,
                                        away=ATTACHMENT_SAVE_PC_AWAY)
        return _failed(words, conversation_id)
    roots, target = await save._resolve_roots(
        request, session=session, uid=uid, device_id=device_id,
    )
    if not roots or not isinstance(target, Mapping):
        return _failed(ATTACHMENT_SAVE_PC_REFUSED, conversation_id)
    entries = []
    for card in cards:
        reference = {"attachment_id": card["a"]}
        loaded = await save._load_save_attachment(request, uid, reference)
        if loaded is None:
            return _failed(ATTACHMENT_SAVE_CARD_CHANGED, conversation_id)
        entries.append({"attachment": reference, "attachment_id": card["a"],
                        "name": save._attachment_name(loaded.get("name"))})
    paths, unclear = plan_attachment_paths(roots, turn, [entry["name"] for entry in entries])
    if unclear is not None or any(
            _path_mark(path) != card["h"] for path, card in zip(paths, cards, strict=True)):
        return _failed(ATTACHMENT_SAVE_CARD_CHANGED, conversation_id)
    for entry, path in zip(entries, paths, strict=True):
        entry["path"] = path
    return await save._execute_entries(
        request, store, uid=uid, workspace_id=workspace_id, session=session,
        device_id=device_id, user_text=reply, entries=entries,
        conversation_id=conversation_id, wait_seconds=save._default_wait_seconds(request),
    )


async def resolve_pending_attachment_save(
    request: Any, *, uid: str, user_text: str, conversation_id: str | None,
) -> dict[str, Any] | None:
    """Save the attachments of the question this "네" answers, or None."""
    if not conversation_id or not is_affirmative_reply(user_text):
        return None
    store = getattr(request.app.state, "history_store", None)
    if any(not callable(getattr(store, name, None)) for name in (
            "list_recent_claw_runs", "get_conversation_model_context",
            "consume_pc_command_confirmation")):
        return None
    try:
        asked = await _question_cards(store, uid, conversation_id)
    except Exception as exc:
        log_swallowed_failure(_LOG, event="chat_attachment_pc_confirm", stage="read_cards", exc=exc)
        return None
    if asked is None:
        return None
    cards, turn = asked
    if not cards:
        payload = _failed(ATTACHMENT_SAVE_CARD_EXPIRED, conversation_id)
        await save.record_plain_answer(store, uid, conversation_id, user_text, payload)
        return payload
    taken = await _take_cards(store, uid, cards)
    if taken is None:
        return None
    if not taken or len(cards) != cards[0][1]["n"]:
        payload = _failed(ATTACHMENT_SAVE_CARD_CHANGED, conversation_id)
    else:
        try:
            payload = await _run_confirmed(
                request, store, uid=uid, conversation_id=conversation_id,
                reply=user_text, turn=turn, cards=[card for _run_id, card in cards],
            )
        except Exception as exc:
            log_swallowed_failure(_LOG, event="chat_attachment_pc_confirm", stage="run", exc=exc)
            payload = _failed(ATTACHMENT_SAVE_ANSWER_FAILED, conversation_id)
    await save.record_plain_answer(store, uid, conversation_id, user_text, payload)
    return payload


async def pending_attachment_response(
    request: Any, *, uid: str, user_text: str, conversation_id: str | None,
):
    payload = await resolve_pending_attachment_save(
        request, uid=uid, user_text=user_text, conversation_id=conversation_id,
    )
    if payload is None:
        return None
    from starlette.responses import JSONResponse

    return JSONResponse(payload)


__all__ = [
    "ATTACHMENT_SAVE_CARD_CHANGED",
    "ATTACHMENT_SAVE_CARD_EXPIRED",
    "ATTACHMENT_SAVE_PC_OFFLINE",
    "NOT_KEPT_PREFIX",
    "ask_attachment_save",
    "pending_attachment_response",
    "resolve_pending_attachment_save",
]

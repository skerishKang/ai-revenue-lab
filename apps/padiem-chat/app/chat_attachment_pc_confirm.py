"""The question before a Chat attachment save, and the "네" that answers it.

The question is stored as one card row per attachment. A row keeps the PC the
question was about, which question it belongs to and a digest of the path it
showed, never a browser-supplied value. "네" follows the same rules as the PC
command card: same conversation, inside the same confirm window, and only when
the stored turn right before it is the one the question was asked for.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
import uuid
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from starlette.responses import JSONResponse

from . import chat_attachment_pc_save as save
from .chat_attachment_pc_paths import plan_attachment_paths
from .chat_attachment_pc_result import (
    ATTACHMENT_SAVE_ANSWER_FAILED,
    ORIGINAL_UNAVAILABLE_PREFIX,
    original_unavailable_answer,
    run_result_reader,
)
from .chat_pc_drive import CHAT_PC_RUN_PREFIX, PC_WORK_FAILED_CODE, pc_execution_readiness
from .history_constants import MAX_HISTORY_TITLE_CHARS, PRODUCT_SCOPE_CHAT
from .history_run_summary import MAX_RUN_RESULT_SUMMARY_CHARS
from .mcp_pc_attachment import pick_attachment_root
from .pc_command_confirmation import (
    ACTION_PC_COMMAND,
    ATTACHMENT_REMOVED_PREFIX,
    ATTACHMENT_STOPPED_PREFIX,
    ATTACHMENT_DENIED_PREFIX,
    ATTACHMENT_PENDING_PREFIX as PENDING_PREFIX,
    ATTACHMENT_TAKEN_PREFIX,
    STATUS_AWAITING_CONFIRMATION,
    STATUS_CANCELLED,
    STATUS_EXPIRED,
    binds_row_to_turn,
    is_affirmative_reply,
    select_pending_command_row,
)
from .pc_dispatch_ttl import answer_window_ended
from .pc_helper_away import HELPER_AWAY_TEXT, offline_words
from .pc_work_context import resolve_pc_work_context
from .swallowed_failure_log import log_swallowed_failure
from .tus_chat_attachment import chat_attachment_store

_LOG = logging.getLogger(__name__)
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


def _path_mark(path: str, entry: Mapping[str, Any]) -> str:
    # Keep the bounded card shape while binding both the destination and original.
    identity = json.dumps([
        path, entry.get("destination"), entry.get("attachment_id"), entry.get("name"), entry.get("sha256"),
    ], ensure_ascii=False)
    return hashlib.blake2s(identity.encode("utf-8"), digest_size=6).hexdigest()


def _pending_summary(card: Mapping[str, Any]) -> str | None:
    summary = PENDING_PREFIX + json.dumps(
        {"a": card["attachment_id"], "d": card["device_id"], "q": card["question"],
         "n": card["count"], "i": card["index"], "h": _path_mark(card["path"], card)},
        ensure_ascii=False, separators=(",", ":"),
    )
    # The store cuts a longer summary, and a cut record cannot be read back.
    return summary if len(summary) <= MAX_RUN_RESULT_SUMMARY_CHARS else None


def _parse_pending_summary(summary: Any) -> dict[str, Any] | None:
    if not isinstance(summary, str) or not summary.startswith((
            PENDING_PREFIX, ATTACHMENT_TAKEN_PREFIX, ATTACHMENT_REMOVED_PREFIX, ATTACHMENT_STOPPED_PREFIX)):
        return None
    try:
        value = json.loads(summary.partition(":")[2])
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
        "destination": pick_attachment_root(roots, entry["path"]),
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
    message_id = staged[0] + "_question"
    try:
        stored = await store.append_step_result_message(
            user_id=uid, run_id=staged[0], message_id=message_id, content=answer,
        )
    except Exception as exc:
        log_swallowed_failure(_LOG, event="chat_attachment_pc_confirm", stage="question", exc=exc)
        stored = False
    if stored is not True:
        # The append may have committed before its acknowledgement was lost.
        try:
            stored = await store._first(
                "SELECT m.id FROM conversations c JOIN messages m ON m.conversation_id=c.id "
                "WHERE c.id=? AND c.user_id=? AND c.product_scope=? AND c.deleted_at IS NULL "
                "AND m.id=? AND m.role='assistant' AND m.content=?",
                cid, uid, PRODUCT_SCOPE_CHAT, message_id, answer,
            )
        except Exception as exc:
            log_swallowed_failure(_LOG, event="chat_attachment_pc_confirm", stage="read_question", exc=exc)
            stored = False
        if not stored:
            for run_id in staged:
                await save._set_run_status(store, uid, run_id, STATUS_CANCELLED)
            return {**_failed(ATTACHMENT_SAVE_ANSWER_FAILED, cid), "recorded": True}
    return {"answer": answer, "turn_status": "needs_confirmation",
            "conversation_id": cid, "recorded": True}


async def _question_cards(
    store: Any, uid: str, conversation_id: str, *, replay: bool = False,
) -> tuple[list[tuple[str, dict[str, Any]]], str] | None:
    """Only the latest stored question or its own approval can select this group."""
    rows = await store.list_recent_claw_runs(uid, conversation_id=conversation_id)
    group = {row["run_id"]: row for row in rows if row.get("action") == ACTION_PC_COMMAND}
    if not group:
        return None
    # The question message and the answering user message are server-derived.
    # A later turn, even one with the same title, cannot reopen an older card.
    marker = await store._first(
        "SELECT m.id, (SELECT u.id FROM messages u WHERE u.conversation_id=c.id "
        "AND u.role='user' ORDER BY u.sequence_number DESC LIMIT 1) AS last_user "
        "FROM conversations c JOIN messages m ON m.conversation_id=c.id "
        "WHERE c.id=? AND c.user_id=? AND c.product_scope=? AND c.deleted_at IS NULL "
        "AND m.sequence_number=(SELECT MAX(sequence_number) FROM messages WHERE conversation_id=c.id)",
        conversation_id, uid, PRODUCT_SCOPE_CHAT,
    )
    if not marker:
        return None
    key, _, phase = marker["id"].rpartition("_")
    if phase not in ("question", "refused"):
        key, _, phase = str(marker["last_user"]).rpartition("_")
        if not replay or phase != "approved":
            return None
    lead = group.get(key)
    if not lead:
        return None
    if phase == "refused" or str(lead.get("result_summary")).startswith(ATTACHMENT_DENIED_PREFIX):
        return [(key, {"used": True, "i": 0, "n": 1})], ""
    asked = _parse_pending_summary(lead.get("result_summary"))
    if not asked or asked["i"] != 0:
        return None
    # A winner may have appended its own approval after the list was read.
    used = phase == "approved" or lead["status"] in (STATUS_CANCELLED, "failed")
    if used and not replay:
        return None
    turn = ""
    if not used:
        if not select_pending_command_row([lead], conversation_id=conversation_id, now=datetime.now(timezone.utc)):
            return [(key, {"expired": True})], ""
        context = await store.get_conversation_model_context(uid, conversation_id, product_scope=PRODUCT_SCOPE_CHAT)
        messages = context.get("messages", []) if context else []
        turn = next((m["content"] for m in reversed(messages) if m.get("role") == "user"), "")
        if not binds_row_to_turn(lead, turn):
            if not replay:
                return None
            used = True
    cards = []
    for run_id, row in group.items():
        card = _parse_pending_summary(row.get("result_summary"))
        if card and card["q"] == asked["q"] and card["d"] == asked["d"] and card["n"] == asked["n"]:
            card["card_id"] = run_id
            card["pending_summary"] = row["result_summary"]
            card["leader_id"] = key
            # The one-use card stays retired. Its execution handle is reproducible
            # across processes even when the caller never received the first reply.
            card["execution"] = CHAT_PC_RUN_PREFIX + uuid.uuid5(uuid.NAMESPACE_URL, run_id).hex
            card["used"] = used
            cards.append((run_id, card))
    return sorted(cards, key=lambda pair: pair[1]["i"]), turn


async def _read_card(request, store, uid, run_id, *, execution=None):
    """Poll only reads, within the same window as a first attachment result."""
    origin = None
    try:
        async with asyncio.timeout(save._default_wait_seconds(request)):
            while True:
                try:
                    origin = await store.get_claw_run(uid, run_id)
                    if not execution or not origin or origin["status"] == "failed" or not str(
                            origin.get("result_summary")).startswith(ATTACHMENT_TAKEN_PREFIX):
                        return origin, None, None
                    row = await store.get_claw_run(uid, execution)
                    if row:
                        result = await run_result_reader(store)(uid, execution, origin["conversation_id"])
                        return origin, row, result.get("answer") if result else None
                except Exception as exc:
                    origin = None
                    log_swallowed_failure(_LOG, event="chat_attachment_pc_confirm", stage="read_receipt", exc=exc)
                await asyncio.sleep(save.RESULT_POLL_SECONDS)
    except TimeoutError:
        if origin is None:
            raise
        return origin, None, None


async def _take_cards(request, store, uid, cards) -> bool:
    """Only this request's own durable receipts permit a dispatch."""
    owner = secrets.token_urlsafe(9)
    originals = json.dumps({card["execution"]: card["a"] for _, card in cards})
    question = cards[0][0] + "_question"
    for run_id, card in cards:
        receipt = {key: card[key] for key in "adqni"}
        receipt["h"] = owner
        claimed = ATTACHMENT_TAKEN_PREFIX + json.dumps(receipt, ensure_ascii=False, separators=(",", ":"))
        try:
            if not await store.consume_pc_command_confirmation(
                uid, run_id, attachment_claim=(question, card["pending_summary"], claimed, originals),
            ):
                return False
        except Exception as exc:
            log_swallowed_failure(_LOG, event="chat_attachment_pc_confirm", stage="consume", exc=exc)
        row, _, _ = await _read_card(request, store, uid, run_id)
        if not row or row["status"] != STATUS_CANCELLED or row.get("result_summary") != claimed:
            return False
    return True


async def _run_confirmed(
    request: Any, store: Any, *, uid: str, conversation_id: str, reply: str,
    turn: str, cards: list[dict[str, Any]], authorize=None,
) -> dict[str, Any] | JSONResponse:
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
    if not roots or not isinstance(target, Mapping) or target.get("device_id", device_id) != device_id:
        return _failed(ATTACHMENT_SAVE_PC_REFUSED, conversation_id)
    entries = []
    for card in cards:
        reference = {"attachment_id": card["a"]}
        loaded = await save._load_save_attachment(request, uid, reference)
        if loaded is None:
            return _failed(ATTACHMENT_SAVE_CARD_CHANGED, conversation_id)
        entries.append({"attachment": reference, "attachment_id": card["a"], "approval": card,
                        "name": save._attachment_name(loaded.get("name")), "sha256": loaded["sha256"]})
    paths, unclear = plan_attachment_paths(roots, turn, [entry["name"] for entry in entries])
    if unclear is not None:
        return _failed(ATTACHMENT_SAVE_CARD_CHANGED, conversation_id)
    for entry, path in zip(entries, paths, strict=True):
        entry["path"] = path
        entry["destination"] = pick_attachment_root(roots, path)
        if not entry["destination"] or _path_mark(path, entry) != entry["approval"]["h"]:
            return _failed(ATTACHMENT_SAVE_CARD_CHANGED, conversation_id)
    if authorize is not None:
        decision = await authorize()
        if decision is not None and not decision.allowed:
            from .chat_routes import _usage_denied_response

            return _usage_denied_response(decision)
    return await save._execute_entries(
        request, store, uid=uid, workspace_id=workspace_id, session=session,
        device_id=device_id, user_text=reply, entries=entries,
        conversation_id=conversation_id, wait_seconds=save._default_wait_seconds(request),
    )


def _unconfirmed(conversation_id):
    return {"answer": "PC에 저장됐는지 확인하지 못했습니다. 기존 실행 결과를 확인해 주세요.",
            "turn_status": "result_unconfirmed", "conversation_id": conversation_id}


async def _replay(request, store, uid, conversation_id, cards):
    """A losing request can observe the winner's decision, never finish it."""
    results = []
    awaiting_stage = False
    for card_id, card in cards:
        run_id = card.get("execution")
        origin, row, answer = await _read_card(request, store, uid, card_id, execution=run_id)
        if not origin or origin.get("conversation_id") != conversation_id or origin.get("action") != ACTION_PC_COMMAND:
            return _failed(ATTACHMENT_SAVE_CARD_CHANGED, conversation_id)
        summary = str(origin.get("result_summary"))
        if summary.startswith(ATTACHMENT_DENIED_PREFIX):
            reason = summary.removeprefix(ATTACHMENT_DENIED_PREFIX)
            if reason.startswith("["):
                status, error, after = json.loads(reason)
                return JSONResponse({"error": error}, status_code=status,
                                    headers={"Retry-After": after} if after is not None else None)
            return _failed(reason, conversation_id)
        if origin["status"] == STATUS_EXPIRED or (not run_id and origin["status"] == STATUS_AWAITING_CONFIRMATION):
            return _failed(ATTACHMENT_SAVE_CARD_EXPIRED, conversation_id)
        if summary.startswith(ATTACHMENT_REMOVED_PREFIX):
            return _failed("첨부 원본이 정리 중이거나 없어 PC에 보내지 않았습니다.", conversation_id)
        if not summary.startswith(ATTACHMENT_TAKEN_PREFIX) or not run_id:
            return _failed("저장 요청이 취소되어 PC에 보내지 않았습니다." if origin["status"] == STATUS_CANCELLED
                           else ATTACHMENT_SAVE_CARD_CHANGED, conversation_id)
        name = "첨부 파일"
        if row is None:
            status = "failed" if origin["status"] == "failed" else "in_progress"
            if status == "in_progress":
                if answer_window_ended(origin):
                    return _unconfirmed(conversation_id)
                awaiting_stage = True
        elif row.get("conversation_id") != conversation_id or row.get("action") != "pc_files_query":
            return _failed(ATTACHMENT_SAVE_CARD_CHANGED, conversation_id)
        elif answer:
            # The owner's cancellation stays terminal. A late, verified file
            # receipt still tells what happened, without reopening that run.
            status = "failed" if answer.startswith((save.failed_answer(""), original_unavailable_answer(""))) else "completed"
        elif row["status"] in ("cancelled", "timed_out", "failed", "completed"):
            return _unconfirmed(conversation_id)
        else:
            status = "in_progress"
        if status == "failed" and answer:
            name = answer.removeprefix(save.failed_answer("")).removeprefix(original_unavailable_answer(""))
        elif status != "completed":
            files = chat_attachment_store(request)
            meta = await files.read_owner_attachment_meta(uid, card["a"]) if files else None
            if meta and meta.get("name"):
                name = save._attachment_name(meta["name"])
            if status == "failed":
                answer = save.failed_answer(name)
        results.append({"name": name, "status": status, "answer": answer, "run_id": run_id})
    reply = save._turn_payload(request, results)
    if awaiting_stage:
        reply["answer"] = _unconfirmed(conversation_id)["answer"]
    return {**reply, "conversation_id": conversation_id}


async def resolve_pending_attachment_save(
    request: Any, *, uid: str, user_text: str, conversation_id: str | None,
) -> dict[str, Any] | JSONResponse | None:
    """Choose the question once, before either address can count a general turn."""
    if not conversation_id or not is_affirmative_reply(user_text):
        return None
    store = getattr(request.app.state, "history_store", None)
    if store is None or not callable(getattr(store, "list_recent_claw_runs", None)):
        return None
    authorize = getattr(getattr(request, "state", None), "attachment_authorize", None)
    asked = await _question_cards(store, uid, conversation_id, replay=authorize is not None)
    if asked is None:
        return None
    cards, turn = asked
    if cards and cards[0][1].get("expired"):
        leader = cards[0][0]
        await store.append_step_result_message(user_id=uid, run_id=leader,
                                               message_id=leader + "_refused", content=ATTACHMENT_SAVE_CARD_EXPIRED)
        return _failed(ATTACHMENT_SAVE_CARD_EXPIRED, conversation_id)
    if not cards or len(cards) != cards[0][1]["n"] or any(card["i"] != i for i, (_, card) in enumerate(cards)):
        return _failed(ATTACHMENT_SAVE_CARD_CHANGED, conversation_id)
    if cards[0][1]["used"] or not await _take_cards(request, store, uid, cards):
        return await _replay(request, store, uid, conversation_id, cards)
    payload = await _run_confirmed(
        request, store, uid=uid, conversation_id=conversation_id, reply=user_text,
        turn=turn, authorize=authorize, cards=[card for _, card in cards],
    )
    if isinstance(payload, dict) and payload.pop("recorded", False):
        return payload
    # A refusal before dispatch belongs to the question, not to a new exchange.
    leader = cards[0][0]
    if isinstance(payload, JSONResponse):
        reason = json.dumps([payload.status_code, json.loads(bytes(payload.body))["error"],
                             payload.headers.get("retry-after")], ensure_ascii=False, separators=(",", ":"))
    else:
        reason = payload["answer"]
    receipt = ATTACHMENT_DENIED_PREFIX + reason
    if len(receipt) > MAX_RUN_RESULT_SUMMARY_CHARS:
        return _unconfirmed(conversation_id)
    await store.update_claw_run_status(uid, leader, "failed", result_summary=receipt)
    if isinstance(payload, dict):
        await store.append_step_result_message(user_id=uid, run_id=leader,
                                               message_id=leader + "_refused", content=reason)
    return payload


async def pending_attachment_response(
    request: Any, *, uid: str, user_text: str, conversation_id: str | None, authorize=None,
):
    from .turn_save_recovery import finish_save

    if authorize is not None:
        request.state.attachment_authorize = authorize
    work = resolve_pending_attachment_save(request, uid=uid, user_text=user_text, conversation_id=conversation_id)
    try:
        payload = await finish_save(work) if authorize is not None else await work
    except Exception as exc:
        log_swallowed_failure(_LOG, event="chat_attachment_pc_confirm", stage="read_result", exc=exc)
        payload = _unconfirmed(conversation_id)
    finally:
        if authorize is not None:
            del request.state.attachment_authorize
    if payload is None or isinstance(payload, JSONResponse):
        return payload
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

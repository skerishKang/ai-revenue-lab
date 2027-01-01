"""First-party Chat attachment save to the owner's verified PC.

The attachment stays the only source of bytes. The server stages the owner's
run, sends the same verified chunk/commit commands the external tool lane
uses, and answers only with the path and byte size the PC re-read.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import re
from collections.abc import Mapping
from typing import Any

from .chat_pc_drive import (
    PC_WORK_FAILED_CODE,
    _new_lane_run_id,
    _resolve_chat_owner,
    pc_write_intent,
    resolve_chat_pc_stream_context,
)
from .chat_attachment_pc_paths import (
    plan_attachment_paths, plan_question, single_attachment_needs_confirmation,
)
from .chat_attachment_pc_result import (
    ATTACHMENT_SAVE_ANSWER_FAILED,
    SAVE_TITLE_PREFIX,
    UNCONFIRMED_NAMES_PREFIX,
    existing_answer,
    failed_answer,
    original_unavailable_answer,
    saved_answer,
    saved_failure_reason,
    settle_attachment_save,
    verified_saved_bytes,
)
from .history_constants import MAX_HISTORY_TITLE_CHARS, PRODUCT_SCOPE_CHAT
from .mcp_pc_attachment import (
    load_owner_attachment,
    queue_attachment_commands,
    read_pc_dispatch_output,
    resolve_attachment_target,
    write_confirmation_required,
)
from .pc_dispatch_wait_window import (
    PC_DISPATCH_NO_RESULT_CODE,
    await_pc_dispatch,
    note_result_still_pending,
    note_wait_reason,
    pc_wait_text,
)
from .pc_file_exchange_routes import RESULT_POLL_SECONDS
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

ATTACHMENT_SAVE_NEED_CLARIFY = (
    "첨부 원본을 그대로 저장할까요, 아니면 내용을 만들어 저장할까요?"
)
ATTACHMENT_SAVE_ANSWER_NO_FILE = (
    "PC에 저장할 첨부 파일이 없어요. 저장할 파일을 붙여 다시 보내 주세요."
)
_PC_SAVE_DESTINATION = re.compile(
    r"(PC|pc|컴퓨터|바탕화면|폴더|다운로드|드라이브)", re.IGNORECASE,
)
_TRANSFORM_INTENT = re.compile(
    r"(요약|번역|정리|다듬|바꿔|변환|편집|수정|고쳐|압축|합쳐|합치|분할"
    r"|만들|작성|써\s*줘|작성해|생성|기획|재작성|처리해)",
    re.IGNORECASE,
)
_ORIGINAL_INTENT = re.compile(r"(원본|그대로|있는 그대로)", re.IGNORECASE)


def attachment_save_kind(user_text: Any, raw: Any) -> str | None:
    """original / transform / clarify / None for one attachment turn."""
    if not isinstance(user_text, str) or not pc_write_intent(user_text):
        return None
    if not _PC_SAVE_DESTINATION.search(user_text):
        if not (isinstance(raw, Mapping) and raw.get("device_id") is not None):
            return None
    transform = bool(_TRANSFORM_INTENT.search(user_text))
    original = bool(_ORIGINAL_INTENT.search(user_text))
    if transform and original:
        return "clarify"
    if transform:
        return "transform"
    return "original"


def attachment_pc_save_request(user_text: Any, raw: Any) -> bool:
    return attachment_save_kind(user_text, raw) == "original"


def _attachment_name(value: Any) -> str:
    if not isinstance(value, str):
        return "attachment"
    name = value.replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not name:
        return "attachment"
    try:
        from padiem_ai_core.document_normalization import normalize_document_name

        return normalize_document_name(name)
    except Exception as exc:
        log_swallowed_failure(_LOG, event="chat_attachment_pc_save", stage="attachment_name", exc=exc)
        return name


_TEXT_DOCUMENT_MEDIA = frozenset({
    "text/plain", "text/markdown", "text/csv", "application/json",
})
_TEXT_DOCUMENT_SUFFIXES = (".txt", ".md", ".markdown", ".csv", ".json")


def _text_document_is_original(attachment: Any, name: str, text: str) -> bool:
    """True only for a plain text file whose text still is its own content."""
    if not name.lower().endswith(_TEXT_DOCUMENT_SUFFIXES):
        return False
    media_type = getattr(attachment, "media_type", None)
    if isinstance(media_type, str) and media_type and media_type != "application/octet-stream":
        if media_type not in _TEXT_DOCUMENT_MEDIA:
            return False
    if getattr(attachment, "truncated", None) is True:
        return False
    status = getattr(attachment, "status", None)
    if isinstance(status, str) and status.lower() == "truncated":
        return False
    warnings = getattr(attachment, "warnings", ())
    if isinstance(warnings, (list, tuple)) and warnings:
        return False
    # A replacement character means decoding already lost part of the file.
    return "\ufffd" not in text


def _inline_loaded(attachment: Any) -> dict[str, Any] | None:
    name = _attachment_name(getattr(attachment, "name", None))
    media_type = getattr(attachment, "media_type", None) or "application/octet-stream"
    data = getattr(attachment, "binary_data", None)
    if isinstance(data, bytes) and data:
        return {
            "name": name, "media_type": media_type, "body": data,
            "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
        }
    text = getattr(attachment, "text", None)
    if isinstance(text, str) and text:
        # An extracted PDF/DOCX/HWPX/XLSX text is not the original file. Only
        # text files whose text is the file itself may use the text as bytes.
        original = getattr(attachment, "original_text", None)
        source = original if isinstance(original, str) and original else text
        if not _text_document_is_original(attachment, name, source):
            return None
        if not isinstance(original, str) or not original:
            byte_size = getattr(attachment, "byte_size", None)
            if (type(byte_size) is int and byte_size > 0
                    and byte_size != len(source.encode("utf-8"))):
                return None
            segments = getattr(attachment, "segments", None)
            if segments:
                try:
                    if len(segments) != 1 or getattr(segments[0], "text", None) != text:
                        return None
                except TypeError:
                    return None
        data = source.encode("utf-8")
        return {
            "name": name, "media_type": media_type, "body": data,
            "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
        }
    encoded = getattr(attachment, "base64_data", None)
    if isinstance(encoded, str) and encoded:
        try:
            data = base64.b64decode(encoded, validate=True)
        except ValueError:
            return None
        if data:
            return {
                "name": name, "media_type": media_type, "body": data,
                "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
            }
    return None


async def _load_save_attachment(request: Any, uid: str, attachment: Any) -> dict[str, Any] | None:
    file_id = getattr(attachment, "file_id", None)
    if not isinstance(file_id, str) or not file_id:
        file_id = attachment.get("file_id") if isinstance(attachment, Mapping) else None
    if not isinstance(file_id, str) or not file_id:
        file_id = attachment.get("attachment_id") if isinstance(attachment, Mapping) else None
    if isinstance(file_id, str) and file_id:
        loaded, failure = await load_owner_attachment(request, uid, file_id)
        if failure is None and isinstance(loaded, Mapping):
            if hashlib.sha256(loaded["body"]).hexdigest() != loaded["sha256"]:
                return None
            result = dict(loaded)
            meta = result.get("meta")
            if isinstance(meta, Mapping) and meta.get("attachment_id", file_id) != file_id:
                return None
            result["attachment_id"] = file_id
            return result
        return None
    return _inline_loaded(attachment)


async def _resolve_roots(request: Any, *, session: Any, uid: str, device_id: str):
    from .oracle_mesh_read_return_routes import _engine_pc_files_target

    try:
        resolved, error = await _engine_pc_files_target(
            request, session=session, selected_device_id=device_id, user_id=uid,
        )
    except Exception as exc:
        log_swallowed_failure(_LOG, event="chat_attachment_pc_save", stage="resolve_roots", exc=exc)
        return None, None
    if error is not None or not isinstance(resolved, Mapping) or resolved.get("authorized") is not True:
        return None, None
    return list(resolved.get("roots") or []), resolved.get("target")


def _default_wait_seconds(request: Any) -> float:
    from .orchestration_routes import DEFAULT_ANSWER_BUDGET_MS, _answer_budget_seconds
    from .orchestration_timing import OrchestrationTiming

    try:
        return _answer_budget_seconds(request, OrchestrationTiming())
    except Exception as exc:
        log_swallowed_failure(_LOG, event="chat_attachment_pc_save", stage="answer_budget", exc=exc)
        return DEFAULT_ANSWER_BUDGET_MS / 1000.0


async def _stage_run(
    store: Any, *, uid: str, workspace_id: str, conversation_id: str | None,
    user_text: str, first: bool, approval: dict[str, Any] | None = None,
) -> tuple[str | None, str | None]:
    run_id = approval["execution"] if approval else _new_lane_run_id()
    if first and approval and not callable(getattr(store, "record_chat_pc_drive_run", None)):
        return None, None
    if first and callable(getattr(store, "record_chat_pc_drive_run", None)):
        try:
            staged_id = await store.record_chat_pc_drive_run(
                user_id=uid, run_id=run_id, workspace_id=workspace_id,
                user_text=user_text, conversation_id=conversation_id,
                action="pc_files_query", title_prefix=SAVE_TITLE_PREFIX,
                user_message_id=approval["leader_id"] + "_approved" if approval else None,
                stage_run=not approval,
            )
            if not approval:
                return run_id, staged_id
            # Keep the one approval message even if the first execution fails.
            if not staged_id or staged_id != conversation_id:
                return None, None
        except Exception as exc:
            log_swallowed_failure(_LOG, event="chat_attachment_pc_save", stage="stage_run", exc=exc)
            return None, None
    if not callable(getattr(store, "record_claw_run", None)):
        return None, None
    try:
        await store.record_claw_run(
            user_id=uid, run_id=run_id, channel="web", action="pc_files_query",
            title=(SAVE_TITLE_PREFIX + user_text.strip())[:MAX_HISTORY_TITLE_CHARS],
            status="pending", conversation_id=conversation_id,
            workspace_id=workspace_id,
        )
    except Exception as exc:
        log_swallowed_failure(_LOG, event="chat_attachment_pc_save", stage="stage_next_run", exc=exc)
        return None, conversation_id if approval else None
    return run_id, conversation_id


async def _poll_dispatch(
    request: Any, store: Any, *, uid: str, run_id: str, job_id: str,
    loaded: Mapping[str, Any], target: Mapping[str, Any],
) -> dict[str, str] | None:
    """The saved or refused answer once the PC proved it, or None on failure."""
    reader = getattr(store, "get_pc_output_dispatch_for_owner", None)
    if not callable(reader):
        return None
    while True:
        try:
            row = await reader(user_id=uid, dispatch_id=job_id)
        except Exception as exc:
            # An unreadable queue says nothing about the save itself, so it is
            # asked again inside the same wait instead of being called a failure.
            log_swallowed_failure(_LOG, event="chat_attachment_pc_save", stage="poll_row", exc=exc)
            await asyncio.sleep(RESULT_POLL_SECONDS)
            continue
        state = row.get("state") if isinstance(row, Mapping) else None
        if state == "done":
            exit_code = row.get("exit_code")
            if type(exit_code) is int and exit_code != 0:
                return None
            private_row = dict(row)
            private_row.setdefault("run_id", run_id)
            try:
                text, _run_row = await read_pc_dispatch_output(
                    request, uid=uid, private_row=private_row,
                )
            except Exception as exc:
                log_swallowed_failure(_LOG, event="chat_attachment_pc_save", stage="result_read", exc=exc)
                text = None
            if text is None:
                await asyncio.sleep(RESULT_POLL_SECONDS)
                continue
            size = verified_saved_bytes(
                text, expected_bytes=loaded["size"], expected_sha256=loaded["sha256"],
            )
            if size is not None:
                return {"status": "completed", "answer": saved_answer(target.get("target_path"), size)}
            if saved_failure_reason(text) == "target_exists":
                return {"status": "needs_confirmation", "answer": existing_answer(target.get("target_path"))}
            return None
        if state not in {"pending", "received", "store_failed"}:
            return None
        await asyncio.sleep(RESULT_POLL_SECONDS)


async def _set_run_status(store: Any, uid: str, run_id: str, status: str) -> None:
    update = getattr(store, "update_claw_run_status", None)
    if not callable(update):
        return
    try:
        await update(uid, run_id, status)
    except Exception as exc:
        log_swallowed_failure(_LOG, event="chat_attachment_pc_save", stage="update_status", exc=exc)


def _turn_payload(request: Any, results: list[dict[str, Any]]) -> dict[str, Any]:
    """One turn answer for every attachment of the request.

    The parts that already ended are told now. A part still on its way is named
    by its own run, so the screen can follow every one of them to its end.
    """
    settled = [item for item in results if item["status"] != "in_progress"]
    running = [item for item in results if item["status"] == "in_progress"]
    lines = [item["answer"] for item in settled]
    failed_names = [item["name"] for item in settled if item["status"] == "failed"]
    needs = any(item["status"] == "needs_confirmation" for item in settled)
    answer = "\n".join([*lines, pc_wait_text("waiting", request)] if running else lines)
    payload: dict[str, Any] = {
        "orchestration": {
            "events": [], "approval_pause": None, "continuation_ref": None, "answer": answer,
        },
        "answer": answer,
        "decision_status": None,
        "turn_status": ("in_progress" if running else "needs_confirmation" if needs
                        else "failed" if failed_names else "complete"),
    }
    if running:
        payload["pc_pending"] = True
        payload["run_id"] = running[0]["run_id"]
        payload["pc_pending_runs"] = [
            {"run_id": item["run_id"], "no_result": UNCONFIRMED_NAMES_PREFIX + item["name"]}
            for item in running
        ]
        if lines:
            payload["pc_settled_answer"] = "\n".join(lines)
            payload["pc_settled_failed"] = bool(failed_names)
    elif failed_names:
        payload["error_code"] = PC_WORK_FAILED_CODE
    if failed_names:
        payload["failed_attachment_names"] = failed_names
    return payload


async def _queue_entry(
    request: Any, *, uid: str, workspace_id: str, session: Any,
    device_id: str, entry: dict[str, Any], run_id: str,
) -> tuple[dict[str, Any], dict[str, Any], str | None] | None:
    """Send one attachment to the PC, or None when it could not be sent."""
    if entry.get("load_failed"):
        return None
    loaded = await _load_save_attachment(request, uid, entry["attachment"])
    if loaded is None or (entry.get("approval") and (
            loaded["sha256"] != entry["sha256"] or _attachment_name(loaded.get("name")) != entry["name"])):
        entry["unavailable"] = True
        return None
    target, failure = await resolve_attachment_target(
        request, session=session, uid=uid, device_id=device_id, path=entry["path"],
    )
    if failure is not None or target is None or target["target"].get("device_id", device_id) != device_id:
        return None
    if entry.get("approval"):
        root, relative = entry["destination"]
        if ((target["root"], target["relative"]) != (root, relative)
                or target["target_path"] != root.rstrip("/\\") + "/" + relative):
            return None
    try:
        queued, failure = await queue_attachment_commands(
            request, run_id=run_id, device_id=device_id,
            trusted_owner=(session, uid, workspace_id), loaded=loaded, target=target,
            attachment_id=loaded.get("attachment_id") or entry.get("attachment_id"),
            path=target.get("relative") or entry["path"],
            chat_save={"name": entry["name"], "target_path": target.get("target_path")},
            approved_path=entry["path"] if entry.get("approval") else None,
        )
    except OSError as exc:
        log_swallowed_failure(_LOG, event="chat_attachment_pc_save", stage="queue_ack", exc=exc)
        return loaded, target, None
    if queued is None and (not failure or failure.get("code") in {
            "pc_attachment_dispatch_failed", "oracle_mesh_command_uncertain", "oracle_mesh_dispatch_unavailable"}):
        return loaded, target, None
    if failure is not None or queued is None:
        return None
    return loaded, target, queued["dispatch_id"]


async def _entry_result(
    request: Any, store: Any, *, uid: str, run_id: str, name: str,
    sent: tuple[dict[str, Any], dict[str, Any], str | None] | None, wait_seconds: float,
    unavailable: bool = False,
) -> dict[str, Any]:
    answer = None
    status = "failed"
    if sent is not None:
        loaded, target, job_id = sent
        # An absent acknowledgment is not proof that no command was accepted.
        ended = False
        result = None
        if job_id is not None:
            ended, result = await await_pc_dispatch(
                _poll_dispatch(request, store, uid=uid, run_id=run_id, job_id=job_id,
                               loaded=loaded, target=target),
                wait_seconds=wait_seconds,
            )
        if not ended:
            # Nothing is stored for a wait: the PC's own report ends this run.
            await _set_run_status(store, uid, run_id, "running")
            return {"status": "in_progress", "name": name, "run_id": run_id}
        if isinstance(result, Mapping):
            status = str(result.get("status") or "failed")
            answer = str(result.get("answer") or "") or None
    if answer is None:
        status = "failed"
        answer = (original_unavailable_answer(name) if unavailable
                  else failed_answer(name))
    store_status = "completed" if status == "completed" else "failed"
    await settle_attachment_save(store, uid=uid, run_id=run_id, answer=answer, status=store_status)
    return {"status": status, "name": name, "run_id": run_id, "answer": answer}


async def _execute_entries(
    request: Any, store: Any, *, uid: str, workspace_id: str, session: Any,
    device_id: str, user_text: str, entries: list[dict[str, Any]],
    conversation_id: str | None, wait_seconds: float,
) -> dict[str, Any]:
    """Send every attachment first, then wait for all of them together."""
    cid = conversation_id
    staged: list[tuple[str, dict[str, Any]]] = []
    results: list[dict[str, Any]] = []
    first = True
    approval_failed = False
    for entry in entries:
        approval = entry.get("approval")
        # Never repeat an unacknowledged approval insert for the next file.
        if approval_failed:
            run_id, staged_cid = None, None
        else:
            run_id, staged_cid = await _stage_run(
                store, uid=uid, workspace_id=workspace_id, conversation_id=cid,
                user_text=user_text, first=first, approval=approval,
            )
            approval_failed = bool(first and approval and staged_cid is None)
        if staged_cid is not None:
            first = False
        if run_id is None or staged_cid is None:
            if approval:
                # A stage write can land before its reply is lost. No command
                # was sent for that entry, so neither row should stay pending.
                await _set_run_status(store, uid, approval["card_id"], "failed")
                await _set_run_status(store, uid, approval["execution"], "failed")
            results.append({"status": "failed", "name": entry["name"],
                            "answer": failed_answer(entry["name"])})
            continue
        cid = staged_cid
        staged.append((run_id, entry))
    if not staged and not (entries and entries[0].get("approval")):
        return _failed_payload()
    sent = []
    for run_id, entry in staged:
        try:
            sent.append(await _queue_entry(
                request, uid=uid, workspace_id=workspace_id, session=session,
                device_id=device_id, entry=entry, run_id=run_id,
            ))
        except Exception as exc:
            log_swallowed_failure(_LOG, event="chat_attachment_pc_save", stage="queue_entry", exc=exc)
            sent.append(None)
    results.extend(await asyncio.gather(*(
        _entry_result(request, store, uid=uid, run_id=run_id, name=entry["name"],
                      sent=part, wait_seconds=wait_seconds,
                      unavailable=bool(entry.get("load_failed") or entry.get("unavailable")))
        for (run_id, entry), part in zip(staged, sent, strict=True)
    )))
    payload = _turn_payload(request, results)
    if payload.get("pc_pending"):
        note_wait_reason(PC_DISPATCH_NO_RESULT_CODE)
        note_result_still_pending(payload["run_id"])
    payload["conversation_id"] = cid
    payload["recorded"] = True
    return payload


def _failed_payload(answer: str = ATTACHMENT_SAVE_ANSWER_FAILED) -> dict[str, Any]:
    return {"answer": answer, "turn_status": "failed", "error_code": PC_WORK_FAILED_CODE}


async def run_chat_attachment_pc_save(
    request: Any, *, store: Any, uid: str, raw: Any, user_text: str,
    attachments: Any, conversation_id: str | None, wait_seconds: float | None = None,
) -> dict[str, Any]:
    """Save all attachments or report the failed ones by name."""
    if not uid or store is None or not attachments:
        return _failed_payload()
    kind = attachment_save_kind(user_text, raw)
    if kind == "clarify":
        return {"answer": ATTACHMENT_SAVE_NEED_CLARIFY, "turn_status": "needs_confirmation"}
    if kind == "transform":
        return _failed_payload()
    try:
        session, _subject_id, workspace_id = await _resolve_chat_owner(request, uid)
        context = await resolve_chat_pc_stream_context(
            request, uid=uid,
            requested_device_id=(raw.get("device_id") if isinstance(raw, Mapping) else None),
            user_text=user_text,
        )
    except Exception as exc:
        log_swallowed_failure(_LOG, event="chat_attachment_pc_save", stage="pc_context", exc=exc)
        session, workspace_id, context = None, "", None
    if not isinstance(context, Mapping) or session is None:
        return _failed_payload()
    tools = context.get("pc_tools")
    device_id = tools.get("device_id") if isinstance(tools, Mapping) else None
    if not isinstance(device_id, str) or not device_id:
        return _failed_payload()
    roots, target_resolved = await _resolve_roots(
        request, session=session, uid=uid, device_id=device_id,
    )
    if not roots or not isinstance(target_resolved, Mapping):
        return _failed_payload()
    entries: list[dict[str, Any]] = []
    for attachment in attachments:
        loaded = await _load_save_attachment(request, uid, attachment)
        if loaded is None:
            entries.append({
                "attachment": attachment, "load_failed": True,
                "name": _attachment_name(getattr(attachment, "name", None)),
            })
            continue
        entries.append({
            "attachment": attachment, "attachment_id": loaded.get("attachment_id"), "sha256": loaded["sha256"],
            "name": _attachment_name(loaded.get("name")),
        })
    paths, unclear = plan_attachment_paths(
        roots, user_text, [entry["name"] for entry in entries],
    )
    if unclear is not None:
        return {"answer": plan_question(unclear, roots), "turn_status": "needs_confirmation"}
    for entry, path in zip(entries, paths, strict=True):
        entry["path"] = path
    if (await write_confirmation_required(request, uid)
            or single_attachment_needs_confirmation(
                roots, user_text, [entry["name"] for entry in entries])):
        from .chat_attachment_pc_confirm import ask_attachment_save

        return await ask_attachment_save(
            request, store, uid=uid, workspace_id=workspace_id, device_id=device_id,
            roots=roots, user_text=user_text, entries=entries, conversation_id=conversation_id,
        )
    if wait_seconds is None:
        wait_seconds = _default_wait_seconds(request)
    return await _execute_entries(
        request, store, uid=uid, workspace_id=workspace_id, session=session,
        device_id=device_id, user_text=user_text, entries=entries,
        conversation_id=conversation_id, wait_seconds=wait_seconds,
    )


async def record_plain_answer(
    store: Any, uid: str, conversation_id: str | None, user_text: str, payload: dict[str, Any],
) -> None:
    """Keep a turn no run holds, so a later "네" sees what was really said last."""
    if payload.pop("recorded", False):
        return
    try:
        payload["conversation_id"] = await store.append_exchange(
            uid, conversation_id, user_text, payload["answer"],
            product_scope=PRODUCT_SCOPE_CHAT,
        )
    except Exception as exc:
        log_swallowed_failure(_LOG, event="chat_attachment_pc_save", stage="exchange", exc=exc)
        if conversation_id is not None:
            payload["conversation_id"] = conversation_id


async def maybe_pc_save_response(
    request: Any, *, store: Any, uid: str, raw: Any, user_text: str,
    attachments: Any, conversation_id: str | None, history_use: Any,
):
    """One-line route hook: answer only when this turn saves an attachment to PC."""
    kind = attachment_save_kind(user_text, raw)
    if not uid or kind is None or kind == "transform":
        return None
    from starlette.responses import JSONResponse

    from .chat_attachment_links import keep_saved_turn
    from .history_reference import with_history_reference_header

    if attachments is not None and not attachments:
        if kind != "original":
            return None
        saved = {"answer": ATTACHMENT_SAVE_ANSWER_NO_FILE, "turn_status": "needs_confirmation"}
        await record_plain_answer(store, uid, conversation_id, user_text, saved)
        return with_history_reference_header(JSONResponse(saved), history_use)
    if not attachments:
        return None
    saved = await run_chat_attachment_pc_save(
        request, store=store, uid=uid, raw=raw, user_text=user_text,
        attachments=attachments, conversation_id=conversation_id,
    ) if kind == "original" else {
        "answer": ATTACHMENT_SAVE_NEED_CLARIFY, "turn_status": "needs_confirmation",
    }
    await record_plain_answer(store, uid, conversation_id, user_text, saved)
    if isinstance(saved.get("conversation_id"), str) and saved["conversation_id"]:
        await keep_saved_turn(saved, store, saved["conversation_id"], attachments)
    return with_history_reference_header(JSONResponse(saved), history_use)


__all__ = [
    "ATTACHMENT_SAVE_ANSWER_FAILED",
    "ATTACHMENT_SAVE_ANSWER_NO_FILE",
    "ATTACHMENT_SAVE_NEED_CLARIFY",
    "attachment_pc_save_request",
    "attachment_save_kind",
    "maybe_pc_save_response",
    "record_plain_answer",
    "run_chat_attachment_pc_save",
]

"""First-party Chat attachment save to the owner's verified PC.

The attachment stays the only source of bytes. The server stages the owner's
run, sends the same verified chunk/commit commands the external tool lane
uses, and answers only with the path and byte size the PC re-read.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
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
from .history_constants import PRODUCT_SCOPE_CHAT
from .history_run_summary import MAX_RUN_RESULT_SUMMARY_CHARS
from .mcp_pc_attachment import (
    load_owner_attachment,
    parse_pc_write_account,
    pick_attachment_root,
    queue_attachment_commands,
    read_pc_dispatch_output,
    resolve_attachment_target,
    write_confirmation_required,
)
from .pc_command_confirmation import is_affirmative_reply
from .pc_dispatch_wait_window import await_pc_dispatch, note_result_still_pending, pc_wait_text
from .pc_file_exchange_routes import RESULT_POLL_SECONDS
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

ATTACHMENT_SAVE_ANSWER_FAILED = "PC에 저장하지 못했어요. 다시 시도해 주세요."
ATTACHMENT_SAVE_ANSWER_NEED_PATH = (
    "PC에 저장하지 못했어요. 등록된 폴더 안의 저장할 경로를 함께 알려 주세요."
)
ATTACHMENT_SAVE_NEED_CLARIFY = (
    "첨부 원본을 그대로 저장할까요, 아니면 내용을 만들어 저장할까요?"
)
PENDING_PREFIX = "attachment-save:"
_PATH_QUOTED = re.compile(r"[\"'“”‘’]([^\"'“”‘’\r\n]{1,240})[\"'“”‘’]")
_PATH_WINDOWS = re.compile(r"([A-Za-z]:[\\/][^\s\"'<>|]{1,240})")
_PATH_EXT = re.compile(
    r"([^\s\"'<>|/\\]{1,120}\.(?:txt|md|csv|json|pdf|docx|pptx|xlsx|hwpx|png|jpg|jpeg|webp))",
    re.IGNORECASE,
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
    except Exception:
        return name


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
        data = text.encode("utf-8")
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
            result = dict(loaded)
            meta = result.get("meta")
            if isinstance(meta, Mapping) and isinstance(meta.get("attachment_id"), str):
                result["attachment_id"] = meta["attachment_id"]
            else:
                result["attachment_id"] = file_id
            return result
        return None
    return _inline_loaded(attachment)


def _path_candidates(user_text: str, default_name: str, roots: Any) -> list[str]:
    candidates: list[str] = []
    for pattern in (_PATH_QUOTED, _PATH_WINDOWS, _PATH_EXT):
        for match in pattern.finditer(user_text):
            value = match.group(1).strip()
            if value and value not in candidates:
                candidates.append(value)
    labels = [
        str(root.get("label")) for root in (roots or ())
        if isinstance(root, Mapping) and isinstance(root.get("label"), str)
        and root.get("label")
    ]
    for label in labels:
        if label in user_text:
            candidate = label + "/" + default_name
            if candidate not in candidates:
                candidates.append(candidate)
    if default_name not in candidates:
        candidates.append(default_name)
    return candidates


def _pick_attachment_path(roots: Any, user_text: str, default_name: str) -> str | None:
    for candidate in _path_candidates(user_text, default_name, roots):
        picked = pick_attachment_root(roots, candidate)
        if picked is None:
            continue
        _root, relative = picked
        if relative and relative not in (".", ""):
            return candidate
    return None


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
    try:
        from .orchestration_routes import DEFAULT_ANSWER_BUDGET_MS, _answer_budget_seconds
        from .orchestration_timing import OrchestrationTiming

        return _answer_budget_seconds(request, OrchestrationTiming())
    except Exception:
        from .orchestration_routes import DEFAULT_ANSWER_BUDGET_MS

        return DEFAULT_ANSWER_BUDGET_MS / 1000.0


async def _stage_run(
    store: Any, *, uid: str, workspace_id: str, conversation_id: str | None,
    user_text: str, first: bool,
) -> tuple[str | None, str | None]:
    run_id = _new_lane_run_id()
    if first and callable(getattr(store, "record_chat_pc_drive_run", None)):
        try:
            staged_id = await store.record_chat_pc_drive_run(
                user_id=uid, run_id=run_id, workspace_id=workspace_id,
                user_text=user_text, conversation_id=conversation_id,
                action="pc_files_query", title_prefix="PC 파일 저장: ",
            )
            return run_id, staged_id
        except Exception as exc:
            log_swallowed_failure(_LOG, event="chat_attachment_pc_save", stage="stage_run", exc=exc)
            return None, None
    if not callable(getattr(store, "record_claw_run", None)):
        return None, None
    try:
        await store.record_claw_run(
            user_id=uid, run_id=run_id, channel="web", action="pc_files_query",
            title=("PC 파일 저장: " + user_text).strip(),
            status="pending", conversation_id=conversation_id,
            workspace_id=workspace_id,
        )
    except Exception as exc:
        log_swallowed_failure(_LOG, event="chat_attachment_pc_save", stage="stage_next_run", exc=exc)
        return None, None
    return run_id, conversation_id


def _pending_summary(entry: Mapping[str, Any]) -> str:
    payload = {"a": entry["attachment_id"], "p": entry.get("path", "")}
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    summary = PENDING_PREFIX + raw
    if len(summary) > MAX_RUN_RESULT_SUMMARY_CHARS:
        summary = PENDING_PREFIX + json.dumps(
            {"a": entry["attachment_id"]}, ensure_ascii=False, separators=(",", ":"),
        )
    return summary


def _parse_pending_summary(summary: Any) -> dict[str, Any] | None:
    if not isinstance(summary, str) or not summary.startswith(PENDING_PREFIX):
        return None
    try:
        value = json.loads(summary[len(PENDING_PREFIX):])
    except ValueError:
        return None
    if not isinstance(value, Mapping):
        return None
    attachment_id = value.get("a")
    if not isinstance(attachment_id, str) or not attachment_id:
        return None
    path = value.get("p")
    return {"attachment_id": attachment_id, "path": path if isinstance(path, str) else ""}


async def _stage_pending_row(
    store: Any, *, uid: str, workspace_id: str, conversation_id: str | None,
    user_text: str, entry: Mapping[str, Any], first: bool,
) -> tuple[str | None, str | None]:
    run_id, cid = await _stage_run(
        store, uid=uid, workspace_id=workspace_id, conversation_id=conversation_id,
        user_text=user_text, first=first,
    )
    if run_id is None or cid is None:
        return None, None
    if not callable(getattr(store, "record_claw_run", None)):
        return None, None
    try:
        await store.record_claw_run(
            user_id=uid, run_id=run_id, channel="web", action="pc_command",
            title=("Chat: " + user_text).strip(),
            status="waiting_approval", result_summary=_pending_summary(entry),
            conversation_id=cid, workspace_id=workspace_id,
        )
    except Exception as exc:
        log_swallowed_failure(_LOG, event="chat_attachment_pc_save", stage="stage_pending", exc=exc)
        return None, None
    return run_id, cid


def _result_answer(target: Mapping[str, Any], size: int) -> str:
    path = target.get("target_path") or target.get("root")
    return f"PC에 저장하고 다시 읽어 확인했어요: {path} ({size}바이트)."


async def _poll_dispatch(
    request: Any, store: Any, *, uid: str, run_id: str, job_id: str,
    loaded: Mapping[str, Any], target: Mapping[str, Any],
):
    reader = getattr(store, "get_pc_output_dispatch_for_owner", None)
    if not callable(reader):
        return "failed", ATTACHMENT_SAVE_ANSWER_FAILED
    while True:
        try:
            row = await reader(user_id=uid, dispatch_id=job_id)
        except Exception as exc:
            log_swallowed_failure(_LOG, event="chat_attachment_pc_save", stage="poll_row", exc=exc)
            return "failed", ATTACHMENT_SAVE_ANSWER_FAILED
        state = row.get("state") if isinstance(row, Mapping) else None
        if state in {"done", "failed"}:
            if state != "done":
                return "failed", ATTACHMENT_SAVE_ANSWER_FAILED
            exit_code = row.get("exit_code") if isinstance(row, Mapping) else None
            if type(exit_code) is int and exit_code != 0:
                return "failed", ATTACHMENT_SAVE_ANSWER_FAILED
            private_row = dict(row)
            private_row.setdefault("run_id", run_id)
            try:
                text, _run_row = await read_pc_dispatch_output(
                    request, uid=uid, private_row=private_row,
                )
            except Exception as exc:
                log_swallowed_failure(_LOG, event="chat_attachment_pc_save", stage="result_read", exc=exc)
                text = None
            account = parse_pc_write_account(text or "")
            if not isinstance(account, Mapping):
                return "failed", ATTACHMENT_SAVE_ANSWER_FAILED
            verification = account.get("verification")
            target_sha = verification.get("target_sha256") if isinstance(verification, Mapping) else None
            target_bytes = verification.get("target_bytes") if isinstance(verification, Mapping) else None
            if (account.get("ok") is not True or account.get("op") != "write"
                    or not isinstance(verification, Mapping)
                    or verification.get("status") != "observed"
                    or not isinstance(target_sha, str)
                    or target_sha.lower() != str(loaded["sha256"]).lower()
                    or type(target_bytes) is not int
                    or target_bytes != int(loaded["size"])):
                return "failed", ATTACHMENT_SAVE_ANSWER_FAILED
            return "completed", _result_answer(target, target_bytes)
        if state not in {"pending", "received", "store_failed"}:
            return "failed", ATTACHMENT_SAVE_ANSWER_FAILED
        await asyncio.sleep(RESULT_POLL_SECONDS)


async def _wait_commit_result(
    request: Any, store: Any, *, uid: str, run_id: str, job_id: str,
    loaded: Mapping[str, Any], target: Mapping[str, Any], wait_seconds: float,
):
    completed, value = await await_pc_dispatch(
        _poll_dispatch(request, store, uid=uid, run_id=run_id, job_id=job_id,
                        loaded=loaded, target=target),
        wait_seconds=wait_seconds,
    )
    if not completed:
        return "in_progress", pc_wait_text("waiting", request)
    return value


async def _set_run_status(store: Any, uid: str, run_id: str, status: str) -> None:
    update = getattr(store, "update_claw_run_status", None)
    if not callable(update):
        return
    try:
        await update(uid, run_id, status)
    except Exception as exc:
        log_swallowed_failure(_LOG, event="chat_attachment_pc_save", stage="update_status", exc=exc)


async def _save_answer_message(
    request: Any, store: Any, *, uid: str, run_id: str, answer: str, status: str,
    message_suffix: str = "answer",
) -> None:
    append_step = getattr(store, "append_step_result_message", None)
    if callable(append_step):
        try:
            await append_step(
                user_id=uid, run_id=run_id, message_id=run_id + "_" + message_suffix,
                content=answer,
            )
            return
        except Exception as exc:
            log_swallowed_failure(_LOG, event="chat_attachment_pc_save", stage="append_step", exc=exc)
    try:
        app = getattr(request, "app", None)
        notice = getattr(getattr(app, "state", None), "history_store", None)
        if notice is not None:
            await notice.append_local_task_result(
                user_id=uid, run_id=run_id, message_id=run_id + "_" + message_suffix,
                summary=status, content=answer, status=status,
            )
    except Exception as exc:
        log_swallowed_failure(_LOG, event="chat_attachment_pc_save", stage="append_answer", exc=exc)


def _combined_payload(request: Any, results: list[dict[str, Any]]) -> tuple[str, str, list[str]]:
    lines: list[str] = []
    failed_names: list[str] = []
    in_progress = False
    for item in results:
        status = item["status"]
        if status == "completed":
            lines.append(item["answer"])
        elif status == "in_progress":
            in_progress = True
        else:
            failed_names.append(item.get("name") or "첨부")
    if failed_names:
        lines.append("저장하지 못한 첨부: " + ", ".join(failed_names))
    if in_progress:
        lines.append(pc_wait_text("waiting", request))
        return "in_progress", "\n".join(lines), failed_names
    if failed_names:
        if not any(item["status"] == "completed" for item in results):
            lines.insert(0, ATTACHMENT_SAVE_ANSWER_FAILED)
        return "failed", "\n".join(lines), failed_names
    return "complete", "\n".join(lines), failed_names


async def _execute_entry(
    request: Any, store: Any, *, uid: str, workspace_id: str, session: Any,
    device_id: str, roots: Any, user_text: str, entry: dict[str, Any],
    run_id: str, wait_seconds: float,
) -> dict[str, Any]:
    if entry.get("load_failed"):
        await _set_run_status(store, uid, run_id, "failed")
        return {"status": "failed", "name": entry.get("name") or "첨부"}
    loaded = await _load_save_attachment(request, uid, entry.get("attachment", entry))
    if loaded is None:
        await _set_run_status(store, uid, run_id, "failed")
        return {"status": "failed", "name": entry.get("name") or "첨부"}
    name = _attachment_name(loaded.get("name"))
    chosen = entry.get("path") or _pick_attachment_path(roots, user_text, name)
    if not chosen:
        await _set_run_status(store, uid, run_id, "failed")
        return {"status": "failed", "name": name}
    target, failure = await resolve_attachment_target(
        request, session=session, uid=uid, device_id=device_id, path=chosen,
    )
    if failure is not None or target is None:
        await _set_run_status(store, uid, run_id, "failed")
        return {"status": "failed", "name": name}
    queued, failure = await queue_attachment_commands(
        request, run_id=run_id, device_id=device_id,
        trusted_owner=(session, uid, workspace_id), loaded=loaded, target=target,
        attachment_id=loaded.get("attachment_id") or entry.get("attachment_id"),
        path=target.get("relative") or chosen,
    )
    if failure is not None or queued is None:
        await _set_run_status(store, uid, run_id, "failed")
        return {"status": "failed", "name": name}
    status, answer = await _wait_commit_result(
        request, store, uid=uid, run_id=run_id, job_id=queued["dispatch_id"],
        loaded=loaded, target=target, wait_seconds=wait_seconds,
    )
    if status == "completed":
        await _set_run_status(store, uid, run_id, "completed")
        return {"status": "completed", "answer": answer, "name": name}
    if status == "in_progress":
        note_result_still_pending(run_id)
        await _set_run_status(store, uid, run_id, "running")
        return {"status": "in_progress", "name": name}
    await _set_run_status(store, uid, run_id, "failed")
    return {"status": "failed", "name": name}


async def _execute_entries(
    request: Any, store: Any, *, uid: str, workspace_id: str, session: Any,
    device_id: str, roots: Any, user_text: str, entries: list[dict[str, Any]],
    conversation_id: str | None, wait_seconds: float, first: bool = True,
) -> dict[str, Any]:
    staged: list[tuple[str, str | None, dict[str, Any]]] = []
    cid = conversation_id
    for index, entry in enumerate(entries):
        run_id, cid = await _stage_run(
            store, uid=uid, workspace_id=workspace_id, conversation_id=cid,
            user_text=user_text, first=first and index == 0,
        )
        if run_id is None or cid is None:
            continue
        staged.append((run_id, cid, entry))
    if not staged:
        return {"answer": ATTACHMENT_SAVE_ANSWER_FAILED, "turn_status": "failed",
                "error_code": PC_WORK_FAILED_CODE}
    results = []
    for run_id, _cid, entry in staged:
        results.append(await _execute_entry(
            request, store, uid=uid, workspace_id=workspace_id, session=session,
            device_id=device_id, roots=roots, user_text=user_text, entry=entry,
            run_id=run_id, wait_seconds=wait_seconds,
        ))
    turn_status, answer, failed_names = _combined_payload(request, results)
    first_run = staged[0][0]
    await _save_answer_message(
        request, store, uid=uid, run_id=first_run, answer=answer,
        status="failed" if turn_status == "failed" else "completed",
    )
    payload: dict[str, Any] = {
        "answer": answer, "turn_status": turn_status,
        "conversation_id": staged[0][1],
    }
    if turn_status == "failed":
        payload["error_code"] = PC_WORK_FAILED_CODE
    if failed_names:
        payload["failed_attachment_names"] = failed_names
    return payload


async def _pending_user_text(store: Any, uid: str, conversation_id: str | None) -> str:
    if not conversation_id or not callable(getattr(store, "get_conversation", None)):
        return "PC에 파일 저장"
    try:
        conversation = await store.get_conversation(
            uid, conversation_id, product_scope=PRODUCT_SCOPE_CHAT,
        )
    except Exception:
        return "PC에 파일 저장"
    messages = conversation.get("messages") if isinstance(conversation, Mapping) else None
    if isinstance(messages, list):
        for message in reversed(messages):
            if (isinstance(message, Mapping) and message.get("role") == "user"
                    and isinstance(message.get("content"), str)
                    and message["content"].strip()
                    and not is_affirmative_reply(message["content"])):
                return message["content"]
    return "PC에 파일 저장"


async def run_chat_attachment_pc_save(
    request: Any, *, store: Any, uid: str, raw: Any, user_text: str,
    attachments: Any, conversation_id: str | None, wait_seconds: float | None = None,
) -> dict[str, Any]:
    """Save all attachments or report the failed ones by name."""
    if not uid or store is None or not attachments:
        return {"answer": ATTACHMENT_SAVE_ANSWER_FAILED, "turn_status": "failed",
                "error_code": PC_WORK_FAILED_CODE}
    kind = attachment_save_kind(user_text, raw)
    if kind == "clarify":
        return {"answer": ATTACHMENT_SAVE_NEED_CLARIFY, "turn_status": "needs_confirmation"}
    if kind == "transform":
        return {"answer": ATTACHMENT_SAVE_ANSWER_FAILED, "turn_status": "failed",
                "error_code": PC_WORK_FAILED_CODE}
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
        return {"answer": ATTACHMENT_SAVE_ANSWER_FAILED, "turn_status": "failed",
                "error_code": PC_WORK_FAILED_CODE}
    tools = context.get("pc_tools")
    device_id = tools.get("device_id") if isinstance(tools, Mapping) else None
    if not isinstance(device_id, str) or not device_id:
        return {"answer": ATTACHMENT_SAVE_ANSWER_FAILED, "turn_status": "failed",
                "error_code": PC_WORK_FAILED_CODE}
    roots, target_resolved = await _resolve_roots(
        request, session=session, uid=uid, device_id=device_id,
    )
    if not roots or not isinstance(target_resolved, Mapping):
        return {"answer": ATTACHMENT_SAVE_ANSWER_FAILED, "turn_status": "failed",
                "error_code": PC_WORK_FAILED_CODE}
    entries: list[dict[str, Any]] = []
    for attachment in attachments:
        fallback_name = _attachment_name(getattr(attachment, "name", None))
        loaded = await _load_save_attachment(request, uid, attachment)
        if loaded is None:
            entries.append({
                "attachment": attachment, "name": fallback_name, "load_failed": True,
            })
            continue
        name = _attachment_name(loaded.get("name"))
        chosen = _pick_attachment_path(roots, user_text, name)
        if not chosen:
            return {"answer": ATTACHMENT_SAVE_ANSWER_NEED_PATH, "turn_status": "needs_confirmation"}
        entries.append({
            "attachment": attachment, "attachment_id": loaded.get("attachment_id"),
            "name": name, "path": chosen,
        })
    if not entries:
        return {"answer": ATTACHMENT_SAVE_ANSWER_FAILED, "turn_status": "failed",
                "error_code": PC_WORK_FAILED_CODE}
    if await write_confirmation_required(request, uid):
        savable = [entry for entry in entries if not entry.get("load_failed")]
        if not savable:
            return {"answer": ATTACHMENT_SAVE_ANSWER_FAILED, "turn_status": "failed",
                    "error_code": PC_WORK_FAILED_CODE}
        staged: list[tuple[str, str]] = []
        cid = conversation_id
        for index, entry in enumerate(savable):
            run_id, cid = await _stage_pending_row(
                store, uid=uid, workspace_id=workspace_id, conversation_id=cid,
                user_text=user_text, entry=entry, first=index == 0,
            )
            if run_id is not None and cid is not None:
                staged.append((run_id, cid))
        if not staged:
            return {"answer": ATTACHMENT_SAVE_ANSWER_FAILED, "turn_status": "failed",
                    "error_code": PC_WORK_FAILED_CODE}
        paths = ", ".join(entry["path"] for entry in savable)
        question = f"`{paths}`에 첨부를 저장할까요? 저장하려면 '네'라고 답해 주세요."
        failed_load = [entry["name"] for entry in entries if entry.get("load_failed")]
        if failed_load:
            question += "\n" + "저장하지 못한 첨부: " + ", ".join(failed_load)
        await _save_answer_message(
            request, store, uid=uid, run_id=staged[0][0], answer=question,
            status="waiting_approval", message_suffix="question",
        )
        return {
            "answer": question, "turn_status": "needs_confirmation",
            "conversation_id": staged[0][1],
        }
    if wait_seconds is None:
        wait_seconds = _default_wait_seconds(request)
    return await _execute_entries(
        request, store, uid=uid, workspace_id=workspace_id, session=session,
        device_id=device_id, roots=roots, user_text=user_text, entries=entries,
        conversation_id=conversation_id, wait_seconds=wait_seconds,
    )


def _row_conversation(row: Mapping[str, Any]) -> str | None:
    session = row.get("session")
    if isinstance(session, Mapping) and isinstance(session.get("conversation_id"), str):
        return session["conversation_id"]
    value = row.get("conversation_id")
    return value if isinstance(value, str) else None


async def resolve_pending_attachment_save(
    request: Any, *, uid: str, user_text: str, conversation_id: str | None,
):
    """Execute server-staged attachment saves after the owner's affirmative reply."""
    if not conversation_id or not is_affirmative_reply(user_text):
        return None
    store = getattr(request.app.state, "history_store", None)
    lister = getattr(store, "list_recent_claw_runs", None)
    consume = getattr(store, "consume_pc_command_confirmation", None)
    if not callable(lister) or not callable(consume):
        return None
    try:
        rows = await lister(uid)
    except Exception as exc:
        log_swallowed_failure(_LOG, event="chat_attachment_pc_save", stage="list_pending", exc=exc)
        return None
    pending = [
        row for row in rows
        if isinstance(row, Mapping) and row.get("action") == "pc_command"
        and row.get("status") == "waiting_approval"
        and _row_conversation(row) == conversation_id
        and _parse_pending_summary(row.get("result_summary")) is not None
    ]
    if not pending:
        return None
    consumed: list[dict[str, Any]] = []
    for row in pending:
        run_id = row.get("run_id")
        if not isinstance(run_id, str):
            continue
        try:
            taken = await consume(uid, run_id, action="pc_command")
        except Exception as exc:
            log_swallowed_failure(_LOG, event="chat_attachment_pc_save", stage="consume", exc=exc)
            taken = False
        if not taken:
            continue
        parsed = _parse_pending_summary(row.get("result_summary"))
        if parsed is not None:
            consumed.append({"run_id": run_id, **parsed})
    if not consumed:
        return None
    original_text = await _pending_user_text(store, uid, conversation_id)
    try:
        session, _subject_id, workspace_id = await _resolve_chat_owner(request, uid)
        context = await resolve_chat_pc_stream_context(
            request, uid=uid, requested_device_id=None, user_text=original_text,
        )
    except Exception as exc:
        log_swallowed_failure(_LOG, event="chat_attachment_pc_save", stage="confirm_context", exc=exc)
        session, workspace_id, context = None, "", None
    if not isinstance(context, Mapping) or session is None:
        return {"answer": ATTACHMENT_SAVE_ANSWER_FAILED, "turn_status": "failed",
                "error_code": PC_WORK_FAILED_CODE, "conversation_id": conversation_id}
    tools = context.get("pc_tools")
    device_id = tools.get("device_id") if isinstance(tools, Mapping) else None
    if not isinstance(device_id, str) or not device_id:
        return {"answer": ATTACHMENT_SAVE_ANSWER_FAILED, "turn_status": "failed",
                "error_code": PC_WORK_FAILED_CODE, "conversation_id": conversation_id}
    roots, target_resolved = await _resolve_roots(
        request, session=session, uid=uid, device_id=device_id,
    )
    if not roots or not isinstance(target_resolved, Mapping):
        return {"answer": ATTACHMENT_SAVE_ANSWER_FAILED, "turn_status": "failed",
                "error_code": PC_WORK_FAILED_CODE, "conversation_id": conversation_id}
    wait_seconds = _default_wait_seconds(request)
    results: list[dict[str, Any]] = []
    for entry in consumed:
        results.append(await _execute_entry(
            request, store, uid=uid, workspace_id=workspace_id, session=session,
            device_id=device_id, roots=roots, user_text=original_text,
            entry={
                "attachment_id": entry["attachment_id"], "path": entry.get("path", ""),
            },
            run_id=entry["run_id"], wait_seconds=wait_seconds,
        ))
    turn_status, answer, failed_names = _combined_payload(request, results)
    await _save_answer_message(
        request, store, uid=uid, run_id=consumed[0]["run_id"], answer=answer,
        status="failed" if turn_status == "failed" else "completed",
    )
    payload: dict[str, Any] = {
        "answer": answer, "turn_status": turn_status,
        "conversation_id": conversation_id,
    }
    if turn_status == "failed":
        payload["error_code"] = PC_WORK_FAILED_CODE
    if failed_names:
        payload["failed_attachment_names"] = failed_names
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


async def maybe_pc_save_response(
    request: Any, *, store: Any, uid: str, raw: Any, user_text: str,
    attachments: Any, conversation_id: str | None, history_use: Any,
):
    """One-line route hook: answer only when this turn saves an attachment to PC."""
    kind = attachment_save_kind(user_text, raw)
    if not attachments or not uid or kind is None or kind == "transform":
        return None
    from starlette.responses import JSONResponse

    from .chat_attachment_links import keep_saved_turn
    from .history_reference import with_history_reference_header

    if kind == "clarify":
        payload = {"answer": ATTACHMENT_SAVE_NEED_CLARIFY, "turn_status": "needs_confirmation"}
        if conversation_id is not None:
            payload["conversation_id"] = conversation_id
        return with_history_reference_header(JSONResponse(payload), history_use)
    saved = await run_chat_attachment_pc_save(
        request, store=store, uid=uid, raw=raw, user_text=user_text,
        attachments=attachments, conversation_id=conversation_id,
    )
    if isinstance(saved.get("conversation_id"), str) and saved["conversation_id"]:
        await keep_saved_turn(saved, store, saved["conversation_id"], attachments)
    return with_history_reference_header(JSONResponse(saved), history_use)


__all__ = [
    "ATTACHMENT_SAVE_ANSWER_FAILED",
    "ATTACHMENT_SAVE_NEED_CLARIFY",
    "attachment_pc_save_request",
    "attachment_save_kind",
    "maybe_pc_save_response",
    "pending_attachment_response",
    "resolve_pending_attachment_save",
    "run_chat_attachment_pc_save",
]

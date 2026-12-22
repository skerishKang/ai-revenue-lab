"""First-party Chat attachment save to the owner's verified PC.

The attachment stays the only source of bytes. The server stages the owner's
run, sends the same verified chunk/commit commands the MCP attachment lane
uses, polls the real dispatch record, and answers only with the path and byte
size the PC re-read. A refused, failed or unconfirmed write answers with a
plain failure sentence and a failed run record; the model never writes that
answer.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import re
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from .chat_pc_drive import (
    PC_WORK_FAILED_CODE,
    _new_lane_run_id,
    _resolve_chat_owner,
    pc_write_intent,
    resolve_chat_pc_stream_context,
)
from .oracle_mesh_pc_attachment import (
    attachment_chunk_command,
    attachment_chunks_at,
    attachment_commit_command,
    chunk_base64,
)
from .oracle_mesh_pc_paths import _pc_files_pick_root
from .oracle_mesh_pc_write import _pc_backup_dir
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

ATTACHMENT_SAVE_ANSWER_FAILED = "PC에 저장하지 못했어요. 다시 시도해 주세요."
ATTACHMENT_SAVE_ANSWER_NEED_PATH = (
    "PC에 저장하지 못했어요. 등록된 폴더 안의 저장할 경로를 함께 알려 주세요."
)
_PATH_QUOTED = re.compile(r"[\"'“”‘’]([^\"'“”‘’\r\n]{1,240})[\"'“”‘’]")
_PATH_WINDOWS = re.compile(r"([A-Za-z]:[\\/][^\s\"'<>|]{1,240})")
_PATH_EXT = re.compile(
    r"([^\s\"'<>|/\\]{1,120}\.(?:txt|md|csv|json|pdf|docx|pptx|xlsx|hwpx|png|jpg|jpeg|webp))",
    re.IGNORECASE,
)


_PC_SAVE_DESTINATION = re.compile(
    r"(PC|pc|컴퓨터|바탕화면|폴더|다운로드|드라이브)", re.IGNORECASE,
)


def attachment_pc_save_request(user_text: Any, raw: Any) -> bool:
    if not isinstance(user_text, str) or not pc_write_intent(user_text):
        return False
    if _PC_SAVE_DESTINATION.search(user_text):
        return True
    return isinstance(raw, Mapping) and raw.get("device_id") is not None


def _attachment_name(value: Any) -> str:
    if not isinstance(value, str):
        return "attachment"
    name = value.replace("\\", "/").rsplit("/", 1)[-1].strip()
    return name[:200] if name else "attachment"


def _inline_loaded(attachment: Any) -> dict[str, Any] | None:
    """Bytes already resident in the validated attachment, if any."""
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
    if isinstance(file_id, str) and file_id:
        from .mcp_pc_attachment import _load_attachment

        loaded, failure = await _load_attachment(request, uid, file_id)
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
        picked = _pc_files_pick_root(roots, candidate)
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


async def _stage_chat_attachment_run(
    store: Any, *, uid: str, workspace_id: str, conversation_id: str | None, user_text: str,
) -> tuple[str | None, str | None]:
    run_id = _new_lane_run_id()
    if not callable(getattr(store, "record_chat_pc_drive_run", None)):
        return None, None
    try:
        staged_id = await store.record_chat_pc_drive_run(
            user_id=uid, run_id=run_id, workspace_id=workspace_id,
            user_text=user_text, conversation_id=conversation_id,
            action="pc_files_query", title_prefix="PC 파일 저장: ",
        )
    except Exception as exc:
        log_swallowed_failure(_LOG, event="chat_attachment_pc_save", stage="stage_run", exc=exc)
        return None, None
    return run_id, staged_id


async def _queue_transfer(
    request: Any, *, session: Any, uid: str, workspace_id: str, device_id: str,
    run_id: str, loaded: Mapping[str, Any], target: Mapping[str, Any],
) -> str | None:
    from .mcp_pc_attachment import _dispatch, new_attachment_transfer_token

    token = new_attachment_transfer_token()
    root = str(target["root"])
    target_path = str(target["target_path"])
    relative = str(target["relative"])
    backup_dir = _pc_backup_dir(root, datetime.now(timezone.utc).strftime("%Y-%m-%d"))
    chunks = attachment_chunks_at(loaded["body"])
    trusted_owner = (session, uid, workspace_id)
    for offset, chunk in chunks:
        command = attachment_chunk_command(
            root=root, target=target_path, backup_dir=backup_dir, token=token,
            offset=offset, chunk_b64=chunk_base64(chunk),
        )
        dispatched, failure = await _dispatch(
            request, command=command, run_id=run_id, device_id=device_id,
            trusted_owner=trusted_owner, target=target["target"],
            call_ref=f"{run_id}:attachment:{token}:{offset}",
        )
        if failure is not None or dispatched is None:
            return None
    commit = attachment_commit_command(
        root=root, target=target_path, backup_dir=backup_dir, relative=relative,
        token=token, expected_bytes=loaded["size"], expected_sha256=loaded["sha256"],
    )
    operation = {
        "op": "write", "mode": "attachment",
        "attachment_id": loaded.get("attachment_id"),
        "expected_bytes": loaded["size"], "expected_sha256": loaded["sha256"],
        "path": relative,
    }
    dispatched, failure = await _dispatch(
        request, command=commit, run_id=run_id, device_id=device_id,
        trusted_owner=trusted_owner, target=target["target"],
        call_ref=f"{run_id}:attachment:{token}:commit",
        job_operation=operation,
    )
    if failure is not None or dispatched is None:
        return None
    return dispatched.get("dispatch_id")


async def _wait_commit_result(
    request: Any, store: Any, *, uid: str, run_id: str, job_id: str,
    loaded: Mapping[str, Any], target: Mapping[str, Any], wait_seconds: float,
) -> str:
    from .mcp_pc_attachment import _account_from_output, _dispatch_output

    deadline = asyncio.get_running_loop().time() + max(0.05, float(wait_seconds))
    row = None
    while True:
        reader = getattr(store, "get_pc_output_dispatch_for_owner", None)
        if not callable(reader):
            return ATTACHMENT_SAVE_ANSWER_FAILED
        try:
            row = await reader(user_id=uid, dispatch_id=job_id)
        except Exception as exc:
            log_swallowed_failure(_LOG, event="chat_attachment_pc_save", stage="poll_row", exc=exc)
            return ATTACHMENT_SAVE_ANSWER_FAILED
        if isinstance(row, Mapping) and row.get("state") in {"done", "failed"}:
            break
        if asyncio.get_running_loop().time() >= deadline:
            return "PC에 저장하는 시간이 길어지고 있어요. 잠시 후 다시 확인해 주세요."
        await asyncio.sleep(0.25)
    if not isinstance(row, Mapping) or row.get("state") != "done":
        return ATTACHMENT_SAVE_ANSWER_FAILED
    private_row = dict(row)
    private_row.setdefault("run_id", run_id)
    try:
        text, _run_row = await _dispatch_output(request, uid=uid, private_row=private_row)
    except Exception as exc:
        log_swallowed_failure(_LOG, event="chat_attachment_pc_save", stage="result_read", exc=exc)
        text = None
    account = _account_from_output(text or "")
    if not isinstance(account, Mapping):
        return ATTACHMENT_SAVE_ANSWER_FAILED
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
        return ATTACHMENT_SAVE_ANSWER_FAILED
    path = target.get("target_path") or account.get("target") or loaded.get("name")
    return f"PC에 저장하고 다시 읽어 확인했어요: {path} ({target_bytes}바이트)."


async def _finish_chat_attachment_run(
    store: Any, *, uid: str, run_id: str, answer: str, completed: bool,
) -> str | None:
    conversation_id = None
    try:
        run_row = await store.get_claw_run(uid, run_id)
        if isinstance(run_row, Mapping):
            conversation_id = run_row.get("conversation_id")
    except Exception:
        run_row = None
    appended = False
    append_step = getattr(store, "append_step_result_message", None)
    if callable(append_step):
        try:
            appended = bool(await append_step(
                user_id=uid, run_id=run_id, message_id=run_id + "_answer",
                content=answer,
            ))
        except Exception as exc:
            log_swallowed_failure(_LOG, event="chat_attachment_pc_save", stage="append_step", exc=exc)
    _ = appended
    update = getattr(store, "update_claw_run_status", None)
    if callable(update):
        try:
            await update(uid, run_id, "completed" if completed else "failed")
        except Exception as exc:
            log_swallowed_failure(_LOG, event="chat_attachment_pc_save", stage="update_status", exc=exc)
    return conversation_id if isinstance(conversation_id, str) and conversation_id else None


async def run_chat_attachment_pc_save(
    request: Any, *, store: Any, uid: str, raw: Any, user_text: str,
    attachments: Any, conversation_id: str | None,
) -> dict[str, Any]:
    """Save one Chat attachment to the verified PC and return the public body."""
    if not uid or store is None or not attachments:
        return {"answer": ATTACHMENT_SAVE_ANSWER_FAILED, "turn_status": "failed",
                "error_code": PC_WORK_FAILED_CODE}
    first = attachments[0]
    loaded = await _load_save_attachment(request, uid, first)
    if loaded is None:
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
        context = None
        session = None
        workspace_id = ""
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
    default_name = _attachment_name(loaded.get("name"))
    chosen = _pick_attachment_path(roots, user_text, default_name)
    if chosen is None:
        return {"answer": ATTACHMENT_SAVE_ANSWER_NEED_PATH, "turn_status": "failed",
                "error_code": PC_WORK_FAILED_CODE}
    from .mcp_pc_attachment import _resolve_target

    target, failure = await _resolve_target(
        request, session=session, uid=uid, device_id=device_id, path=chosen,
    )
    if failure is not None or target is None:
        return {"answer": ATTACHMENT_SAVE_ANSWER_FAILED, "turn_status": "failed",
                "error_code": PC_WORK_FAILED_CODE}
    run_id, staged_id = await _stage_chat_attachment_run(
        store, uid=uid, workspace_id=workspace_id,
        conversation_id=conversation_id, user_text=user_text,
    )
    if run_id is None or staged_id is None:
        return {"answer": ATTACHMENT_SAVE_ANSWER_FAILED, "turn_status": "failed",
                "error_code": PC_WORK_FAILED_CODE}
    job_id = await _queue_transfer(
        request, session=session, uid=uid, workspace_id=workspace_id,
        device_id=device_id, run_id=run_id, loaded=loaded, target=target,
    )
    if job_id is None:
        answer = ATTACHMENT_SAVE_ANSWER_FAILED
        original = await _finish_chat_attachment_run(
            store, uid=uid, run_id=run_id, answer=answer, completed=False,
        )
        return {"answer": answer, "turn_status": "failed",
                "error_code": PC_WORK_FAILED_CODE,
                **({"conversation_id": original or staged_id} if (original or staged_id) else {})}
    wait_seconds = raw.get("result_wait_seconds") if isinstance(raw, Mapping) else None
    try:
        wait_value = float(wait_seconds) if wait_seconds is not None else 30.0
    except (TypeError, ValueError):
        wait_value = 30.0
    answer = await _wait_commit_result(
        request, store, uid=uid, run_id=run_id, job_id=job_id,
        loaded=loaded, target=target, wait_seconds=min(60.0, max(0.05, wait_value)),
    )
    completed = answer.startswith("PC에 저장하고")
    saved_id = await _finish_chat_attachment_run(
        store, uid=uid, run_id=run_id, answer=answer, completed=completed,
    )
    payload: dict[str, Any] = {
        "answer": answer,
        "turn_status": "complete" if completed else "failed",
    }
    if not completed:
        payload["error_code"] = PC_WORK_FAILED_CODE
    if saved_id or staged_id:
        payload["conversation_id"] = saved_id or staged_id
    return payload


async def maybe_pc_save_response(
    request: Any, *, store: Any, uid: str, raw: Any, user_text: str,
    attachments: Any, conversation_id: str | None, history_use: Any,
):
    """One-line route hook: answer only when this turn saves an attachment to PC."""
    if not attachments or not uid or not attachment_pc_save_request(user_text, raw):
        return None
    from starlette.responses import JSONResponse

    from .chat_attachment_links import keep_saved_turn
    from .history_reference import with_history_reference_header

    saved = await run_chat_attachment_pc_save(
        request, store=store, uid=uid, raw=raw, user_text=user_text,
        attachments=attachments, conversation_id=conversation_id,
    )
    if isinstance(saved.get("conversation_id"), str) and saved["conversation_id"]:
        await keep_saved_turn(saved, store, saved["conversation_id"], attachments)
    return with_history_reference_header(JSONResponse(saved), history_use)


__all__ = [
    "attachment_pc_save_request",
    "maybe_pc_save_response",
    "run_chat_attachment_pc_save",
]

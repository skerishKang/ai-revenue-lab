"""MCP tool that saves one owner's chat attachment to their paired PC (#109).

The chat attachment stays the only source of bytes: the caller names the
owner-scoped attachment id and the target path inside an approved folder. The
server never trusts a caller-supplied digest or size. It reads the stored
attachment metadata, chunks the original bytes, queues the chunk commands and
one final commit command on the existing PC command lane, and re-checks the
PC's reported target digest and length against the attachment's metadata.
"""
from __future__ import annotations

import base64
import json
import logging
import re
import secrets
from collections.abc import Mapping
from datetime import datetime, timezone

from .history_constants import CONNECTOR_REQUEST_PREFIX, CONNECTOR_RUN_TITLE_PREFIX
from .mcp_approval_guidance import ATTACHMENT_APPROVAL_ANSWER
from .oracle_mesh_dispatch import dispatch_oracle_mesh_command_intent
from .oracle_mesh_pc_attachment import (
    ATTACHMENT_CHUNK_BYTES,
    attachment_chunks_at,
    chunk_base64,
    new_attachment_transfer_token,
)
from .oracle_mesh_pc_paths import _pc_files_pick_root
from .oracle_mesh_pc_write import PC_WRITE_ACCOUNT_PREFIX, _pc_backup_dir, _pc_write_command
from .pc_file_write_direct import (
    led_attachment_chunk, led_attachment_commit, led_write_command, refused_change_path,
)
from .swallowed_failure_log import log_swallowed_failure
from .tus_chat_attachment import ACCEPTED_MEDIA, ATTACHMENT_ID, chat_attachment_store
from .tus_core import max_upload_bytes

_LOG = logging.getLogger(__name__)
PC_WRITE_ATTACHMENT_TOOL_NAME = "pc_write_attachment"
#: Marks the commands of a save Chat itself started in their call reference.
CHAT_SAVE_REF = "chat-"
_JOB_ID = re.compile(r"dsp_[0-9a-f]{32}\Z")
_IMAGE_MEDIA = frozenset({"image/png", "image/jpeg", "image/webp"})
_ATTACHMENT_MEDIA = frozenset(ACCEPTED_MEDIA) | _IMAGE_MEDIA
_TEXT_MEDIA = frozenset({"text/plain", "text/markdown", "text/csv"})
_OOXML_MEDIA = frozenset({
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/hwp+zip",
})
_ATTACHMENT_MESSAGES = {
    "attachment_not_found": "첨부를 찾을 수 없습니다.",
    "attachment_invalid": "첨부 파일을 저장할 수 없는 형식이거나 손상되었습니다.",
    "attachment_unavailable": "첨부 파일을 현재 읽을 수 없습니다.",
    "attachment_too_large": "첨부 파일이 허용된 업로드 크기를 넘습니다.",
}


def _failure(code: str, message: str) -> dict:
    return {"status": "failed", "code": code, "answer": message}


def _attachment_media_matches(media_type: str, body: bytes) -> bool:
    if not body:
        return False
    if media_type in _TEXT_MEDIA:
        try:
            body.decode("utf-8")
        except UnicodeDecodeError:
            return False
        return True
    if media_type == "application/pdf":
        return body.startswith(b"%PDF-")
    if media_type in _OOXML_MEDIA:
        return body.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"))
    if media_type in _IMAGE_MEDIA:
        from .project_files import image_media_type_matches
        return image_media_type_matches(media_type, body)
    return False


async def _load_attachment(request, uid: str, attachment_id: str):
    """Return ``(loaded, failure)`` for one owner-scoped attachment."""
    if not isinstance(attachment_id, str) or not ATTACHMENT_ID.fullmatch(attachment_id):
        return None, _failure("attachment_not_found", _ATTACHMENT_MESSAGES["attachment_not_found"])
    store = chat_attachment_store(request)
    if store is None:
        return None, _failure("attachment_unavailable", _ATTACHMENT_MESSAGES["attachment_unavailable"])
    try:
        loaded = await store.read_owner_attachment(uid, attachment_id)
    except Exception as exc:
        log_swallowed_failure(_LOG, event="mcp_pc_attachment", stage="read_owner_attachment", exc=exc)
        return None, _failure("attachment_unavailable", _ATTACHMENT_MESSAGES["attachment_unavailable"])
    if loaded is None:
        return None, _failure("attachment_not_found", _ATTACHMENT_MESSAGES["attachment_not_found"])
    meta, body = loaded
    media_type = meta.get("media_type")
    size = meta.get("size_bytes")
    sha256 = meta.get("sha256")
    if (media_type not in _ATTACHMENT_MEDIA
            or type(size) is not int or size <= 0
            or not isinstance(sha256, str)
            or re.fullmatch(r"[0-9a-fA-F]{64}", sha256) is None):
        return None, _failure("attachment_invalid", _ATTACHMENT_MESSAGES["attachment_invalid"])
    if size > max_upload_bytes():
        return None, _failure("attachment_too_large", _ATTACHMENT_MESSAGES["attachment_too_large"])
    if len(body) != size or not _attachment_media_matches(media_type, body):
        return None, _failure("attachment_invalid", _ATTACHMENT_MESSAGES["attachment_invalid"])
    return {
        "meta": meta,
        "body": body,
        "size": size,
        "sha256": sha256.lower(),
        "media_type": media_type,
        "name": str(meta.get("name") or "attachment"),
    }, None


def _response_payload(response) -> dict | None:
    try:
        payload = json.loads(bytes(getattr(response, "body", b"")).decode("utf-8"))
    except (TypeError, ValueError, UnicodeDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _response_error_code(response, payload) -> str | None:
    if isinstance(payload, Mapping):
        error = payload.get("error")
        if isinstance(error, Mapping):
            code = error.get("code")
            if isinstance(code, str) and re.fullmatch(r"[a-z][a-z0-9_]{2,63}", code):
                return code
    status = getattr(response, "status_code", None)
    return "pc_target_unavailable" if status not in (None, 200) else None


async def _resolve_target(request, *, session, uid: str, device_id: str, path):
    from .oracle_mesh_read_return_routes import _engine_pc_files_target

    try:
        resolved, error = await _engine_pc_files_target(
            request, session=session, selected_device_id=device_id, user_id=uid,
        )
    except Exception as exc:
        log_swallowed_failure(_LOG, event="mcp_pc_attachment", stage="resolve_target", exc=exc)
        return None, _failure("pc_target_unavailable", "연결된 PC와 등록 폴더를 확인하지 못했습니다.")
    if error is not None or not isinstance(resolved, Mapping) or resolved.get("authorized") is not True:
        code = _response_error_code(error, _response_payload(error)) or "pc_target_unavailable"
        return None, _failure(code, "연결된 PC와 등록 폴더를 확인하지 못했습니다.")
    roots = resolved.get("roots")
    picked = _pc_files_pick_root(roots, path)
    if picked is None:
        labels = [
            str(root.get("label")) for root in (roots or ())
            if isinstance(root, Mapping) and isinstance(root.get("label"), str) and root.get("label")
        ]
        answer = "등록된 폴더 밖의 경로입니다."
        if labels:
            answer += " 등록된 폴더: " + ", ".join(labels) + "."
        return None, {"status": "failed", "code": "pc_path_outside_registered_roots", "answer": answer}
    root, relative = picked
    if not relative:
        return None, _failure("pc_path_invalid", "저장할 파일 이름이 필요합니다.")
    target = resolved.get("target")
    if not isinstance(target, Mapping) or not target.get("node_ref"):
        return None, _failure("pc_target_unavailable", "연결된 PC와 등록 폴더를 확인하지 못했습니다.")
    return {
        "root": root,
        "relative": relative,
        "target_path": root.rstrip("/\\") + "/" + relative,
        "target": dict(target),
    }, None


def _call_ref(run_id: str, token: str, part: str) -> str:
    return f"{run_id}:attachment:{token}:{part}"


def _connector_scope(*, token_id: str) -> dict:
    return {
        "connector_scope_key": token_id,
        "connector_day": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "connector_title": "외부 AI PC 작업",
    }


async def _stage_run(request, *, uid: str, workspace_id: str, token_id: str, new_run_id):
    store = getattr(getattr(request, "app", None), "state", None)
    store = getattr(store, "history_store", None)
    recorder = getattr(store, "record_chat_pc_drive_run", None)
    if not callable(recorder):
        return None, None, _failure("chat_pc_store_unavailable", "PC 작업 기록을 준비할 수 없습니다.")
    run_id = new_run_id()
    try:
        conversation_id = await recorder(
            user_id=uid, run_id=run_id, workspace_id=workspace_id,
            user_text=CONNECTOR_REQUEST_PREFIX + PC_WRITE_ATTACHMENT_TOOL_NAME,
            conversation_id=None, action="pc_files_query",
            title_prefix=CONNECTOR_RUN_TITLE_PREFIX,
            **_connector_scope(token_id=token_id),
        )
    except Exception as exc:
        log_swallowed_failure(_LOG, event="mcp_pc_attachment", stage="stage_run", exc=exc)
        return None, None, _failure("chat_pc_store_unavailable", "PC 작업 기록을 준비할 수 없습니다.")
    return run_id, conversation_id, None


async def _dispatch(request, *, command, run_id, device_id, trusted_owner, target,
                    call_ref, job_operation=None):
    response = await dispatch_oracle_mesh_command_intent(
        request,
        command=command,
        wire={"run_id": run_id, "device_id": device_id, "confirmed": True},
        trusted_owner=trusted_owner,
        tool_call_ref=call_ref,
        files_target=target,
        background=False,
        job_operation=job_operation,
    )
    payload = _response_payload(response)
    dispatch_row = payload.get("dispatch") if isinstance(payload, Mapping) else None
    dispatch_id = dispatch_row.get("dispatch_id") if isinstance(dispatch_row, Mapping) else None
    if (getattr(response, "status_code", 0) != 200 or not isinstance(dispatch_row, Mapping)
            or not isinstance(dispatch_id, str) or _JOB_ID.fullmatch(dispatch_id) is None):
        code = _response_error_code(response, payload) or "pc_attachment_dispatch_failed"
        return None, _failure(code, "PC로 첨부 전송을 준비하지 못했습니다.")
    return {
        "dispatch_id": dispatch_id,
        "expires_at": dispatch_row.get("expires_at"),
        "device_id": dispatch_row.get("device_id"),
    }, None


async def queue_attachment_commands(
    request, *, run_id, device_id, trusted_owner, loaded, target, attachment_id, path,
    chat_save=None, approved_path=None,
):
    """Queue the shared chunk + commit commands for one attachment transfer.

    ``chat_save`` marks a save Chat itself started: its last command carries what
    the result route needs to end that run when the PC reports after the turn.
    """
    token = new_attachment_transfer_token()
    ref_token = token if chat_save is None else CHAT_SAVE_REF + token
    root = target["root"]
    target_path = target["target_path"]
    relative = target["relative"]
    if refused_change_path(relative):
        return None, _failure("pc_path_invalid", "저장할 파일 이름이 올바르지 않습니다.")
    backup_dir = _pc_backup_dir(root, datetime.now(timezone.utc).strftime("%Y-%m-%d"))
    chunks = attachment_chunks_at(loaded["body"])
    folder = relative.rpartition("/")[0]
    if chat_save is not None and folder:
        # A piece is refused when its folder is not there. Chat makes the folder the owner named
        # first; on one that already exists this step changes nothing.
        command = led_write_command(
            _pc_write_command, op="mkdir", root=root, target=target_path.rpartition("/")[0],
            backup_dir=backup_dir, relative=folder,
        )
        try:
            dispatched, failure = await _dispatch(
                request, command=command, run_id=run_id, device_id=device_id,
                trusted_owner=trusted_owner, target=target["target"],
                call_ref=_call_ref(run_id, ref_token, "folder"),
            )
        except OSError as exc:
            log_swallowed_failure(_LOG, event="mcp_pc_attachment", stage="folder_ack", exc=exc)
            dispatched, failure = None, None
        if failure is not None or dispatched is None:
            return None, _failure("pc_attachment_chunk_failed", "PC로 첨부 조각을 보내지 못했습니다.")
    for offset, chunk in chunks:
        command = led_attachment_chunk(
            root=root,
            target=target_path,
            backup_dir=backup_dir,
            token=token,
            offset=offset,
            chunk_b64=chunk_base64(chunk),
        )
        try:
            dispatched, failure = await _dispatch(
                request, command=command, run_id=run_id, device_id=device_id,
                trusted_owner=trusted_owner, target=target["target"],
                call_ref=_call_ref(run_id, ref_token, str(offset)),
            )
        except OSError as exc:
            if chat_save is None:
                raise
            log_swallowed_failure(_LOG, event="mcp_pc_attachment", stage="chunk_ack", exc=exc)
            dispatched, failure = None, None
        if failure is not None or dispatched is None:
            # Even if this chunk landed, no commit was sent to report a result.
            if chat_save is not None:
                return None, _failure("pc_attachment_chunk_failed", "PC로 첨부 조각을 보내지 못했습니다.")
            return None, failure or _failure("pc_attachment_dispatch_failed", "PC로 첨부 전송을 준비하지 못했습니다.")
    commit = led_attachment_commit(
        root=root,
        target=target_path,
        backup_dir=backup_dir,
        relative=relative,
        token=token,
        expected_bytes=loaded["size"],
        expected_sha256=loaded["sha256"],
        # A Chat attachment save never replaces a file already at the name.
        no_overwrite=chat_save is not None,
    )
    operation = {
        "op": "write",
        "mode": "attachment",
        "attachment_id": attachment_id,
        "expected_bytes": loaded["size"],
        "expected_sha256": loaded["sha256"],
        "path": path,
        **({"chat_save": chat_save} if chat_save is not None else {}),
    }
    if approved_path is not None:
        # Resolve the original input (including its folder label), not the
        # relative path in the wire operation. No commit has been sent yet.
        session, uid, _workspace = trusted_owner
        try:
            current, error = await resolve_attachment_target(
                request, session=session, uid=uid, device_id=device_id, path=approved_path,
            )
        except OSError as exc:
            log_swallowed_failure(_LOG, event="mcp_pc_attachment", stage="commit_target", exc=exc)
            current, error = None, None
        if (error is not None or current is None
                or (current["root"], current["relative"], current["target_path"]) != (root, relative, target_path)
                or current["target"].get("device_id") != device_id
                or current["target"].get("node_ref") != target["target"].get("node_ref")):
            return None, _failure("pc_target_unavailable", "승인한 PC와 저장 경로를 다시 확인하지 못했습니다.")
        target = current
    dispatched, failure = await _dispatch(
        request, command=commit, run_id=run_id, device_id=device_id,
        trusted_owner=trusted_owner, target=target["target"],
        call_ref=_call_ref(run_id, ref_token, "commit"),
        job_operation=operation,
    )
    if failure is not None or dispatched is None:
        return None, failure or _failure("pc_attachment_dispatch_failed", "PC로 첨부 전송을 준비하지 못했습니다.")
    return {"dispatch_id": dispatched["dispatch_id"], "chunks": len(chunks)}, None


async def _queue_attachment_transfer(
    request, *, uid, device_id, token_id, session, workspace_id, arguments,
    loaded, target, new_run_id,
):
    run_id, _conversation_id, failure = await _stage_run(
        request, uid=uid, workspace_id=workspace_id, token_id=token_id,
        new_run_id=new_run_id,
    )
    if failure is not None:
        return failure
    queued, failure = await queue_attachment_commands(
        request, run_id=run_id, device_id=device_id,
        trusted_owner=(session, uid, workspace_id), loaded=loaded, target=target,
        attachment_id=arguments["chat_attachment_id"], path=arguments["path"],
    )
    if failure is not None:
        return {**failure, "run_id": run_id}
    job_id = queued["dispatch_id"]
    chunks = queued["chunks"]
    return {
        "status": "queued",
        "job_id": job_id,
        "_job_receipt": job_id,
        "run_id": run_id,
        "answer": (
            f"대화 첨부를 PC로 보내기 시작했습니다({chunks}조각, {loaded['size']}바이트). "
            "같은 도구에 job_id를 넣어 결과를 확인하세요."
        ),
    }


def _account_from_output(text: str) -> dict | None:
    if not isinstance(text, str):
        return None
    for line in reversed(text.splitlines()):
        if not line.startswith(PC_WRITE_ACCOUNT_PREFIX):
            continue
        try:
            raw = base64.b64decode(line[len(PC_WRITE_ACCOUNT_PREFIX):], validate=True)
            account = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None
        return account if isinstance(account, dict) else None
    return None


async def _dispatch_output(request, *, uid: str, private_row: dict):
    store = getattr(getattr(request, "app", None), "state", None)
    store = getattr(store, "history_store", None)
    public_reader = getattr(store, "get_oracle_mesh_dispatch_for_owner", None)
    run_reader = getattr(store, "get_claw_run", None)
    if not callable(public_reader) or not callable(run_reader):
        return None, None
    run_row = None
    try:
        public_row = await public_reader(user_id=uid, dispatch_id=private_row["dispatch_id"])
        run_row = await run_reader(uid, private_row.get("run_id"))
    except Exception as exc:
        log_swallowed_failure(_LOG, event="mcp_pc_attachment", stage="read_dispatch", exc=exc)
        return None, run_row if isinstance(run_row, dict) else None
    if not isinstance(public_row, dict) or not isinstance(run_row, dict):
        return None, run_row if isinstance(run_row, dict) else None
    from .mcp_gateway_shell import _read_original
    text = await _read_original(request, uid=uid, dispatch=public_row, run_row=run_row)
    return text, run_row


async def _settle_attachment_run(request, *, uid: str, run_id, result, append_notice):
    if not isinstance(run_id, str) or not run_id or append_notice is None:
        return
    try:
        await append_notice(
            request, getattr(request.app.state, "history_store", None), uid=uid,
            run_id=run_id, content=str(result.get("answer", "")),
            status="completed" if result.get("status") == "completed" else "failed",
        )
    except Exception as exc:
        log_swallowed_failure(_LOG, event="mcp_pc_attachment", stage="settle_run", exc=exc)


async def _resume_attachment_job(request, *, uid: str, device_id: str, token_id: str,
                                 job_id: str, append_notice):
    if not isinstance(job_id, str) or _JOB_ID.fullmatch(job_id) is None:
        return _failure("pc_job_not_found", "이 작업을 확인할 수 없습니다.")
    state = getattr(getattr(request, "app", None), "state", None)
    store = getattr(state, "history_store", None)
    private_reader = getattr(store, "get_pc_output_dispatch_for_owner", None)
    if not callable(private_reader):
        return _failure("pc_job_status_unavailable", "PC 작업 상태를 확인하지 못했습니다.")
    try:
        row = await private_reader(user_id=uid, dispatch_id=job_id)
    except Exception as exc:
        log_swallowed_failure(_LOG, event="mcp_pc_attachment", stage="job_row", exc=exc)
        return _failure("pc_job_status_unavailable", "PC 작업 상태를 확인하지 못했습니다.")
    if (not isinstance(row, Mapping) or row.get("dispatch_id") != job_id
            or row.get("user_id") != uid or row.get("device_id") != device_id
            or row.get("kind") != "command"):
        return {"status": "denied", "code": "pc_job_not_found", "answer": "이 작업을 확인할 수 없습니다."}
    operation = row.get("job_operation")
    if (not isinstance(operation, Mapping) or operation.get("op") != "write"
            or operation.get("mode") != "attachment"):
        return {"status": "denied", "code": "pc_job_not_found", "answer": "이 작업을 확인할 수 없습니다."}
    mcp_store = getattr(state, "mcp_gateway_store", None)
    receipt_reader = getattr(mcp_store, "job_receipt_tool", None)
    if callable(receipt_reader):
        try:
            source_tool = await receipt_reader(
                identity={"user_id": uid, "device_id": device_id, "token_id": token_id},
                job_id=job_id,
            )
        except Exception as exc:
            log_swallowed_failure(_LOG, event="mcp_pc_attachment", stage="job_receipt", exc=exc)
            source_tool = None
        if source_tool != PC_WRITE_ATTACHMENT_TOOL_NAME:
            return {"status": "denied", "code": "pc_job_not_found", "answer": "이 작업을 확인할 수 없습니다."}
    dispatch_state = row.get("state")
    if dispatch_state in {"pending", "received", "store_failed"}:
        return {
            "status": "running" if row.get("nonce_sha256") else "queued",
            "job_id": job_id, "run_id": row.get("run_id"),
            "answer": "PC에 첨부를 저장하는 중입니다. 같은 도구에 job_id를 넣어 다시 확인하세요.",
        }
    if dispatch_state == "failed":
        result = {
            "status": "failed", "job_id": job_id, "run_id": row.get("run_id"),
            "code": "attachment_save_failed", "answer": "PC에 첨부를 저장하지 못했습니다.",
        }
        await _settle_attachment_run(request, uid=uid, run_id=row.get("run_id"),
                                     result=result, append_notice=append_notice)
        return result
    if dispatch_state != "done":
        return _failure("pc_job_status_unavailable", "PC 작업 상태를 확인하지 못했습니다.")
    text, run_row = await _dispatch_output(request, uid=uid, private_row=dict(row))
    account = _account_from_output(text or "")
    if account is None:
        result = {
            "status": "failed", "job_id": job_id, "run_id": row.get("run_id"),
            "code": "attachment_account_unavailable",
            "answer": "PC의 저장 확인 결과를 읽지 못했습니다.",
        }
    else:
        verification = account.get("verification")
        target_sha = verification.get("target_sha256") if isinstance(verification, Mapping) else None
        target_bytes = verification.get("target_bytes") if isinstance(verification, Mapping) else None
        expected_sha = operation.get("expected_sha256")
        expected_bytes = operation.get("expected_bytes")
        if (account.get("ok") is not True
                or account.get("op") != "write"
                or not isinstance(verification, Mapping)
                or verification.get("status") != "observed"):
            reason = account.get("reason")
            safe_reason = reason if isinstance(reason, str) and re.fullmatch(r"[a-z_]{1,64}", reason) else "failed"
            result = {
                "status": "failed", "job_id": job_id, "run_id": row.get("run_id"),
                "code": "attachment_save_failed", "reason": safe_reason,
                "answer": "PC에 첨부를 저장하지 못했습니다." if safe_reason != "attachment_verify_failed"
                else "PC에서 받은 파일의 해시나 길이가 원본과 달라 대상을 바꾸지 않았습니다.",
            }
        elif (not isinstance(target_sha, str)
              or target_sha.lower() != str(expected_sha).lower()
              or type(target_bytes) is not int or target_bytes != expected_bytes):
            result = {
                "status": "failed", "job_id": job_id, "run_id": row.get("run_id"),
                "code": "attachment_verification_failed",
                "answer": "PC에 저장된 파일의 해시나 길이가 원본과 다릅니다.",
            }
        else:
            result = {
                "status": "completed", "job_id": job_id, "run_id": row.get("run_id"),
                "answer": f"대화 첨부를 PC에 저장했습니다({target_bytes}바이트).",
                "output": {
                    "ok": True, "bytes": target_bytes, "sha256": target_sha.lower(),
                    "verified": True, "backup": account.get("backup"),
                },
            }
    await _settle_attachment_run(request, uid=uid, run_id=row.get("run_id"),
                                 result=result, append_notice=append_notice)
    return result


async def _write_confirmation_required(request, uid: str) -> bool:
    from .member_grade_access import verified_pc_tool_limits
    limits = await verified_pc_tool_limits(request, uid)
    return bool(limits.confirm_writes)


async def write_confirmation_required(request, uid: str) -> bool:
    """The shared member/admin write-confirmation rule."""
    return await _write_confirmation_required(request, uid)


async def load_owner_attachment(request, uid: str, attachment_id: str):
    return await _load_attachment(request, uid, attachment_id)


def pick_attachment_root(roots, path):
    return _pc_files_pick_root(roots, path)


async def resolve_attachment_target(request, *, session, uid: str, device_id: str, path):
    return await _resolve_target(request, session=session, uid=uid, device_id=device_id, path=path)


async def read_pc_dispatch_output(request, *, uid: str, private_row: dict):
    return await _dispatch_output(request, uid=uid, private_row=private_row)


def parse_pc_write_account(text: str):
    return _account_from_output(text)


async def execute_pc_write_attachment(
    request, *, uid: str, device_id: str, token_id: str, session, subject_id: str,
    workspace_id: str, arguments: Mapping, approval_id: str | None,
    new_run_id, append_notice,
) -> dict:
    """Execute or continue one ``pc_write_attachment`` MCP tool call."""
    _ = subject_id
    if "job_id" in arguments:
        return await _resume_attachment_job(
            request, uid=uid, device_id=device_id, token_id=token_id,
            job_id=arguments.get("job_id"), append_notice=append_notice,
        )
    if approval_id is None and await write_confirmation_required(request, uid):
        return {
            "status": "confirmation_required",
            "answer": ATTACHMENT_APPROVAL_ANSWER,
        }
    loaded, failure = await _load_attachment(request, uid, arguments.get("chat_attachment_id"))
    if failure is not None:
        return failure
    target, failure = await _resolve_target(
        request, session=session, uid=uid, device_id=device_id, path=arguments.get("path"),
    )
    if failure is not None:
        return failure
    return await _queue_attachment_transfer(
        request, uid=uid, device_id=device_id, token_id=token_id, session=session,
        workspace_id=workspace_id, arguments=dict(arguments), loaded=loaded,
        target=target, new_run_id=new_run_id,
    )


__all__ = [
    "ATTACHMENT_CHUNK_BYTES",
    "PC_WRITE_ATTACHMENT_TOOL_NAME",
    "execute_pc_write_attachment",
    "load_owner_attachment",
    "parse_pc_write_account",
    "pick_attachment_root",
    "queue_attachment_commands",
    "read_pc_dispatch_output",
    "resolve_attachment_target",
    "write_confirmation_required",
]

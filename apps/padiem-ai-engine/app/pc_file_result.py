"""PC list, path and read/write result normalization."""
from __future__ import annotations

import base64
import hashlib
import json
import re
from typing import Any, Mapping

from padiem_ai_core.pc_command_ending import WITH_OUTPUT, brought_output, ended_unseen
from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS, MEMBER_LIMITS
from padiem_ai_core.pc_walk_arguments import WALK_CURSOR
from padiem_ai_core.tool_runtime import ToolHandlerError
from kagent.pc_query_adapter import PC_QUERY_RUN_SCOPE

from .pc_output_pages import pc_output_pages, read_pc_json
from .pc_skipped_folders_note import SKIPPED_FOLDERS_KEY, skipped_folders_note
from .pc_file_common import (
    PC_FILE_ERROR_PREFIX,
    PC_FILES_READ_MAX_BYTES,
    PC_IMAGE_ENVELOPE_PREFIX,
    PC_WRITE_ACCOUNT_PREFIX,
    PC_WRITE_REASONS,
    _pc_image_projection,
)
from .pc_file_refusal import _pc_path_against_verified_roots
from .pc_file_transport import _DRIVE_ROOT_SHAPE, _signed_files_call

def _pc_write_result(output: str) -> dict | None:
    """Parse the one account line the write lane prints, or ``None``.

    The PC base64-encodes its account so that no console code page, quoting rule
    or character the customer named can change what was reported. A line that is
    not valid Base64, not UTF-8, or not one JSON object is no account at all.
    """
    marker = None
    for line in str(output or "").splitlines():
        stripped = line.strip()
        if stripped.startswith(PC_WRITE_ACCOUNT_PREFIX):
            marker = stripped[len(PC_WRITE_ACCOUNT_PREFIX):]
    if marker is None:
        return None
    try:
        decoded = base64.b64decode(marker.encode("ascii"), validate=True).decode("utf-8")
        parsed = json.loads(decoded)
    except Exception:
        return None
    return parsed if isinstance(parsed, dict) else None


#: A listing or a search page is read from the stored original, not from a
#: head/tail preview: a preview that cut the middle of the JSON dropped rows from
#: a page the caller was told had 50 of them.
_PC_JSON_DATE = re.compile(r"/Date\((-?\d+)(?:[+-]\d{4})?\)/\Z")
_PC_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}T[\d:.]+(?:Z|[+-]\d{2}:\d{2})\Z")


def _pc_modified_iso(value) -> str | None:
    """One modification time as an explicit ISO-8601 instant, or ``None``.

    PowerShell's ConvertTo-Json writes a DateTime as ``/Date(1793821590883)/``.
    That is a serialization detail of the wire, not something a caller can read,
    so it becomes ``...Z`` here; an already-ISO value is kept as it arrived.
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > 64:
        return None
    date = _PC_JSON_DATE.fullmatch(text)
    if date is not None:
        from datetime import datetime, timezone
        moment = datetime.fromtimestamp(int(date.group(1)) / 1000, tz=timezone.utc)
        return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return text if _PC_ISO_DATE.fullmatch(text) else None


def _pc_list_item(row) -> dict | None:
    """One listing row as the four fields a caller reads, plus its own path."""
    if not isinstance(row, Mapping):
        return None
    name = row.get("Name")
    if not isinstance(name, str):
        name = row.get("name")
    if not isinstance(name, str) or not name:
        return None
    directory = row.get("PSIsContainer")
    if not isinstance(directory, bool):
        directory = row.get("is_dir") if isinstance(row.get("is_dir"), bool) else False
    size = row.get("Length")
    if type(size) is not int:
        size = row.get("size")
    if type(size) is not int or size < 0:
        size = None
    item = {
        "name": name,
        "type": "dir" if directory else "file",
        "size": size,
        "modified": _pc_modified_iso(
            row.get("Modified") or row.get("modified") or row.get("LastWriteTimeUtc")
        ),
    }
    relative = row.get("relative_path")
    if isinstance(relative, str) and relative:
        item["path"] = relative
    depth = row.get("depth")
    if type(depth) is int and not isinstance(depth, bool):
        item["depth"] = depth
    return item


async def _pc_structured_output(*, final, service, request_factory, secret, owner, code):
    async def fetch(payload):
        return await _signed_files_call(
            service=service, request_factory=request_factory, secret=secret,
            owner=owner, mode="read_output", payload=payload,
        )

    try:
        parsed = await read_pc_json(pc_output_pages(final, fetch=fetch, code=code))
    except (TypeError, ValueError) as exc:
        label = "PC folder listing" if code == "pc_list" else "PC search result"
        raise ToolHandlerError(code + "_output_invalid", label + " is not valid JSON") from exc
    _check_pc_share_unavailable(parsed)
    return parsed


def _check_pc_share_unavailable(parsed):
    if (isinstance(parsed, dict) and parsed.get("ok") is False
            and parsed.get("error") == "pc_share_unavailable"):
        raise ToolHandlerError("pc_share_unavailable", "The network share could not be reached")


def _pc_list_folder_prefix(
    list_path: str, granted_drives: tuple[str, ...] = (),
) -> str | None:
    """Normalize the listed folder the way the Chat PC-files endpoint does.

    The projection below may only hand the next step a path the endpoint will
    accept, so the segment rules here mirror ``_pc_files_relative_path`` in
    ``oracle_mesh_read_return_routes.py`` exactly. ``None`` means this folder
    shape is refused there, so no row may be given an invented path.

    A whole drive became a granted root in #5573, so ``C:``, ``C:\\`` and
    ``C:\\Users`` are one accepted shape — but only for a drive in
    ``granted_drives``. Without that qualifier this layer would be accepting any
    volume the model named, and the refusal the endpoint still owes them would
    arrive too late to be trusted. Rows listed from a drive are bound to
    ``C:/Name`` so a follow-up read names the same volume rather than guessing
    which of the account's drives was meant.
    """
    text = str(list_path or "").strip().replace("\\", "/")
    if text in ("", "."):
        return ""
    drive = _DRIVE_ROOT_SHAPE.fullmatch(text.rstrip("/"))
    if drive is not None and drive.group(1).upper() in granted_drives:
        rest = drive.group("rest") or ""
        parts = [part for part in rest.split("/") if part and part != "."]
        if any(part == ".." or ":" in part for part in parts):
            return None
        return drive.group(1).upper() + ("/" + "/".join(parts) + "/" if parts else "/")
    if text.startswith("/") or (len(text) >= 2 and text[1] == ":"):
        return None
    parts = text.split("/")
    if any(part in ("", ".", "..") or ":" in part for part in parts):
        return None
    return "/".join(parts) + "/"


def _pc_granted_drives(context: Any) -> tuple[str, ...]:
    """The whole-drive roots this account holds, as ``C:`` labels."""
    roots = context.get("roots") if isinstance(context, Mapping) else None
    drives: list[str] = []
    if isinstance(roots, list):
        for row in roots:
            label = row.get("label") if isinstance(row, Mapping) else row
            match = _DRIVE_ROOT_SHAPE.fullmatch(str(label or "").strip().rstrip("/"))
            if match is not None and not (match.group("rest") or ""):
                # Only a bare drive is a whole-drive grant. `C:/app/data` names a
                # folder on a drive, and treating it as the drive would widen the
                # operator's grant to the volume.
                drive = match.group(1).upper()
                if drive not in drives:
                    drives.append(drive)
    return tuple(drives)


def _pc_path_against_granted_drive(path: str, context: Any) -> str | None:
    """Canonicalise a path that names a granted drive, or ``None``.

    Only the drive-root spelling is rewritten here. Folder labels are left for the
    endpoint to resolve, because an account with two approved folders must still
    say which one it means.
    """
    match = _DRIVE_ROOT_SHAPE.fullmatch(
        str(path or "").strip().replace("\\", "/").rstrip("/"))
    if match is None:
        return None
    drive = match.group(1).upper()
    if drive not in _pc_granted_drives(context):
        return None
    # `D:/.` and `D:/./CGI` are the drive root and a path below it. Drop the
    # harmless dot segments; leave `..` in place so the projection below still
    # refuses an attempt to walk above the grant.
    parts = [part for part in (match.group("rest") or "").split("/")
             if part and part != "."]
    return drive + ("/" + "/".join(parts) if parts else "")


async def _pc_normalize_path(
    value: str, *, owner, service, request_factory, secret, context_box, granted,
):
    """Fold a signed absolute folder path to the registered-relative spelling.

    Shared by the list and search handlers so both accept the same external
    connector paths. A relative path is unchanged; an absolute one is folded
    against the owner's granted drives/roots from one signed context read. A
    path outside those roots is returned unchanged and the caller's folder
    prefix check refuses it — no OS guessing, no widening.
    """
    text = value.strip().replace("\\", "/")
    if not (text.startswith("/") or (len(text) >= 2 and text[1] == ":")):
        return value, granted
    if "context" not in context_box:
        context_box["context"] = await _signed_files_call(
            service=service, request_factory=request_factory, secret=secret,
            owner=owner, mode="context", payload={},
        )
    ctx = context_box["context"]
    current = _pc_granted_drives(ctx)
    drive = _pc_path_against_granted_drive(value, ctx)
    return (drive if drive is not None else
            _pc_path_against_verified_roots(value, ctx)), current


def _pc_list_entries_with_paths(
    list_path: str, entries, granted_drives: tuple[str, ...] = (), *, target_is_file: bool = False,
):
    """Bind every listed row to the exact path string read_file accepts.

    The PC listing command returns Select-Object rows that carry only ``Name``,
    so passing them through leaves the next step with no ``relative_path`` to
    submit even though the tool contract and the server-verified folder context
    both name that field. The read step then re-sent the folder root, which the
    Chat endpoint refuses, and no read dispatch was ever created.
    """
    # The signed status leg rechecked this exact drive folder against today's
    # registered roots. It may bind the returned names only to that folder.
    state = PC_QUERY_RUN_SCOPE.get()
    if (not granted_drives and isinstance(state, dict)
            and state.get("mcp_verified_list_path") == list_path and list_path):
        granted_drives = (list_path[:2].upper(),)
    prefix = _pc_list_folder_prefix(list_path, granted_drives)
    # pc_file_info lists one path, which may itself be a file. The PC then
    # returns that file as the single row, so the row's own path is the listed
    # path — appending the row name would name a file inside a file.
    file_path = prefix.rstrip("/") if target_is_file and prefix is not None else None
    rows = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            rows.append(entry)
            continue
        row = dict(entry)
        existing = row.get("relative_path")
        name = row.get("Name")
        if (
            not (isinstance(existing, str) and existing)
            and isinstance(name, str)
            and name not in ("", ".", "..")
            and "/" not in name
            and "\\" not in name
            and ":" not in name
            and not any(ord(ch) < 32 for ch in name)
        ):
            if file_path is not None:
                row["relative_path"] = file_path
            elif prefix is not None:
                row["relative_path"] = prefix + name
        rows.append(row)
    return rows


def _pc_write_account(output: str) -> dict:
    """The write lane's one account line, or a bounded refusal.

    A change that printed no account is not a completed change: nobody may be
    told a file was written when nothing says where the original went.
    """
    account = _pc_write_result(output)
    if account is None or account.get("ok") is not True:
        reason = account.get("reason") if isinstance(account, dict) else None
        code = "pc_write_" + (
            reason if isinstance(reason, str) and reason in PC_WRITE_REASONS else "failed"
        )
        raise ToolHandlerError(code, "PC file change did not complete")
    return account


def _pc_file_call_ref(run_id: str, tool_id: str, path: str) -> str:
    """Stable per-call correlation: same run+tool+path is the same call."""
    digest = hashlib.sha256(
        (tool_id + "\n" + path).encode("utf-8"),
    ).hexdigest()[:24]
    return (run_id + ":" + tool_id.rsplit(".", 1)[-1] + ":" + digest)[:128]


def _raise_pc_read_failure(output: str, path: str | None = None):
    """Surface the existing marker, or the generic bounded failure."""
    code = _pc_read_marker(output)
    if code is not None:
        # A plain .xlsx read (no sheet or range) is refused by the PC as binary.
        # The stage names the selectors instead of calling the file binary.
        if (code == "binary_not_supported" and isinstance(path, str)
                and path.lower().endswith(".xlsx")):
            code = "binary_xlsx_sheet_range"
        raise ToolHandlerError(
            "pc_file_" + code,
            "PC file read failed",
        )
    raise ToolHandlerError(
        "pc_files_execution_failed",
        "PC executor reported failure",
    )


_PC_WALK_ERRORS = {
    "walk_cursor_unknown": "The PC could not find this page cursor",
    "walk_cursor_invalid": "The cursor does not match the approved PC operation",
    "walk_page_busy": "This page is still running; retry with the same cursor",
    "walk_directory_changed": "The directory changed during the walk; start a new walk",
    "walk_read_failed": "The PC could not read this page; the cursor has not advanced",
    "walk_state_unavailable": "The PC could not open its page checkpoint store",
    "search_cursor_unknown": "The PC could not find this search cursor",
    "search_cursor_invalid": "The PC could not read this search cursor",
    "search_cursor_owner_mismatch": "The cursor does not match the approved PC search",
    "search_cursor_expired": "The search cursor has expired",
    "search_already_finished": "The search has already finished",
    "search_directory_changed": "The directory changed during the search",
}


def _check_pc_walk_error(parsed) -> None:
    code = parsed.get("error") if isinstance(parsed, dict) else None
    if isinstance(code, str) and code in _PC_WALK_ERRORS:
        raise ToolHandlerError("pc_" + code, _PC_WALK_ERRORS[code])


async def _project_pc_file_result(
    *, op, path, final, dispatch_id, granted, service, request_factory, secret, owner,
    emit_progress, first_chunk, first_chunk_fallback,
):
    admin_read = final.get("read_unbounded") is True
    termination = final.get("termination")
    exit_code = final.get("exit_code")
    output = final["output"]
    output_ref = _stored_pc_projection(final)
    if op == "read" and final.get("content_is_image") is True:
        if termination != "exited" or type(exit_code) is not int or exit_code != 0:
            _raise_pc_read_failure(output, path)
        content_bytes = final.get("content_bytes")
        if (type(content_bytes) is not int or content_bytes < 0
                or (output_ref is None and content_bytes != len(output.encode("utf-8")))):
            raise ToolHandlerError("pc_files_output_missing", "Verified PC outcome is incomplete")
        if output_ref is None and not admin_read and content_bytes > PC_FILES_READ_MAX_BYTES:
            # Do not feed a typed image to the text chunk reader even when a
            # caller supplied a misleading, non-image file suffix.
            raise ToolHandlerError("pc_files_output_too_large", "PC image read exceeds the single-read limit")

        # Engine checks the block's wire shape only. Chat owns decoding,
        # MIME/format interpretation, and image delivery limits.
        image = final.get("_pc_image")
        if (not isinstance(image, dict) or image.get("type") != "image"
                or not isinstance(image.get("mimeType"), str)
                or not isinstance(image.get("data"), str)):
            raise ToolHandlerError("pc_image_typed_result_failed", "Image could not be delivered")
        # Keep only the known scalar metadata contract, never arbitrary text.
        safe_image = {key: image[key] for key in ("type", "mimeType", "data")}
        for key in ("resized", "original_size", "result_size", "original_bytes", "result_bytes"):
            value = image.get(key)
            if ((key == "resized" and type(value) is bool)
                    or (key in {"original_bytes", "result_bytes"} and type(value) is int and value >= 0)
                    or (key in {"original_size", "result_size"} and isinstance(value, (list, tuple))
                        and len(value) == 2 and all(type(part) is int and part > 0 for part in value))):
                safe_image[key] = value
        image = safe_image
        result_sha256 = final.get("result_sha256")
        if result_sha256 is not None and (
                not isinstance(result_sha256, str) or re.fullmatch(r"[0-9a-f]{64}", result_sha256) is None):
            raise ToolHandlerError("pc_files_output_missing", "Verified PC outcome is incomplete")
        emit_progress("result")
        note = "이미지 파일을 읽었습니다."
        encoded = note.encode("utf-8")
        return {"dispatch_id": dispatch_id, "output": note, "content": note,
                "content_bytes": len(encoded), "content_sha256": hashlib.sha256(encoded).hexdigest(),
                "result_sha256": result_sha256, "execution_confirmed": True,
                "termination": termination, "exit_code": exit_code,
                "content_is_image": True, "_pc_image": image}
    # A listing is projected into fields below; only the
    # text tools keep the stored-output reference.
    if output_ref is not None and op != "list":
        if op == "read" and (termination != "exited" or exit_code != 0):
            _raise_pc_read_failure(output, path)
        if op != "read" and not brought_output(termination, exit_code):
            raise ToolHandlerError("pc_files_output_missing", "Verified PC outcome is incomplete")
        # #7447: a stored-output read takes this return, so the
        # image envelope is projected here too — the model lane
        # reads the note, the MCP layer pops one image block.
        image_block = None
        if op == "read" and final.get("content_is_image") is not False and output.startswith(PC_IMAGE_ENVELOPE_PREFIX):
            output, image_block = _pc_image_projection(
                output,
                limits=(ADMIN_LIMITS if final.get("read_unbounded") is True
                        else MEMBER_LIMITS))
        if image_block is None and final.get("content_is_image") is not False:
            # The Chat result leg projects the stored envelope
            # before this read, so its image block rides on
            # `final`; this re-wrap must not drop it (#7447).
            candidate = final.get("_pc_image")
            if (isinstance(candidate, dict)
                    and (candidate.get("type") == "error"
                         or (candidate.get("type") == "image"
                             and isinstance(candidate.get("mimeType"), str)
                             and isinstance(candidate.get("data"), str)))):
                image_block = candidate
        if isinstance(image_block, dict) and image_block.get("type") == "error":
            if final.get("content_is_image") is True:
                raise ToolHandlerError("pc_image_typed_result_failed", "Image could not be delivered")
            raise ToolHandlerError("pc_image_size_limit_exceeded",
                                   "Image could not fit the 300 KB delivery limit")
        emit_progress("result")
        projected = {"dispatch_id": dispatch_id, "output_ref": output_ref,
            "output": output, "content_bytes": output_ref["size"],
            "result_sha256": final.get("result_sha256"),
            "content_sha256": final.get("content_sha256"),
            "execution_confirmed": True, "termination": termination, "exit_code": exit_code}
        if image_block is not None:
            projected["_pc_image"] = image_block
        if isinstance(final.get("content_is_image"), bool):
            projected["content_is_image"] = final["content_is_image"]
        return projected
    if op == "read":
        if _pc_read_marker(output) == "too_large" and first_chunk is not None:
            emit_progress("result")
            return await first_chunk_fallback(admin_read)
        # A read success is exactly a clean exited/0 result. Every
        # other terminal state keeps its marker or fails bounded.
        if termination != "exited" or exit_code != 0:
            _raise_pc_read_failure(output, path)
        encoded = output.encode("utf-8")
        content_bytes = final.get("content_bytes")
        if (
            isinstance(content_bytes, bool)
            or not isinstance(content_bytes, int)
            or content_bytes < 0
            or content_bytes != len(encoded)
        ):
            raise ToolHandlerError(
                "pc_files_output_missing",
                "Verified PC outcome is incomplete",
            )
        if final.get("read_unbounded") is not True and (
            content_bytes > PC_FILES_READ_MAX_BYTES
            or len(encoded) > PC_FILES_READ_MAX_BYTES
        ):
            # #5882 A: 20MB는 한 번에 보내는 양의 상한이고 파일 전체
            # 크기 제한이 아니다. 넘는 본문을 거절하지 않고 #6541의
            # 구간 읽기로 넘긴다 — 모델은 첫 구간 + 전체 크기 +
            # next_offset을 받고 read_file_chunk로 이어 읽는다.
            # 구간 읽기 통로가 없는 호출만 기존 경계 오류로 남는다.
            if first_chunk is not None:
                emit_progress("result")
                return await first_chunk_fallback(admin_read)
            raise ToolHandlerError(
                "pc_files_output_too_large",
                "파일이 커서 한 번에 읽지 못했습니다 — 구간 읽기로 이어서 읽으세요",
            )
    else:
        if termination not in WITH_OUTPUT:
            raise ToolHandlerError(
                "pc_files_execution_failed",
                "PC executor reported failure",
            )
        if not brought_output(termination, exit_code):
            raise ToolHandlerError(
                "pc_files_output_missing",
                "Verified PC outcome is incomplete",
            )
    image_block = None
    if op == "read" and final.get("content_is_image") is not False and output.startswith(PC_IMAGE_ENVELOPE_PREFIX):
        output, image_block = _pc_image_projection(
            output,
            limits=(ADMIN_LIMITS if final.get("read_unbounded") is True
                    else MEMBER_LIMITS))
    if image_block is None and final.get("content_is_image") is not False:
        # The Chat result leg projects the stored envelope before
        # this read; its image block rides on `final` and must not
        # be dropped by this re-wrap (#7447).
        candidate = final.get("_pc_image")
        if (isinstance(candidate, dict)
                and (candidate.get("type") == "error"
                     or (candidate.get("type") == "image"
                         and isinstance(candidate.get("mimeType"), str)
                         and isinstance(candidate.get("data"), str)))):
            image_block = candidate
    if isinstance(image_block, dict) and image_block.get("type") == "error":
        if final.get("content_is_image") is True:
            raise ToolHandlerError("pc_image_typed_result_failed", "Image could not be delivered")
        raise ToolHandlerError("pc_image_size_limit_exceeded",
                               "Image could not fit the 300 KB delivery limit")
    common = {
        "dispatch_id": dispatch_id,
        "output": output,
        "result_sha256": final.get("result_sha256"),
        "content_sha256": final.get("content_sha256"),
        "execution_confirmed": True,
        "termination": termination,
        "exit_code": exit_code,
    }
    if op == "list":
        parsed = await _pc_structured_output(
            final=final, service=service, request_factory=request_factory,
            secret=secret, owner=owner, code="pc_list",
        )
        _check_pc_walk_error(parsed)
        # A missing folder is reported by the PC as a closed verdict,
        # not as a broken JSON page: keep "없음" distinct from an
        # output the engine could not parse at all.
        if isinstance(parsed, dict) and parsed.get("error") == "path_not_found":
            raise ToolHandlerError(
                "pc_path_not_found", "The PC folder does not exist",
            )
        # The wire command answers one page: {offset, total,
        # has_more, items}. An array, a bare row, null and the older
        # wrapped {ok,entries} shape are still accepted so an older
        # PC keeps answering while it updates.
        offset, total, has_more, truncated = 0, None, None, False
        cursor_page = isinstance(parsed, dict) and "next_cursor" in parsed
        next_cursor = parsed["next_cursor"] if cursor_page else None
        if cursor_page and (
            not isinstance(parsed.get("has_more"), bool)
            or parsed["has_more"] != (next_cursor is not None)
            or (next_cursor is not None and (
                not isinstance(next_cursor, str) or not WALK_CURSOR.fullmatch(next_cursor)))
            or type(parsed.get("offset")) is not int or parsed["offset"] < 0
            or not isinstance(parsed.get("items"), list)
        ):
            raise ToolHandlerError("pc_list_output_invalid", "PC listing cursor is invalid")
        if isinstance(parsed, list):
            entries = parsed
        elif isinstance(parsed, dict) and isinstance(parsed.get("items"), list):
            entries = parsed["items"]
            if type(parsed.get("offset")) is int:
                offset = parsed["offset"]
            if type(parsed.get("total")) is int:
                total = parsed["total"]
            if isinstance(parsed.get("has_more"), bool):
                has_more = parsed["has_more"]
            if isinstance(parsed.get("truncated"), bool):
                truncated = parsed["truncated"]
        elif isinstance(parsed, dict) and parsed.get("ok") is True:
            entries = parsed.get("entries") or []
            if isinstance(parsed.get("truncated"), bool):
                has_more = parsed["truncated"]
                truncated = parsed["truncated"]
        elif isinstance(parsed, dict) and ("Name" in parsed or "name" in parsed):
            entries = [parsed]
        elif parsed is None:
            entries = []
        else:
            code = parsed.get("error") if isinstance(parsed, dict) else None
            raise ToolHandlerError(
                "pc_list_failed",
                "PC folder listing failed: " + str(code or "unknown"),
            )
        target_is_file = isinstance(parsed, dict) and parsed.get("target_is_file") is True
        rows = _pc_list_entries_with_paths(
            path, entries, granted, target_is_file=target_is_file,
        )
        items = [item for item in (_pc_list_item(row) for row in rows) if item]
        if cursor_page and len(items) != len(entries):
            raise ToolHandlerError("pc_list_output_invalid", "PC listing contains an invalid item")
        counted = (len(items) == len(entries) and isinstance(parsed, dict) and type(parsed.get("offset")) is int
                   and type(parsed.get("has_more")) is bool
                   and (type(parsed.get("total")) is int or next_cursor is not None))
        if ended_unseen(termination, exit_code) and not counted:
            # The numbers below are then ours, not the PC's: they prove nothing about the page.
            common["page_unproven"] = True
        if total is None:
            total = offset + len(items)
        if has_more is None:
            has_more = bool(total > offset + len(items))
        # One structured answer, in one place: the caller reads the
        # fields at the top level, never a PowerShell transcript and
        # never the same rows twice. ``truncated`` only claims a cut
        # the PC actually made; more pages is ``has_more``.
        common.pop("output", None)
        common["ok"] = True
        common["path"] = path
        common["offset"] = offset
        if not cursor_page or next_cursor is None:
            common["total"] = total
        if next_cursor is not None:
            common["next_cursor"] = next_cursor
        common["has_more"] = has_more
        common["truncated"] = truncated
        common["entry_count"] = len(items)
        common["items"] = items
        # #10273: a helper's page says how many folders below the start it may not open and left
        # out. The command's page never carries the field, so only the helper's answer gains it.
        skipped = _pc_skipped_folders(parsed)
        if skipped is not None:
            common[SKIPPED_FOLDERS_KEY] = skipped
            note = skipped_folders_note(skipped)
            if note:
                common["skipped_note"] = note
        emit_progress("result")
        return common
    common["content"] = output
    common["content_bytes"] = len(output.encode("utf-8"))
    if isinstance(final.get("content_is_image"), bool):
        common["content_is_image"] = final["content_is_image"]
    if image_block is not None:
        # #7447: the MCP layer pops this into one image block; the
        # model lane reads the note above, never the base64.
        common["_pc_image"] = image_block
    emit_progress("result")
    return common



def _pc_read_marker(output: str) -> str | None:
    """The bounded read marker code, or ``None`` for ordinary output."""
    stripped = output.strip()
    if stripped.startswith(PC_FILE_ERROR_PREFIX) and len(stripped) <= 64:
        return stripped[len(PC_FILE_ERROR_PREFIX):].strip() or "failed"
    return None

def _pc_skipped_folders(parsed) -> int | None:
    """How many folders the helper left out because it may not open them, or None when absent.

    Only a helper that reads the request itself reports the count; the PowerShell command's
    answers have no such field. An answer that carries the field in any other shape is refused.
    """
    if not isinstance(parsed, Mapping) or SKIPPED_FOLDERS_KEY not in parsed:
        return None
    skipped = parsed[SKIPPED_FOLDERS_KEY]
    if type(skipped) is not int or skipped < 0:
        raise ToolHandlerError(
            "pc_search_output_invalid", "PC search paging shape is invalid",
        )
    return skipped

def _stored_pc_projection(final):
    """Keep the queue's complete durable output behind its verified owner handle."""
    import re
    ref = final.get("output_ref")
    if ref is None:
        return None
    if (not isinstance(ref, dict) or set(ref) != {"handle", "size", "head", "tail", "truncated"}
            or not isinstance(ref.get("handle"), str) or re.fullmatch(r"[0-9a-f]{64}", ref["handle"]) is None
            or type(ref.get("size")) is not int or ref["size"] < 0
            or not isinstance(ref.get("head"), str) or not isinstance(ref.get("tail"), str)
            or type(ref.get("truncated")) is not bool
            or final.get("content_bytes") != ref["size"]):
        raise ToolHandlerError("pc_files_output_missing", "Stored PC output reference is invalid")
    from app.pc_work_metrics import current_pc_work_metrics
    metrics = current_pc_work_metrics()
    if metrics is not None:
        metrics.mark_stored_output(ref["handle"])
    return dict(ref)

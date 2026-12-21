"""#4647 meeting record API — the sidebar page and Claw dialogue share one ledger.

Authority is the existing signed-in B62 session plus the server-resolved workspace;
the browser never sends an owner id, workspace, Drive account or approval. Deleting a
record moves it to the 30-day trash; permanent deletion removes PADIEM ledger rows only
and says so: a Google Drive file is a separate boundary that this route neither sees
nor claims to have deleted.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from .auth_routes import auth_ready, current_user_id
from .bounded_request_body import RequestBodyTooLarge, read_bounded_request_body
from .claw_meeting_store import (
    D1ClawMeetingStore, MeetingRecordError,
)
from .claw_memory_routes import _resolve_memory_workspace
from .purge_marker import release_stale_marker, unmark_after_failure
from .member_grade_access import verified_pc_tool_limits
from .same_origin_guard import expected_browser_origin
from .swallowed_failure_log import log_swallowed_failure
from .trash_cursor import TrashCursorError
from padiem_ai_core.tier_limits import for_pc_limits

_LOG = logging.getLogger(__name__)

MEETINGS_PATH = "/api/claw/meetings"
MEETING_PATH = "/api/claw/meetings/{meeting_ref}"
MEETING_RESTORE_PATH = "/api/claw/meetings/{meeting_ref}/restore"
MEETING_PERMANENT_PATH = "/api/claw/meetings/{meeting_ref}/permanent"
MEETING_END_PATH = "/api/claw/meetings/{meeting_ref}/end"
MEETING_ARTIFACT_PATH = "/api/claw/meetings/{meeting_ref}/artifacts"
MEETING_ACTIONS_PATH = "/api/claw/meetings/{meeting_ref}/actions"
MEETING_ACTION_PATH = "/api/claw/meeting-actions/{action_ref}"
MEETING_ACTION_RESTORE_PATH = "/api/claw/meeting-actions/{action_ref}/restore"

_CONTRACT = "claw-meeting-records.v1"
_MEETING_REF = re.compile(r"^mtg_[0-9a-f]{32}$")
_ACTION_REF = re.compile(r"^mct_[0-9a-f]{32}$")
_DRIVE_FILE_ID = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
_MODES = ("record", "transcribe", "both")
_ARTIFACT_KINDS = ("audio", "transcript", "minutes")
_ARTIFACT_STATES = ("local_only", "drive_saved", "drive_failed")
_ACTION_KINDS = ("decision", "followup")
_ACTION_STATUS = ("candidate", "confirmed", "dismissed")
_MAX_JSON_BYTES = 4096
_NO_STORE = {"Cache-Control": "no-store, max-age=0", "Pragma": "no-cache",
             "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff"}


def _error(status: int, code: str) -> JSONResponse:
    return JSONResponse({"ok": False, "error": {"code": code}},
                        status_code=status, headers=_NO_STORE)


def _trash_unavailable() -> JSONResponse:
    return _error(503, "meeting_trash_unavailable")


def _method(store: Any, name: str):
    method = getattr(store, name, None)
    return method if callable(method) else None


def _safe_filename(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    name = value.strip()
    if not 1 <= len(name) <= 200 or "/" in name or "\\" in name:
        return None
    if any(ord(char) < 0x20 or ord(char) == 0x7f for char in name):
        return None
    return name


async def _authority(request: Request):
    """Existing session + server-owned workspace + configured ledger, or a bounded verdict."""
    if not auth_ready(request):
        return _error(401, "authentication_required")
    owner = current_user_id(request)
    if not isinstance(owner, str) or not owner:
        return _error(401, "authentication_required")
    if request.headers.get("origin") != expected_browser_origin(request.app.state.settings):
        return _error(403, "meeting_origin_rejected")
    store = getattr(request.app.state, "claw_meeting_store", None)
    if not isinstance(store, D1ClawMeetingStore):
        return _error(503, "meeting_records_unavailable")
    workspace = await _resolve_memory_workspace(request, owner)
    if not workspace:
        return _error(503, "workspace_authority_unavailable")
    return store, owner, workspace


async def _body(request: Request, fields: set[str], *,
                allow_empty: bool = False) -> dict[str, Any] | JSONResponse:
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        return _error(415, "meeting_json_required")
    try:
        raw = await read_bounded_request_body(request, max_bytes=_MAX_JSON_BYTES)
        data = json.loads(raw.decode("utf-8"))
    except (RequestBodyTooLarge, UnicodeError, ValueError):
        return _error(400, "meeting_request_invalid")
    if not isinstance(data, dict) or not set(data) <= fields:
        return _error(400, "meeting_request_invalid")
    if not data and not allow_empty:
        return _error(400, "meeting_request_invalid")
    return data


async def claw_meetings(request: Request) -> Response:
    authority = await _authority(request)
    if isinstance(authority, Response):
        return authority
    store, owner, workspace = authority
    if request.method == "GET":
        trashed = request.query_params.get("trashed") == "1"
        try:
            if trashed:
                # #9911: one trash page on the shared (deleted_at, ref) trash cursor.
                list_trashed = _method(store, "list_trashed_page")
                if list_trashed is None:
                    return _trash_unavailable()
                rows, next_cursor = await list_trashed(
                    owner_id=owner, workspace_id=workspace,
                    cursor=(request.query_params.get("cursor") or "").strip() or None)
                return JSONResponse({"ok": True, "contract_version": _CONTRACT, "meetings": rows,
                                     "next_cursor": next_cursor}, headers=_NO_STORE)
            rows = await store.list_owner(owner_id=owner, workspace_id=workspace)
        except TrashCursorError:
            return _error(400, "invalid_cursor")
        except MeetingRecordError:
            return _error(503, "meeting_records_unavailable")
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="claw_meeting_routes", stage="meetings_list", exc=exc)
            return _error(503, "meeting_records_unavailable")
        return JSONResponse({"ok": True, "contract_version": _CONTRACT,
                             "meetings": rows}, headers=_NO_STORE)
    data = await _body(request, {"title", "mode"})
    if isinstance(data, Response):
        return data
    if set(data) != {"title", "mode"} or data.get("mode") not in _MODES:
        return _error(400, "meeting_request_invalid")
    try:
        created = await store.create(owner_id=owner, workspace_id=workspace,
                                     title=data.get("title"), mode=data["mode"])
    except MeetingRecordError:
        return _error(400, "meeting_title_invalid")
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="claw_meeting_routes", stage="meeting_create", exc=exc)
        return _error(503, "meeting_records_unavailable")
    return JSONResponse({"ok": True, "contract_version": _CONTRACT, "meeting": created},
                        status_code=201, headers=_NO_STORE)


async def claw_meeting_detail(request: Request) -> Response:
    authority = await _authority(request)
    if isinstance(authority, Response):
        return authority
    store, owner, workspace = authority
    meeting_ref = request.path_params.get("meeting_ref")
    if not isinstance(meeting_ref, str) or not _MEETING_REF.fullmatch(meeting_ref):
        return _error(404, "meeting_not_found")
    if request.method == "GET":
        try:
            meeting = await store.load(owner_id=owner, workspace_id=workspace,
                                       meeting_ref=meeting_ref)
            if meeting is None:
                return _error(404, "meeting_not_found")
            artifacts = await store.list_artifacts(owner_id=owner, workspace_id=workspace,
                                                   meeting_ref=meeting_ref)
            actions = await store.list_actions(owner_id=owner, workspace_id=workspace,
                                               meeting_ref=meeting_ref)
        except MeetingRecordError:
            return _error(503, "meeting_records_unavailable")
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="claw_meeting_routes", stage="meeting_detail", exc=exc)
            return _error(503, "meeting_records_unavailable")
        return JSONResponse({"ok": True, "contract_version": _CONTRACT, "meeting": meeting,
                             "artifacts": artifacts, "actions": actions}, headers=_NO_STORE)
    if request.method == "DELETE":
        trash = _method(store, "trash")
        if trash is None:
            return _trash_unavailable()
        try:
            trashed = await trash(owner_id=owner, workspace_id=workspace,
                                   meeting_ref=meeting_ref)
        except MeetingRecordError:
            return _error(503, "meeting_records_unavailable")
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="claw_meeting_routes", stage="meeting_detail_get_trashed", exc=exc)
            return _error(503, "meeting_records_unavailable")
        if not trashed:
            return _error(404, "meeting_not_found")
        return JSONResponse({
            "ok": True, "contract_version": _CONTRACT, "meeting_ref": meeting_ref,
            "record_trashed": True,
            # A Drive object is the customer's file in the customer's own Drive.
            # This route never touched it, so it must not be reported as deleted.
            "drive_files_deleted": False,
            "drive_note": "PADIEM 회의 기록을 휴지통으로 옮겼습니다. Google Drive 파일은 사용자 Drive에 남아 있습니다.",
        }, headers=_NO_STORE)
    data = await _body(request, {"title"})
    if isinstance(data, Response):
        return data
    if set(data) != {"title"}:
        return _error(400, "meeting_request_invalid")
    try:
        renamed = await store.rename(owner_id=owner, workspace_id=workspace,
                                     meeting_ref=meeting_ref, title=data.get("title"))
        projection = (await store.load(owner_id=owner, workspace_id=workspace,
                                       meeting_ref=meeting_ref)) if renamed else None
    except MeetingRecordError:
        return _error(400, "meeting_title_invalid")
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="claw_meeting_routes", stage="meeting_detail_rename", exc=exc)
        return _error(503, "meeting_records_unavailable")
    if projection is None:
        return _error(404, "meeting_not_found")
    return JSONResponse({"ok": True, "contract_version": _CONTRACT, "meeting": projection},
                        headers=_NO_STORE)


async def claw_meeting_end(request: Request) -> Response:
    authority = await _authority(request)
    if isinstance(authority, Response):
        return authority
    store, owner, workspace = authority
    meeting_ref = request.path_params.get("meeting_ref")
    if not isinstance(meeting_ref, str) or not _MEETING_REF.fullmatch(meeting_ref):
        return _error(404, "meeting_not_found")
    data = await _body(request, {"discard"}, allow_empty=True)
    if isinstance(data, Response):
        return data
    discard = data.get("discard", False)
    if type(discard) is not bool:
        return _error(400, "meeting_request_invalid")
    try:
        ended = await store.finish(owner_id=owner, workspace_id=workspace,
                                   meeting_ref=meeting_ref, discard=discard)
        projection = (await store.load(owner_id=owner, workspace_id=workspace,
                                       meeting_ref=meeting_ref)) if ended else None
        if not ended:
            projection = await store.load(owner_id=owner, workspace_id=workspace,
                                          meeting_ref=meeting_ref)
    except MeetingRecordError:
        return _error(503, "meeting_records_unavailable")
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="claw_meeting_routes", stage="meeting_end", exc=exc)
        return _error(503, "meeting_records_unavailable")
    if projection is None:
        return _error(409 if ended else 404, "meeting_not_found" if not ended else "meeting_not_active")
    if not ended:
        return _error(409, "meeting_not_active")
    return JSONResponse({"ok": True, "contract_version": _CONTRACT, "meeting": projection},
                        headers=_NO_STORE)


async def claw_meeting_artifact(request: Request) -> Response:
    """Record where a meeting output is kept after the browser's own Drive upload."""
    authority = await _authority(request)
    if isinstance(authority, Response):
        return authority
    store, owner, workspace = authority
    meeting_ref = request.path_params.get("meeting_ref")
    if not isinstance(meeting_ref, str) or not _MEETING_REF.fullmatch(meeting_ref):
        return _error(404, "meeting_not_found")
    data = await _body(request, {"kind", "state", "drive_file_id", "filename",
                                 "mime_type", "byte_size"})
    if isinstance(data, Response):
        return data
    kind, state = data.get("kind"), data.get("state")
    if kind not in _ARTIFACT_KINDS or state not in _ARTIFACT_STATES:
        return _error(400, "meeting_artifact_invalid")
    filename = _safe_filename(data.get("filename"))
    if filename is None:
        return _error(400, "meeting_artifact_invalid")
    drive_file_id = data.get("drive_file_id")
    if state == "drive_saved":
        if not isinstance(drive_file_id, str) or not _DRIVE_FILE_ID.fullmatch(drive_file_id):
            return _error(400, "meeting_artifact_invalid")
    elif "drive_file_id" in data and drive_file_id is not None:
        return _error(400, "meeting_artifact_invalid")
    mime_type = data.get("mime_type")
    if mime_type is not None and (not isinstance(mime_type, str)
                                  or not 1 <= len(mime_type) <= 80
                                  or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.+-]*/"
                                                      r"[a-zA-Z0-9][a-zA-Z0-9.+-]*", mime_type)):
        return _error(400, "meeting_artifact_invalid")
    byte_size = data.get("byte_size")
    # #9098: the recording receipt's ceiling is the caller grade's row. A
    # verified administrator row holds none of ours, so the receipt of whatever
    # that owner's Drive accepted is kept; an unknown grade is the member row.
    limits = for_pc_limits(await verified_pc_tool_limits(request, owner))
    max_bytes = limits.meeting_drive_audio_bytes
    if byte_size is not None and (type(byte_size) is not int or byte_size < 1
                                   or (max_bytes is not None and byte_size > max_bytes)):
        return _error(400, "meeting_artifact_invalid")
    try:
        row = await store.put_artifact(owner_id=owner, workspace_id=workspace,
                                       meeting_ref=meeting_ref, kind=kind, state=state,
                                       drive_file_id=drive_file_id if state == "drive_saved" else None,
                                       filename=filename, mime_type=mime_type,
                                       byte_size=byte_size, max_bytes=max_bytes)
    except MeetingRecordError as exc:
        code = str(exc)
        return _error(404 if code == "meeting not found" else 400, "meeting_artifact_invalid")
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="claw_meeting_routes", stage="meeting_artifact", exc=exc)
        return _error(503, "meeting_records_unavailable")
    return JSONResponse({"ok": True, "contract_version": _CONTRACT,
                         "meeting_ref": meeting_ref, "artifact": row},
                        status_code=201, headers=_NO_STORE)


async def claw_meeting_action_create(request: Request) -> Response:
    authority = await _authority(request)
    if isinstance(authority, Response):
        return authority
    store, owner, workspace = authority
    meeting_ref = request.path_params.get("meeting_ref")
    if not isinstance(meeting_ref, str) or not _MEETING_REF.fullmatch(meeting_ref):
        return _error(404, "meeting_not_found")
    data = await _body(request, {"kind", "summary", "owner_label", "due_date",
                                 "evidence_offset_start", "evidence_offset_end"})
    if isinstance(data, Response):
        return data
    if data.get("kind") not in _ACTION_KINDS:
        return _error(400, "meeting_action_invalid")
    try:
        row = await store.add_action(
            owner_id=owner, workspace_id=workspace, meeting_ref=meeting_ref,
            kind=data["kind"], summary=data.get("summary"),
            owner_label=data.get("owner_label"), due_date=data.get("due_date"),
            evidence_start=data.get("evidence_offset_start"),
            evidence_end=data.get("evidence_offset_end"))
    except MeetingRecordError as exc:
        if str(exc) == "meeting not found":
            return _error(404, "meeting_not_found")
        return _error(400, "meeting_action_invalid")
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="claw_meeting_routes", stage="meeting_action_create", exc=exc)
        return _error(503, "meeting_records_unavailable")
    return JSONResponse({"ok": True, "contract_version": _CONTRACT,
                         "meeting_ref": meeting_ref, "action": row},
                        status_code=201, headers=_NO_STORE)


async def claw_meeting_action(request: Request) -> Response:
    authority = await _authority(request)
    if isinstance(authority, Response):
        return authority
    store, owner, workspace = authority
    action_ref = request.path_params.get("action_ref")
    if not isinstance(action_ref, str) or not _ACTION_REF.fullmatch(action_ref):
        return _error(404, "meeting_action_not_found")
    if request.method == "DELETE":
        trash_action = _method(store, "trash_action")
        if trash_action is None:
            return _trash_unavailable()
        try:
            trashed = await trash_action(owner_id=owner, workspace_id=workspace,
                                         action_ref=action_ref)
        except MeetingRecordError:
            return _error(503, "meeting_records_unavailable")
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="claw_meeting_routes", stage="meeting_action_trash", exc=exc)
            return _error(503, "meeting_records_unavailable")
        return (JSONResponse({"ok": True, "contract_version": _CONTRACT,
                              "action_ref": action_ref, "action_trashed": True},
                             headers=_NO_STORE)
                if trashed else _error(404, "meeting_action_not_found"))
    get_live_action = _method(store, "get_live_action")
    if get_live_action is not None:
        try:
            current = await get_live_action(owner_id=owner, workspace_id=workspace,
                                            action_ref=action_ref)
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="claw_meeting_routes", stage="meeting_action_get_live", exc=exc)
            return _error(503, "meeting_records_unavailable")
        if current is None:
            return _error(404, "meeting_action_not_found")
    data = await _body(request, {"status"})
    if isinstance(data, Response):
        return data
    status = data.get("status")
    if status not in _ACTION_STATUS:
        # `registered` is only ever written by the verified Padiem Calendar path.
        return _error(400, "meeting_action_status_not_settable")
    try:
        decided = await store.decide_action(owner_id=owner, workspace_id=workspace,
                                            action_ref=action_ref, status=status)
    except MeetingRecordError:
        return _error(400, "meeting_action_status_not_settable")
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="claw_meeting_routes", stage="meeting_action_status", exc=exc)
        return _error(503, "meeting_records_unavailable")
    if not decided:
        return _error(409, "meeting_action_not_candidate")
    return JSONResponse({"ok": True, "contract_version": _CONTRACT,
                         "action_ref": action_ref, "status": status}, headers=_NO_STORE)


async def claw_meeting_restore(request: Request) -> Response:
    authority = await _authority(request)
    if isinstance(authority, Response):
        return authority
    store, owner, workspace = authority
    meeting_ref = request.path_params.get("meeting_ref")
    if not isinstance(meeting_ref, str) or not _MEETING_REF.fullmatch(meeting_ref):
        return _error(404, "meeting_not_found")
    restore = _method(store, "restore")
    if restore is None:
        return _trash_unavailable()
    get_trashed = _method(store, "get_trashed")
    unmark = _method(store, "unmark_meeting_purging")
    try:
        trashed = (await get_trashed(owner_id=owner, workspace_id=workspace,
                                     meeting_ref=meeting_ref)) if get_trashed else None
        if trashed and trashed.get("purging_at"):
            await release_stale_marker(
                trashed["purging_at"], unmark, owner_id=owner, workspace_id=workspace,
                meeting_ref=meeting_ref, purging_at=trashed["purging_at"],
                event="claw_meeting_routes", stage="meeting_restore_release_stale_marker")
        restored = await restore(owner_id=owner, workspace_id=workspace,
                                 meeting_ref=meeting_ref)
        projection = (await store.load(owner_id=owner, workspace_id=workspace,
                                       meeting_ref=meeting_ref)) if restored else None
    except MeetingRecordError:
        return _error(503, "meeting_records_unavailable")
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="claw_meeting_routes", stage="meeting_restore", exc=exc)
        return _error(503, "meeting_records_unavailable")
    if not restored or projection is None:
        return _error(404, "meeting_not_found")
    return JSONResponse({"ok": True, "contract_version": _CONTRACT,
                         "meeting_ref": meeting_ref, "restored": True,
                         "meeting": projection}, headers=_NO_STORE)


async def claw_meeting_permanent_delete(request: Request) -> Response:
    authority = await _authority(request)
    if isinstance(authority, Response):
        return authority
    store, owner, workspace = authority
    meeting_ref = request.path_params.get("meeting_ref")
    if not isinstance(meeting_ref, str) or not _MEETING_REF.fullmatch(meeting_ref):
        return _error(404, "meeting_not_found")
    get_trashed = _method(store, "get_trashed")
    mark = _method(store, "mark_meeting_purging")
    purge = _method(store, "purge_meeting")
    unmark = _method(store, "unmark_meeting_purging")
    if None in (get_trashed, mark, purge, unmark):
        return _trash_unavailable()
    try:
        record = await get_trashed(owner_id=owner, workspace_id=workspace,
                                   meeting_ref=meeting_ref)
    except MeetingRecordError:
        return _error(503, "meeting_records_unavailable")
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="claw_meeting_routes",
            stage="meeting_permanent_delete_get_trashed", exc=exc)
        return _error(503, "meeting_records_unavailable")
    if record is None:
        return _error(404, "meeting_not_found")
    if record.get("purging_at") and not await release_stale_marker(
            record["purging_at"], unmark, owner_id=owner, workspace_id=workspace,
            meeting_ref=meeting_ref, purging_at=record["purging_at"],
            event="claw_meeting_routes", stage="meeting_permanent_delete_release_stale_marker"):
        return _error(409, "meeting_purge_in_progress")
    data = await _body(request, {"title"})
    if isinstance(data, Response):
        return data
    if set(data) != {"title"}:
        return _error(400, "meeting_request_invalid")
    if data.get("title") != record.get("title"):
        return _error(400, "meeting_title_confirmation_failed")
    try:
        marked_at = await mark(owner_id=owner, workspace_id=workspace,
                               meeting_ref=meeting_ref)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="claw_meeting_routes", stage="meeting_permanent_delete_mark", exc=exc)
        return _error(503, "meeting_records_unavailable")
    if not marked_at:
        return _error(409, "meeting_purge_in_progress")
    try:
        purged = await purge(owner_id=owner, workspace_id=workspace,
                             meeting_ref=meeting_ref, purging_at=marked_at)
    except Exception:
        await unmark_after_failure(
            unmark, owner_id=owner, workspace_id=workspace,
            meeting_ref=meeting_ref, purging_at=marked_at,
            event="claw_meeting_routes", stage="meeting_permanent_delete_unmark_after_error")
        return _error(503, "meeting_records_unavailable")
    if not purged:
        await unmark_after_failure(
            unmark, owner_id=owner, workspace_id=workspace,
            meeting_ref=meeting_ref, purging_at=marked_at,
            event="claw_meeting_routes", stage="meeting_permanent_delete_unmark_not_purged")
        return _error(503, "meeting_records_unavailable")
    return JSONResponse({
        "ok": True, "contract_version": _CONTRACT, "meeting_ref": meeting_ref,
        "purged": True, "drive_files_deleted": False,
        "drive_note": "PADIEM 회의 기록을 완전히 삭제했습니다. Google Drive 파일은 사용자 Drive에 남아 있습니다.",
    }, headers=_NO_STORE)


async def claw_meeting_action_restore(request: Request) -> Response:
    authority = await _authority(request)
    if isinstance(authority, Response):
        return authority
    store, owner, workspace = authority
    action_ref = request.path_params.get("action_ref")
    if not isinstance(action_ref, str) or not _ACTION_REF.fullmatch(action_ref):
        return _error(404, "meeting_action_not_found")
    restore_action = _method(store, "restore_action")
    if restore_action is None:
        return _trash_unavailable()
    try:
        restored = await restore_action(owner_id=owner, workspace_id=workspace,
                                        action_ref=action_ref)
    except MeetingRecordError:
        return _error(503, "meeting_records_unavailable")
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="claw_meeting_routes", stage="meeting_action_restore", exc=exc)
        return _error(503, "meeting_records_unavailable")
    if not restored:
        return _error(404, "meeting_action_not_found")
    return JSONResponse({"ok": True, "contract_version": _CONTRACT,
                         "action_ref": action_ref, "restored": True},
                        headers=_NO_STORE)

"""Authenticated browser review endpoints; no agent tool or execution authority."""
from __future__ import annotations

import json
import logging

from starlette.responses import JSONResponse

from padiem_ai_core.tier_limits import for_pc_limits
from .account_skill_contract import (
    SkillError, checked_document, edited_document, require_ref, verified_run_steps,
)
from .account_skill_store import AccountSkillStore
from .account_skill_versions import list_versions, restore_proposal
from .account_skill_revision import revision_proposal, reverify_revision
from .bounded_request_body import RequestBodyTooLarge, read_bounded_request_body
from .claw_memory_routes import _require_owner, _resolve_memory_workspace, _NO_STORE_HEADERS
from .history_project_cursor import ProjectCursorError
from .member_grade_access import verified_pc_tool_limits
from .saved_output_routes import MAX_OUTPUT_BODY_BYTES
from .saved_outputs import MAX_OUTPUT_LIST
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)


def reply(value, status=200):
    return JSONResponse(value, status_code=status, headers=_NO_STORE_HEADERS)


async def _body(request):
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise SkillError("unsupported_media_type", 415)
    try:
        value = json.loads(await read_bounded_request_body(request, max_bytes=MAX_OUTPUT_BODY_BYTES))
    except RequestBodyTooLarge:
        raise SkillError("skill_too_large", 413) from None
    except (ValueError, UnicodeError):
        raise SkillError("invalid_skill_payload") from None
    if not isinstance(value, dict):
        raise SkillError("invalid_skill_payload")
    return value


def _exact(data, fields):
    if set(data) != set(fields):
        raise SkillError("invalid_skill_payload")


def _store_method(store, name):
    method = getattr(store, name, None)
    return method if callable(method) else None


def _trash_unavailable():
    return SkillError("skill_trash_unavailable", 503)


async def _authority(request):
    uid = _require_owner(request)
    if uid is None:
        raise SkillError("unauthorized", 401)
    workspace = await _resolve_memory_workspace(request, uid)
    db = getattr(request.app.state, "account_data_db", None)
    if workspace is None or db is None:
        raise SkillError("skill_store_unavailable", 503)
    limits = for_pc_limits(await verified_pc_tool_limits(request, uid))
    return uid, workspace, AccountSkillStore(db), limits


async def _owned_draft(store, uid, workspace, pid):
    draft = await store.get_proposal(uid, workspace, require_ref(pid, "skp"))
    if draft is None:
        raise SkillError("skill_proposal_not_found", 404)
    return draft


def _check_digest(data, draft):
    if data.get("digest") != draft["digest"]:
        raise SkillError("skill_proposal_conflict", 409)


async def _create(request, uid, workspace, store, limits):
    data = await _body(request)
    admin = limits.saved_output_list is None
    if set(data) == {"skill_id", "restore_version"}:
        draft = await restore_proposal(
            store, uid, workspace, require_ref(data["skill_id"], "skl"),
            data["restore_version"], admin=admin,
        )
    elif set(data) == {"skill_id", "run_id", "dispatch_ids"}:
        draft = await revision_proposal(
            store, request.app.state.history_store, uid, workspace, data,
            admin=admin,
        )
    elif set(data) == {"skill_id"}:
        current = await store.detail(uid, require_ref(data["skill_id"], "skl"))
        if current is None:
            raise SkillError("skill_not_found", 404)
        doc = checked_document(current["name"], current["description"], current["steps"], admin=admin)
        doc.update(source_run_id=current["source_run_id"],
                   source_conversation_id=current["source_conversation_id"])
        draft = await store.create_proposal(uid, workspace, doc, skill_id=current["skill_id"],
                                            base_version=current["version"])
    else:
        _exact(data, {"run_id", "dispatch_ids", "name", "description"})
        conversation, steps = await verified_run_steps(
            request.app.state.history_store, user_id=uid, workspace_id=workspace,
            run_id=data["run_id"], dispatch_ids=data["dispatch_ids"])
        doc = checked_document(data["name"], data["description"], steps, admin=admin)
        doc.update(source_run_id=data["run_id"], source_conversation_id=conversation,
                   source_dispatch_ids=data["dispatch_ids"])
        draft = await store.create_proposal(uid, workspace, doc)
    return reply({"ok": True, "proposal": draft}, 201)


async def _edit(request, uid, workspace, store, limits):
    data = await _body(request)
    _exact(data, {"proposal_id", "digest", "document"})
    draft = await _owned_draft(store, uid, workspace, data["proposal_id"])
    _check_digest(data, draft)
    doc = edited_document(data["document"], draft, admin=limits.saved_output_list is None)
    for key in ("source_run_id", "source_conversation_id", "source_dispatch_ids",
                "source_revision_dispatch_ids", "source_revision_reason"):
        if key in draft:
            doc[key] = draft[key]
    edited = await store.edit_proposal(uid, workspace, draft, doc)
    return reply({"ok": True, "proposal": edited})


async def _approve(request, uid, workspace, store, limits):
    data = await _body(request)
    _exact(data, {"proposal_id", "digest", "approved"})
    if data["approved"] is not True:
        raise SkillError("explicit_approval_required")
    pid = require_ref(data["proposal_id"], "skp")
    existing = await store.receipt(uid, pid, data["digest"])
    if existing is not None:
        return reply({"ok": True, "skill": existing})
    draft = await _owned_draft(store, uid, workspace, pid)
    _check_digest(data, draft)
    # Revalidate the visible text and original terminal receipts before saving.
    doc = edited_document({"name": draft["name"], "description": draft["description"],
                           "steps": [step["text"] for step in draft["steps"]]},
                          draft, admin=limits.saved_output_list is None)
    if any(doc[key] != draft[key] for key in doc):
        raise SkillError("skill_proposal_conflict", 409)
    if "source_revision_dispatch_ids" in draft:
        await reverify_revision(
            store, request.app.state.history_store, uid, workspace, draft,
        )
    if draft["base_version"] is None:
        conversation, _ = await verified_run_steps(
            request.app.state.history_store, user_id=uid, workspace_id=workspace,
            run_id=draft["source_run_id"], dispatch_ids=draft["source_dispatch_ids"])
        if conversation != draft["source_conversation_id"]:
            raise SkillError("skill_source_not_found", 404)
    skill = await store.approve(uid, workspace, draft)
    return reply({"ok": True, "skill": skill})


async def _reject(request, uid, workspace, store, limits):
    data = await _body(request)
    _exact(data, {"proposal_id"})
    pid = require_ref(data["proposal_id"], "skp")
    if not await store.reject(uid, workspace, pid):
        raise SkillError("skill_proposal_not_found", 404)
    return reply({"ok": True, "persisted": False})


async def _list(request, uid, workspace, store, limits):
    if request.query_params.get("view") == "preferences":
        state = await store.reference_state(uid)
        if state is None:
            raise SkillError("skill_not_found", 404)
        return reply({"ok": True, **state})
    if "query" in request.query_params:
        state = await store.reference_state(uid)
        enabled = bool(state and state["auto_reference_enabled"])
        has_saved = bool(state and state["has_saved_skills"])
        if not enabled:
            return reply({"ok": True, "mode": "none", "matches": [],
                          "selected": None, "skills": [], "next_cursor": None,
                          "auto_reference_enabled": False, "has_saved_skills": has_saved})
        from .account_skill_search import search_enabled_skills

        found = await search_enabled_skills(
            store, uid, request.query_params.get("query", ""), limits=limits,
        )
        return reply({"ok": True, **found, "skills": found["matches"], "next_cursor": None,
                      "auto_reference_enabled": True, "has_saved_skills": has_saved})
    raw = request.query_params.get("limit")
    page_size = MAX_OUTPUT_LIST if raw is None else int(raw)
    if page_size < 1:
        raise SkillError("invalid_limit")
    if limits.saved_output_list is not None:
        page_size = min(page_size, limits.saved_output_list)
    if request.query_params.get("trashed") == "1":
        list_trashed = _store_method(store, "list_trashed")
        if list_trashed is None:
            raise _trash_unavailable()
        skills, cursor = await list_trashed(
            uid, page_size=page_size, cursor=request.query_params.get("cursor"))
        return reply({"ok": True, "skills": skills, "next_cursor": cursor})
    skills, cursor = await store.list_skills(uid, page_size=page_size,
                                            cursor=request.query_params.get("cursor"))
    return reply({"ok": True, "skills": skills, "next_cursor": cursor})


async def _detail(request, uid, workspace, store, limits):
    sid = require_ref(request.path_params.get("skill_id"), "skl")
    if request.method == "PATCH":
        data = await _body(request)
        _exact(data, {"enabled"})
        if type(data["enabled"]) is not bool:
            raise SkillError("invalid_skill_payload")
        if not await store.set_enabled(uid, sid, data["enabled"]):
            raise SkillError("skill_not_found", 404)
        return reply({"ok": True, "skill": await store.detail(uid, sid)})
    if request.method == "DELETE":
        trash = _store_method(store, "trash")
        if trash is None:
            raise _trash_unavailable()
        if not await trash(uid, sid):
            raise SkillError("skill_not_found", 404)
        return reply({"ok": True, "deleted": True, "trashed": True})
    if request.query_params.get("view") == "versions":
        result = await list_versions(
            store, uid, sid, limits=limits,
            raw_limit=request.query_params.get("limit"),
            cursor=request.query_params.get("cursor"),
        )
        return reply({"ok": True, **result})
    raw = request.query_params.get("version")
    version = None if raw is None else int(raw)
    if version is not None and version < 1:
        raise SkillError("invalid_skill_version")
    skill = await store.detail(uid, sid, version=version)
    if skill is None:
        raise SkillError("skill_not_found", 404)
    return reply({"ok": True, "skill": skill})


async def _restore(request, uid, workspace, store, limits):
    sid = require_ref(request.path_params.get("skill_id"), "skl")
    restore = _store_method(store, "restore")
    if restore is None:
        raise _trash_unavailable()
    if not await restore(uid, sid):
        raise SkillError("skill_not_found", 404)
    return reply({"ok": True, "restored": True, "skill": await store.detail(uid, sid)})


async def _permanent_delete(request, uid, workspace, store, limits):
    sid = require_ref(request.path_params.get("skill_id"), "skl")
    get_trashed = _store_method(store, "get_trashed")
    mark = _store_method(store, "mark_skill_purging")
    purge = _store_method(store, "purge_skill")
    unmark = _store_method(store, "unmark_skill_purging")
    if None in (get_trashed, mark, purge, unmark):
        raise _trash_unavailable()
    record = await get_trashed(uid, sid)
    if record is None:
        raise SkillError("skill_not_found", 404)
    if record.get("purging_at"):
        raise SkillError("skill_purge_in_progress", 409)
    data = await _body(request)
    _exact(data, {"name"})
    if not isinstance(data["name"], str) or data["name"] != record.get("name"):
        raise SkillError("skill_name_confirmation_failed", 400)
    marked_at = await mark(uid, sid)
    if not marked_at:
        raise SkillError("skill_purge_in_progress", 409)
    try:
        purged = await purge(uid, sid, marked_at)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="account_skill_routes",
            stage="permanent_delete_purge", exc=exc)
        purged = False
    if not purged:
        try:
            await unmark(uid, sid, marked_at)
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="account_skill_routes",
                stage="permanent_delete_unmark", exc=exc)
        raise SkillError("skill_store_unavailable", 503)
    return reply({"ok": True, "purged": True})


async def _route(request, action):
    try:
        return await action(request, *(await _authority(request)))
    except SkillError as exc:
        return reply({"ok": False, "error": {"code": exc.code, "message": "스킬 요청을 확인해 주세요."}}, exc.status)
    except ProjectCursorError:
        return reply({"ok": False, "error": {"code": "invalid_cursor"}}, 400)
    except ValueError:
        return reply({"ok": False, "error": {"code": "invalid_skill_payload"}}, 400)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="account_skill_routes", stage="skill_route", exc=exc)
        return reply({"ok": False, "error": {"code": "skill_store_unavailable"}}, 503)


async def skill_propose(request):
    return await _route(request, _create)


async def skill_edit_proposal(request):
    return await _route(request, _edit)


async def skill_approve(request):
    return await _route(request, _approve)


async def skill_reject(request):
    return await _route(request, _reject)


async def _update_preferences(request, uid, workspace, store, limits):
    data = await _body(request)
    _exact(data, {"auto_reference_enabled"})
    if type(data["auto_reference_enabled"]) is not bool:
        raise SkillError("invalid_skill_payload")
    if not await store.set_auto_reference_enabled(uid, data["auto_reference_enabled"]):
        raise SkillError("skill_not_found", 404)
    state = await store.reference_state(uid)
    return reply({"ok": True, "auto_reference_enabled": data["auto_reference_enabled"],
                  "has_saved_skills": bool(state and state["has_saved_skills"])})


async def skill_list(request):
    return await _route(request, _update_preferences if request.method == "PATCH" else _list)


async def skill_detail(request):
    return await _route(request, _detail)


async def skill_restore(request):
    return await _route(request, _restore)


async def skill_permanent_delete(request):
    return await _route(request, _permanent_delete)

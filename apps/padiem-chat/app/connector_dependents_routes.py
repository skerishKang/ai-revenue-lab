"""#8985 read-only dependency lookup for an app connection (connector).

Before the owner confirms removing an app connection, the Connectors screen may
ask what already uses it. This module answers that one question and nothing
else.

Authority boundaries:

* **Read only.** No disconnect, revoke, grant, write, provider call or send.
* **Signed-in owner only.** Automations are filtered by the caller's canonical
  subject inside the caller's canonical tenant. Projects come only from the
  caller's own product-user history page and are checked in the caller's
  canonical connector workspace. Request values never supply these identities.
* **Bounded and tolerant.** Each source has one short budget and bounded reads;
  a source that fails, is incomplete, or times out is reported as
  ``unavailable`` and the confirm flow keeps going. Nothing here can block a
  disconnect.

What actually references a connection (measured against the current schema):

* Claw automation rules store ``target_source='connectors'``; that is the only
  automation field naming connected apps. A rule does not store a concrete
  connector id, so every ``connectors``-target rule in the caller's tenant is
  counted for any connector. ``claw_rules.workspace_id`` is that tenant.
* A Chat project can bind exactly one Google Drive case folder. The binding
  lives in the Engine D1 (``padiem_engine_drive_case_folder_bindings``) keyed by
  ``workspace_ref`` + ``project_id`` + ``connector_id`` and is read through the
  existing per-project Engine ``status`` operation with the server-resolved
  canonical workspace. This is the only project-to-connector link.
* Project instructions (``projects.instructions``) and project files
  (``project_files``) have no connector column, and approved Claw memory's
  ``source_channel`` names notification channels rather than OAuth connectors.
  Those are not counted, and the dialog never claims them.
"""

from __future__ import annotations

import asyncio
import inspect
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse

from .auth_routes import auth_ready, current_user_id
from .connector_account_shadow import mode_connector_read
from .drive_case_folder_engine import DriveCaseFolderEngineError
import logging
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

# Connectors that have an owner-facing removal action on the Connectors screen.
SUPPORTED_CONNECTORS = frozenset({"google-drive", "gmail", "google-calendar", "github"})

# The automation target that means "this rule reads connected apps".
CONNECTOR_TARGET_SOURCE = "connectors"

# Answer shape bounds: a count plus a few display names, never a list dump.
MAX_NAMES_PER_KIND = 3  # tier-limit-keep: 3 확인 화면에 보여 주는 이름 개수
MAX_NAME_CHARS = 80  # tier-limit-keep: 3 확인 화면 이름 길이
PROJECT_SCAN_LIMIT = 50  # tier-limit-keep: 3 한 번에 확인하는 프로젝트 페이지
MAX_PROJECT_SCAN_PAGES = 4  # tier-limit-keep: 4 확인 조회 스캔 페이지 상한
LOOKUP_BUDGET_SECONDS = 1.5  # tier-limit-keep: 4 확인 조회 대기 상한(지연 보호)

_HEADERS = {"Cache-Control": "no-store, max-age=0", "Pragma": "no-cache"}


def _reply(payload: dict[str, Any], status: int = 200) -> JSONResponse:
    return JSONResponse(payload, status_code=status, headers=_HEADERS)


def _error(status: int, code: str, message: str) -> JSONResponse:
    return _reply({"ok": False, "error": {"code": code, "message": message}}, status)


def _name(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    if not text:
        return None
    return text[:MAX_NAME_CHARS]


def _kind(count: int, names: list[str]) -> dict[str, Any]:
    return {"count": count, "names": names[:MAX_NAMES_PER_KIND],
            "availability": "available"}


def _unavailable_kind() -> dict[str, Any]:
    return {"count": None, "names": [], "availability": "unavailable"}


def _is_connector_target(rule: Any) -> bool:
    target = getattr(rule, "target_source", None)
    return getattr(target, "value", target) == CONNECTOR_TARGET_SOURCE


async def _canonical_identity(request: Request) -> tuple[str, str] | None:
    seam = getattr(request.app.state, "connector_dependents_identity", None)
    if callable(seam):
        identity = await seam(request)
    else:
        product_user_id = current_user_id(request)
        shadow_store = getattr(request.app.state, "identity_shadow_store", None)
        authority = getattr(request.app.state, "control_plane_identity_authority", None)
        if not product_user_id or shadow_store is None or authority is None:
            return None
        from .control_plane_identity_shadow import resolve_refreshed_session

        session = await resolve_refreshed_session(
            authority=authority, store=shadow_store, product_user_id=product_user_id,
        )
        identity = (session.tenant_id, session.subject.subject_id)
    if (not isinstance(identity, tuple) or len(identity) != 2
            or not all(isinstance(value, str) and value for value in identity)):
        return None
    return identity


async def _automations(request: Request) -> dict[str, Any]:
    """Count connector-target rules owned by the caller's canonical subject."""
    try:
        identity = await _canonical_identity(request)
        if identity is None:
            return _unavailable_kind()
        tenant_id, subject_id = identity
        store = getattr(request.app.state, "claw_automation_store", None)
        if store is None or not callable(getattr(store, "list_rules", None)):
            return _unavailable_kind()
        rules = store.list_rules(tenant_id)
        if inspect.isawaitable(rules):
            rules = await rules
        if not isinstance(rules, list):
            return _unavailable_kind()
        matching = []
        for rule in rules:
            if not _is_connector_target(rule):
                continue
            subject = getattr(rule, "canonical_subject_id", None)
            if not isinstance(subject, str) or not subject:
                # A legacy or malformed connector rule cannot be attributed;
                # counting the rest would silently undercount the caller.
                return _unavailable_kind()
            if subject == subject_id:
                matching.append(rule)
        names = [name for name in (_name(getattr(rule, "name", None)) for rule in matching)
                 if name]
        return _kind(len(matching), names)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="connector_dependents_routes", stage="automation_scan", exc=exc)
        return _unavailable_kind()


async def _projects(request: Request, connector_id: str) -> dict[str, Any]:
    """Count the caller's own projects bound to this connector's Drive folder.

    Only a Google Drive binding exists today. The workspace is the same
    canonical resolver the Drive routes use, and project ids come only from the
    caller's own HistoryStore page.
    """
    if connector_id != "google-drive":
        return _kind(0, [])
    try:
        uid = current_user_id(request)
        if not uid:
            return _unavailable_kind()
        history = getattr(request.app.state, "history_store", None)
        shadow_store = getattr(request.app.state, "identity_shadow_store", None)
        identity = getattr(request.app.state, "control_plane_identity_authority", None)
        client = getattr(request.app.state, "drive_case_folder_engine_client", None)
        if history is None or shadow_store is None or identity is None or client is None:
            return _unavailable_kind()
        page_fn = getattr(history, "list_projects_page", None)
        if not callable(page_fn):
            return _unavailable_kind()
        projects = []
        cursor = None
        seen_cursors = set()
        for _ in range(MAX_PROJECT_SCAN_PAGES):
            page, next_cursor = await page_fn(
                uid, limit=PROJECT_SCAN_LIMIT, cursor=cursor,
            )
            if not isinstance(page, list):
                return _unavailable_kind()
            projects.extend(page)
            if next_cursor is None:
                break
            if not isinstance(next_cursor, str) or not next_cursor or next_cursor in seen_cursors:
                return _unavailable_kind()
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        else:
            return _unavailable_kind()

        shadow = await shadow_store.load_projection(uid)
        session_id = getattr(shadow, "auth_session_id", None) if shadow is not None else None
        if not isinstance(session_id, str) or not session_id:
            return _unavailable_kind()
        workspace_ref = await mode_connector_read(identity, "workspace", session_id=session_id)
        if not isinstance(workspace_ref, str) or not workspace_ref:
            return _unavailable_kind()

        project_ids = []
        for project in projects:
            pid = getattr(project, "project_id", None) or getattr(project, "id", None)
            if not isinstance(pid, str) or not pid:
                return _unavailable_kind()
            project_ids.append(pid)
        results = await asyncio.gather(
            *(client.status(workspace_ref=workspace_ref, project_id=pid)
              for pid in project_ids),
            return_exceptions=True,
        )
        if any(isinstance(result, BaseException) for result in results):
            return _unavailable_kind()
        if any(not isinstance(result, dict) or type(result.get("configured")) is not bool
               for result in results):
            return _unavailable_kind()
        matched = [
            name for project, result in zip(projects, results)
            if result["configured"] is True
            for name in [_name(getattr(project, "name", None))]
            if name
        ]
        count = sum(result["configured"] is True for result in results)
        return _kind(count, matched)
    except DriveCaseFolderEngineError:
        return _unavailable_kind()
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="connector_dependents_routes", stage="project_scan", exc=exc)
        return _unavailable_kind()


async def _bounded(coro) -> dict[str, Any]:
    try:
        return await asyncio.wait_for(coro, timeout=LOOKUP_BUDGET_SECONDS)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="connector_dependents_routes", stage="bounded_lookup", exc=exc)
        return _unavailable_kind()


async def connector_dependents(request: Request) -> JSONResponse:
    """GET /api/connectors/{connector_id}/dependents — read-only usage summary."""
    if not auth_ready(request):
        return _error(503, "connector_dependents_unavailable", "연결 정보를 확인할 수 없습니다.")
    if current_user_id(request) is None:
        return _error(401, "authentication_required", "인증이 필요합니다.")
    connector_id = str(request.path_params.get("connector_id") or "").strip()
    if connector_id not in SUPPORTED_CONNECTORS:
        return _error(400, "unsupported_connector", "지원하지 않는 연결입니다.")
    if list(request.query_params.keys()):
        return _error(400, "unexpected_query", "허용되지 않은 요청입니다.")

    automations, projects = await asyncio.gather(
        _bounded(_automations(request)),
        _bounded(_projects(request, connector_id)),
    )
    available = (automations["availability"] == "available"
                 and projects["availability"] == "available")
    return _reply({
        "ok": True,
        "connector_id": connector_id,
        "available": available,
        "total": (automations["count"] + projects["count"]
                  if available else None),
        "kinds": {"automations": automations, "projects": projects},
    })


CONNECTOR_DEPENDENTS_PATH = "/api/connectors/{connector_id}/dependents"

__all__ = [
    "CONNECTOR_DEPENDENTS_PATH",
    "SUPPORTED_CONNECTORS",
    "connector_dependents",
]

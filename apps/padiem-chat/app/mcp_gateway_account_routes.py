"""Existing authenticated PADIEM account UI manages MCP credentials/decisions."""
from __future__ import annotations

import json
import logging
import re

from starlette.responses import JSONResponse

from .auth_routes import current_user_id
from .mcp_gateway_store import MCP_PAT_EXPIRY_CHOICES, McpGatewayStoreError
from .connector_token_account import (
    connector_token_account_enabled, forget_connector_token, remember_verified_connector_token,
)
from .mcp_connector_address import configured_connector, request_connector
from .mcp_oauth_metadata import MCP_OAUTH_SCOPE, request_resource, served_path
from .same_origin_guard import expected_browser_origin
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)


MCP_TOKENS_PATH = "/api/account/mcp/tokens"
MCP_TOKEN_PATH = MCP_TOKENS_PATH + "/{token_id}"
MCP_APPROVALS_PATH = "/api/account/mcp/approvals"
MCP_APPROVAL_PATH = MCP_APPROVALS_PATH + "/{approval_id}"
_NO_STORE = {"Cache-Control": "no-store, max-age=0", "Pragma": "no-cache"}


class McpGatewayUnavailable(RuntimeError):
    """Public transport maps this to 503 without logging credential material."""


def _response(body, status=200):
    return JSONResponse(body, status_code=status, headers=_NO_STORE)


def _error(status, code, message):
    return _response({"error": {"code": code, "message": message}}, status)


def _unavailable():
    return _error(503, "mcp_settings_unavailable", "외부 AI 연결 설정을 지금 불러오지 못했습니다. 잠시 뒤 다시 시도해 주세요.")


def _mutation_origin(request):
    # Reuse the central origin authority for both legacy and shared-login
    # sessions, including a shared-login request without padiem_session cookie.
    expected = expected_browser_origin(request.app.state.settings)
    if expected is None:
        return _error(503, "origin_guard_unavailable", "요청 출처 확인을 사용할 수 없습니다.")
    if request.headers.get("origin", "").strip() != expected:
        return _error(403, "origin_rejected", "요청 출처를 확인할 수 없습니다.")
    return None


def _store(request):
    store = getattr(request.app.state, "mcp_gateway_store", None)
    if store is None:
        raise McpGatewayUnavailable("MCP settings unavailable")
    return store


async def _paired_device(request, owner_id, device_id):
    pairing = getattr(request.app.state, "pc_device_pairing_store", None)
    if pairing is None:
        raise McpGatewayUnavailable("PC pairing unavailable")
    # Existing authority excludes revoked/paused links and supplies only active
    # roots. This is re-read on every bearer request, not cached at issuance.
    # #9588: this read rides the queue door on the MCP auth path, so one
    # transient door stall failed the whole pc_shell_read with 503 before the
    # read was even dispatched. Retry the read-only check exactly once; a
    # second failure still fails closed through the caller.
    try:
        return await pairing.link_for(user_id=owner_id, mesh_node_id=device_id)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="mcp_gateway_account_routes", stage="paired_device_retry", exc=exc)
        return await pairing.link_for(user_id=owner_id, mesh_node_id=device_id)


async def _pc_names(request, owner_id) -> dict[str, str]:
    """The owner's own names of the PCs, read once per answer. A missing one is said to be unreadable on the card."""
    try:
        links = await request.app.state.pc_device_pairing_store.links_for_owner(user_id=owner_id)
        return {link["mesh_node_id"]: link["label"] for link in links if link.get("mesh_node_id") and link.get("label")}
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="mcp_gateway_account_routes", stage="approval_pc_names", exc=exc)
        return {}


async def _approval_for_screen(request, owner_id, approval, names):
    """Add the PC's name and an attachment's display name and size for the owner's approval card."""
    if not isinstance(approval, dict):
        return approval
    if approval.get("device_id") in names:
        approval = {**approval, "device_name": names[approval["device_id"]]}
    if approval.get("tool_name") != "pc_write_attachment":
        return approval
    arguments = approval.get("arguments")
    attachment_id = arguments.get("chat_attachment_id") if isinstance(arguments, dict) else None
    if not isinstance(attachment_id, str) or not attachment_id:
        return approval
    try:
        from .tus_chat_attachment import chat_attachment_store

        store = chat_attachment_store(request)
        meta = await store.read_owner_attachment_meta(owner_id, attachment_id) if store else None
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="mcp_gateway_account_routes",
            stage="approval_attachment_meta", exc=exc)
        return approval
    if not isinstance(meta, dict):
        return approval
    extra = {}
    name = meta.get("name")
    size = meta.get("size_bytes")
    if isinstance(name, str) and name:
        extra["attachment_name"] = name
    if isinstance(size, int) and not isinstance(size, bool) and size >= 0:
        extra["attachment_size"] = size
    return {**approval, **extra} if extra else approval


async def authenticate_mcp_request(request) -> dict | None:
    """Bearer credentials never inherit an ambient browser cookie's owner."""
    forget_connector_token()
    header = request.headers.get("authorization", "")
    parts = header.split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    try:
        identity = await _store(request).authenticate(parts[1])
        if identity is None or not await _paired_device(request, identity["user_id"], identity["device_id"]):
            return None
        if identity.get("kind") == "oauth":
            # #9124: a token is good for the address it was issued for and no other.
            # An alias address is one address: its own token, and nobody else's.
            expected_resource = request_resource(
                getattr(request.app.state, "settings", None),
                served_path(request),
                request_connector(request))
            if (not expected_resource or identity.get("resource") != expected_resource
                    or identity.get("scope") != MCP_OAUTH_SCOPE):
                return None
    except Exception as exc:
        raise McpGatewayUnavailable("MCP authentication unavailable") from exc
    remember_verified_connector_token(owner_id=identity["user_id"], token_id=identity["token_id"])
    return {"owner_id": identity["user_id"], "device_id": identity["device_id"],
            "token_id": identity["token_id"], "name": identity["name"],
            # 2026-11-04: the consent's device scope rides with the principal
            # so device selection can refuse out-of-scope PCs without another
            # store round trip. NULL keeps a legacy token single-PC.
            "device_scope": identity.get("device_scope"),
            "device_scope_json": identity.get("device_scope_json")}


async def _json(request):
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise McpGatewayStoreError("JSON request required")
    try:
        value = json.loads((await request.body()).decode("utf-8"))
    except (ValueError, UnicodeError) as exc:
        raise McpGatewayStoreError("Invalid JSON") from exc
    if not isinstance(value, dict):
        raise McpGatewayStoreError("JSON object required")
    return value


async def _works_after_logout(request, owner):
    """Whether a web logout leaves this member an AI connection that still works."""
    for token in await _store(request).live_tokens(user_id=owner):
        if await _paired_device(request, owner, token["device_id"]):
            return True
    return False


async def mcp_tokens_get(request):
    owner = current_user_id(request)
    if not owner:
        return _error(401, "unauthorized", "로그인이 필요합니다.")
    try:
        body = {"ok": True, "tokens": await _store(request).list_tokens(user_id=owner)}
        connector = configured_connector(request)
        if connector is not None:
            body["recommended_endpoint"] = connector.resource
        if connector_token_account_enabled(request.app.state):
            body["works_after_logout"] = await _works_after_logout(request, owner)
        return _response(body)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="mcp_gateway_account_routes",
            stage="mcp_tokens_get", exc=exc)
        return _unavailable()


async def mcp_tokens_post(request):
    owner = current_user_id(request)
    if not owner:
        return _error(401, "unauthorized", "로그인이 필요합니다.")
    denied = _mutation_origin(request)
    if denied is not None:
        return denied
    try:
        body = await _json(request)
        if set(body) not in ({"name", "device_id"}, {"name", "device_id", "expires_in_days"}):
            raise McpGatewayStoreError("Unexpected credential fields")
        if "expires_in_days" in body and (type(body["expires_in_days"]) is not int or body["expires_in_days"] not in MCP_PAT_EXPIRY_CHOICES):
            return _error(400, "invalid_mcp_expiry", "만료 기간을 확인해 주세요.")
        if not isinstance(body["device_id"], str):
            raise McpGatewayStoreError("Invalid device")
        if not await _paired_device(request, owner, body["device_id"]):
            return _error(403, "pc_device_unavailable", "현재 연결된 내 PC를 선택해 주세요.")
        options = {"expires_in_days": body["expires_in_days"]} if "expires_in_days" in body else {}
        issued = await _store(request).issue_token(user_id=owner, device_id=body["device_id"], name=body["name"], **options)
    except (McpGatewayStoreError, ValueError):
        return _error(422, "invalid_mcp_token", "연결 이름과 내 PC를 확인해 주세요.")
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="mcp_gateway_account_routes", stage="mcp_tokens_post", exc=exc)
        return _unavailable()
    return _response({"ok": True, **issued}, 201)


async def mcp_token_delete(request):
    owner = current_user_id(request)
    if not owner:
        return _error(401, "unauthorized", "로그인이 필요합니다.")
    denied = _mutation_origin(request)
    if denied is not None:
        return denied
    try:
        revoked = await _store(request).revoke_token(user_id=owner, token_id=request.path_params["token_id"])
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="mcp_gateway_account_routes", stage="mcp_token_delete", exc=exc)
        return _unavailable()
    if not revoked:
        return _error(404, "mcp_token_not_found", "연결을 찾을 수 없습니다.")
    return _response({"ok": True})


MCP_OAUTH_CLIENTS_PATH = "/api/account/mcp/oauth/clients"
MCP_OAUTH_CLIENT_PATH = MCP_OAUTH_CLIENTS_PATH + "/{client_id}"
_OAUTH_CLIENT_ID = re.compile(r"mcpc_[0-9a-f]{32}\Z")


async def mcp_oauth_clients_get(request):
    """Active OAuth grants grouped by the AI client, for the signed-in owner.

    #7168: the response carries ids, the client's registered name, device ids,
    scopes and timestamps only. No token, secret or hash column is selected.
    """
    owner = current_user_id(request)
    if not owner:
        return _error(401, "unauthorized", "로그인이 필요합니다.")
    try:
        clients = await _store(request).list_oauth_clients(user_id=owner)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="mcp_gateway_account_routes", stage="mcp_oauth_clients_get", exc=exc)
        return _unavailable()
    return _response({"ok": True, "clients": clients})


async def mcp_oauth_client_delete(request):
    """Revoke every active OAuth grant this owner has for one AI client.

    #7168: idempotent (no matching grant -> 0 revoked, still 200) and
    owner-scoped in the same UPDATE, so a foreign client_id matches nothing.
    """
    owner = current_user_id(request)
    if not owner:
        return _error(401, "unauthorized", "로그인이 필요합니다.")
    denied = _mutation_origin(request)
    if denied is not None:
        return denied
    client_id = request.path_params.get("client_id")
    if not isinstance(client_id, str) or not _OAUTH_CLIENT_ID.fullmatch(client_id):
        return _error(404, "mcp_oauth_client_not_found", "연결을 찾을 수 없습니다.")
    try:
        revoked = await _store(request).revoke_oauth_client(user_id=owner, client_id=client_id)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="mcp_gateway_account_routes", stage="mcp_oauth_client_delete", exc=exc)
        return _unavailable()
    return _response({"ok": True, "revoked": revoked})


async def mcp_approvals_get(request):
    owner = current_user_id(request)
    if not owner:
        return _error(401, "unauthorized", "로그인이 필요합니다.")
    try:
        approvals = await _store(request).list_approvals(user_id=owner)
        names = await _pc_names(request, owner) if approvals else {}
        approvals = [await _approval_for_screen(request, owner, approval, names) for approval in approvals]
        return _response({"ok": True, "approvals": approvals})
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="mcp_gateway_account_routes", stage="mcp_approvals_get", exc=exc)
        return _unavailable()


async def mcp_approval_get(request):
    """Read one owner-scoped approval for the screen; never decides it."""
    owner = current_user_id(request)
    if not owner:
        return _error(401, "unauthorized", "로그인이 필요합니다.")
    try:
        viewed = await _store(request).get_approval_state(
            user_id=owner, approval_id=request.path_params["approval_id"])
    except McpGatewayUnavailable:
        return _unavailable()
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="mcp_gateway_account_routes", stage="mcp_approval_get", exc=exc)
        return _unavailable()
    if viewed is None:
        return _error(
            404, "mcp_approval_not_found",
            "이 승인은 현재 로그인한 계정의 작업이 아니거나 찾을 수 없습니다.")
    state = viewed.get("state")
    if state == "expired":
        return _error(
            410, "mcp_approval_expired",
            "승인 시간이 지났습니다. 외부 AI에서 같은 작업을 다시 요청해 주세요.")
    if state == "finished":
        return _error(
            409, "mcp_approval_finished",
            "이미 끝난 승인입니다. 외부 AI에 같은 작업을 다시 요청해 주세요.")
    approval = {key: value for key, value in viewed.items() if key != "state"}
    approval = await _approval_for_screen(request, owner, approval, await _pc_names(request, owner))
    return _response({"ok": True, "approval": approval, "state": state})


async def mcp_approval_post(request):
    owner = current_user_id(request)
    if not owner:
        return _error(401, "unauthorized", "로그인이 필요합니다.")
    denied = _mutation_origin(request)
    if denied is not None:
        return denied
    try:
        body = await _json(request)
        if set(body) != {"decision", "request_digest"}:
            raise McpGatewayStoreError("Unexpected decision fields")
        store = _store(request)
        pending = await store.get_approval(user_id=owner, approval_id=request.path_params["approval_id"])
        if pending is None or not await _paired_device(request, owner, pending["device_id"]):
            return _error(404, "mcp_approval_not_found", "확인할 작업을 찾을 수 없습니다.")
        approved = await store.decide_approval(user_id=owner, approval_id=pending["id"],
                                              request_digest=body["request_digest"], decision=body["decision"])
    except (McpGatewayStoreError, ValueError):
        return _error(422, "invalid_mcp_decision", "확인할 작업과 선택을 다시 확인해 주세요.")
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="mcp_gateway_account_routes", stage="mcp_approval_post", exc=exc)
        return _unavailable()
    if approved is None:
        return _error(409, "mcp_approval_unavailable", "이미 처리했거나 시간이 지난 작업입니다. 외부 AI에서 다시 요청해 주세요.")
    return _response({"ok": True, "approval": await _approval_for_screen(
        request, owner, approved, await _pc_names(request, owner))})

"""Personal MCP credentials and exact owner-confirmation receipts in Chat's DB.

Credentials authenticate an existing account/device pair; they grant no folder,
command, Connector or Engine entitlement. Existing PC authorities still decide
each execution. The approval receipt records one first-party user decision,
not an Engine continuation or a reusable permission.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import re
import secrets
from typing import Any
from uuid import uuid4

from padiem_ai_core.pc_device_identity import is_pc_device_id
from padiem_ai_core.agent_approval import MAX_APPROVAL_WINDOW, tool_invocation_digest
from padiem_ai_core.tool_runtime import ToolInvocation

from .history import _row_to_dict, _rows_from_result


MCP_APPROVAL_TTL_SECONDS = int(MAX_APPROVAL_WINDOW.total_seconds())
MCP_OAUTH_ACCESS_SECONDS = 3600
MCP_OAUTH_REFRESH_SECONDS = 30 * 24 * 60 * 60
MCP_OAUTH_CODE_SECONDS = 600
#: Last-use telemetry is not an authorization or token expiry clock.
MCP_LAST_USED_REFRESH_SECONDS = 60  # tier-limit-keep: 2 deduplicate last-use telemetry writes
#: Default lifetime of a newly issued personal token. Deployments can move it
#: with PADIEM_MCP_PAT_TTL_DAYS; legacy requests use this configured default.
MCP_PAT_TTL_DAYS = 90
MCP_PAT_EXPIRY_CHOICES = frozenset({30, 90, 365})  # tier-limit-keep: 1 fixed selectable personal-token lifetimes in days
_OWNER = re.compile(r"usr_[0-9a-f]{32}\Z")
_TOKEN = re.compile(r"mcp_[0-9a-f]{32}\Z")
_CLIENT = re.compile(r"mcpc_[0-9a-f]{32}\Z")
_APPROVAL = re.compile(r"mcpa_[0-9a-f]{32}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_JOB_RECEIPT = re.compile(r"dsp_[0-9a-f]{32}\Z")
# Only a starting tool can establish ownership. Follow-up audits may record
# the same receipt but cannot grant access to a new dispatch.
PC_ENGINE_JOB_TOOLS = frozenset({
    "pc_list", "pc_read", "pc_search", "pc_file_info", "pc_search_contents",
    "pc_write", "pc_write_attachment", "pc_move", "pc_edit", "pc_delete", "pc_mkdir",
    "pc_browser_open", "pc_browser_read", "pc_browser_act", "pc_browser_screenshot",
})
_JOB_START_TOOLS = tuple(sorted(PC_ENGINE_JOB_TOOLS | {"pc_shell", "pc_shell_start"}))
_JOB_RECEIPT_TOOLS = frozenset(_JOB_START_TOOLS) | {"pc_shell_read", "pc_shell_stop", "pc_shell_input"}
_TOKEN_COLUMNS = "id,name,device_id,created_at,last_used_at,revoked_at,kind,expires_at"


_WAITING_SAME_WORK = (
    "SELECT id FROM padiem_mcp_approvals WHERE user_id=? AND token_id=? AND device_id=? AND tool_name=? "
    "AND request_digest=? AND status='pending' AND expires_at>?")


class McpGatewayStoreError(ValueError):
    pass


def _stamp(value: datetime | None = None) -> str:
    return (value or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _owner(value):
    if not isinstance(value, str) or not _OWNER.fullmatch(value):
        raise McpGatewayStoreError("Invalid account")
    return value


def mcp_audit_arguments(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Session input contributes metadata and length, never text or its hash."""
    if tool_name != "pc_shell_input":
        return arguments
    allowed = {"job_id", "enter", "key", "secret", "offset", "length", "wait_ms", "device"}
    safe = {key: value for key, value in arguments.items() if key in allowed}
    text = arguments.get("text")
    size = len(text.encode("utf-8")) if isinstance(text, str) else arguments.get("text_bytes", 0)
    if isinstance(size, int) and not isinstance(size, bool) and size >= 0:
        safe["text_bytes"] = size
    return safe


def mcp_request_digest(tool_name: str, arguments: dict[str, Any]) -> str:
    """Metadata for input, exact material otherwise; DB columns bind ownership."""
    if not isinstance(tool_name, str) or not tool_name or not isinstance(arguments, dict):
        raise McpGatewayStoreError("Invalid tool request")
    return tool_invocation_digest(ToolInvocation(
        tool_id=tool_name, arguments=mcp_audit_arguments(tool_name, arguments)))


def _public_approval(row):
    return {key: row[key] for key in ("id", "token_id", "token_name", "device_id", "tool_name",
            "request_digest", "created_at", "expires_at", "status")} | {"arguments": json.loads(row["arguments_json"])}


class D1McpGatewayStore:
    def __init__(self, db: Any, *, secret_factory=None, pat_ttl_days=None):
        if not callable(getattr(db, "prepare", None)):
            raise ValueError("MCP database binding is missing")
        self._db = db
        # Injectable only at application construction, never from an HTTP body.
        self._secret_factory = secret_factory or (lambda: secrets.token_urlsafe(32))
        ttl = MCP_PAT_TTL_DAYS if pat_ttl_days is None else int(pat_ttl_days)
        if ttl < 1:
            raise ValueError("MCP personal token TTL must be at least 1 day")
        self._pat_ttl_days = ttl

    def _pat_expiry(self, moment, expires_in_days=None) -> str:
        days = self._pat_ttl_days if expires_in_days is None else expires_in_days
        return _stamp(moment + timedelta(days=days))

    def _pat_cutoff(self, moment) -> str:
        """A pre-expiry personal token counts as live until created_at + TTL."""
        return _stamp(moment - timedelta(days=self._pat_ttl_days))

    async def _first(self, sql, *values):
        return _row_to_dict(await self._db.prepare(sql).bind(*values).first())

    async def _all(self, sql, *values):
        return _rows_from_result(await self._db.prepare(sql).bind(*values).run())

    async def _run(self, sql, *values):
        return await self._db.prepare(sql).bind(*values).run()

    async def issue_token(self, *, user_id: str, device_id: str, name: str, now=None, expires_in_days=None) -> dict:
        owner = _owner(user_id)
        if expires_in_days is not None and (type(expires_in_days) is not int or expires_in_days not in MCP_PAT_EXPIRY_CHOICES):
            raise McpGatewayStoreError("Invalid personal token lifetime")
        if (not is_pc_device_id(device_id) or not isinstance(name, str) or not name.strip()
                or any(ord(c) < 32 for c in name)):
            raise McpGatewayStoreError("Invalid token label or device")
        token_id = "mcp_" + uuid4().hex
        token = token_id + "." + self._secret_factory()
        issued_at = now or datetime.now(timezone.utc)
        moment = _stamp(issued_at)
        expires_at = self._pat_expiry(issued_at, expires_in_days)
        await self._run("INSERT INTO padiem_mcp_tokens (id,user_id,device_id,name,token_sha256,created_at,kind,expires_at) VALUES (?,?,?,?,?,?,'pat',?)",
                        token_id, owner, device_id, name.strip(), hashlib.sha256(token.encode()).hexdigest(), moment, expires_at)
        # The only return containing the credential. Neither list nor audit uses it.
        return {"id": token_id, "name": name.strip(), "device_id": device_id, "created_at": moment,
                "expires_at": expires_at, "last_used_at": None, "revoked_at": None, "token": token}

    async def list_tokens(self, *, user_id: str) -> list[dict]:
        return await self._all(f"SELECT {_TOKEN_COLUMNS} FROM padiem_mcp_tokens WHERE user_id=? ORDER BY created_at DESC,id", _owner(user_id))

    async def list_oauth_clients(self, *, user_id: str) -> list[dict]:
        """Active OAuth grants grouped by the AI client that requested them.

        #7168: one row per authorization, so repeated connections from the same
        AI used to appear as many separate credentials. This view keeps the
        grouping server-side and never selects a token/hash column: ids, the
        client's registered name, device ids, scopes and timestamps only.
        """
        owner = _owner(user_id)
        rows = await self._all(
            "SELECT t.client_id AS client_id, t.device_id AS device_id, t.scope AS scope, "
            "t.created_at AS created_at, t.last_used_at AS last_used_at, "
            "COALESCE(c.client_name, t.client_id) AS client_name "
            "FROM padiem_mcp_tokens t "
            "LEFT JOIN padiem_mcp_oauth_clients c ON c.client_id=t.client_id "
            "WHERE t.user_id=? AND t.kind='oauth' AND t.revoked_at IS NULL "
            "ORDER BY t.created_at DESC, t.id DESC", owner)
        grouped: dict[str, dict] = {}
        for row in rows:
            client_id = row.get("client_id")
            if not isinstance(client_id, str) or not client_id:
                continue
            group = grouped.setdefault(client_id, {
                "client_id": client_id,
                "client_name": row.get("client_name") or client_id,
                "active_grants": 0,
                "devices": [],
                "scopes": [],
                "created_at": row.get("created_at"),
                "latest_grant_at": row.get("created_at"),
                "last_used_at": row.get("last_used_at"),
            })
            group["active_grants"] += 1
            device_id = row.get("device_id")
            if isinstance(device_id, str) and device_id and device_id not in group["devices"]:
                group["devices"].append(device_id)
            scope = row.get("scope")
            if isinstance(scope, str) and scope and scope not in group["scopes"]:
                group["scopes"].append(scope)
            created = row.get("created_at")
            if isinstance(created, str):
                if not isinstance(group["created_at"], str) or created < group["created_at"]:
                    group["created_at"] = created
                if not isinstance(group["latest_grant_at"], str) or created > group["latest_grant_at"]:
                    group["latest_grant_at"] = created
            used = row.get("last_used_at")
            if isinstance(used, str) and (
                not isinstance(group["last_used_at"], str) or used > group["last_used_at"]
            ):
                group["last_used_at"] = used
        clients = list(grouped.values())
        for group in clients:
            group["devices"].sort()
            group["scopes"].sort()
        clients.sort(
            key=lambda group: (str(group.get("latest_grant_at") or ""), group["client_id"]),
            reverse=True,
        )
        return clients

    async def revoke_oauth_client(self, *, user_id: str, client_id: str, now=None) -> int:
        """Revoke every active OAuth grant this owner has for one AI client.

        #7168: owner-scoped and idempotent. A foreign or unknown client_id
        matches no row and returns 0; another account's grants can never be
        touched because the owner predicate is part of the same UPDATE.
        """
        owner = _owner(user_id)
        if not isinstance(client_id, str) or not _CLIENT.fullmatch(client_id):
            return 0
        rows = await self._all(
            "UPDATE padiem_mcp_tokens SET revoked_at=COALESCE(revoked_at,?) "
            "WHERE user_id=? AND client_id=? AND kind='oauth' AND revoked_at IS NULL "
            "RETURNING id", _stamp(now), owner, client_id)
        return len(rows)

    async def authenticate(self, token: str, *, now=None) -> dict | None:
        if not isinstance(token, str) or len(token) > 256 or "." not in token:
            return None
        token_id, _ = token.split(".", 1)
        if not _TOKEN.fullmatch(token_id):
            return None
        moment = now or datetime.now(timezone.utc)
        stamp = _stamp(moment)
        cutoff = self._pat_cutoff(moment)
        refresh_before = _stamp(moment - timedelta(seconds=MCP_LAST_USED_REFRESH_SECONDS))
        digest = hashlib.sha256(token.encode()).hexdigest()
        row = await self._active_token(token_id, stamp, cutoff)
        if not row or not hmac.compare_digest(row["token_sha256"], digest):
            return None
        last_used = row.get("last_used_at")
        if last_used is None or last_used < refresh_before:
            # A concurrent refresh may already have recorded a newer use.
            # Never authenticate from the UPDATE result or cache a token.
            await self._run(
                "UPDATE padiem_mcp_tokens SET last_used_at=? WHERE id=? AND token_sha256=? "
                "AND revoked_at IS NULL AND "
                "(expires_at>? OR (kind!='oauth' AND expires_at IS NULL AND created_at>?)) "
                "AND (last_used_at IS NULL OR last_used_at<?)",
                stamp, token_id, digest, stamp, cutoff, refresh_before)
            row = await self._active_token(token_id, stamp, cutoff)
            if not row or not hmac.compare_digest(row["token_sha256"], digest):
                return None
        return {"token_id": row["id"], "user_id": row["user_id"], "device_id": row["device_id"],
                "name": row["name"], "kind": row.get("kind") or "pat",
                "resource": row.get("resource"), "scope": row.get("scope"),
                # 2026-11-04: the consent's device scope. NULL is a pre-existing
                # single-PC token and means exactly the bound device.
                "device_scope": row.get("device_scope"),
                "device_scope_json": row.get("device_scope_json")}

    async def _active_token(self, token_id, stamp, cutoff):
        # A fresh read for every authentication; OAuth has no legacy PAT fallback.
        return await self._first(
            "SELECT id,user_id,device_id,name,token_sha256,kind,expires_at,created_at,resource,scope,"
            "device_scope,device_scope_json,last_used_at FROM padiem_mcp_tokens "
            "WHERE id=? AND revoked_at IS NULL "
            "AND (expires_at>? OR (kind!='oauth' AND expires_at IS NULL AND created_at>?))",
            token_id, stamp, cutoff)

    async def live_tokens(self, *, user_id: str, now=None) -> list[dict]:
        """Every connection this owner still has: not disconnected, not run out.

        An OAuth grant counts while it can still be refreshed; its hour-long
        access half may lapse in the middle of a running PC job.
        """
        moment = now or datetime.now(timezone.utc)
        return await self._all(
            "SELECT id,device_id FROM padiem_mcp_tokens WHERE user_id=? AND revoked_at IS NULL "
            "AND (COALESCE(refresh_expires_at,expires_at)>? "
            "OR (kind!='oauth' AND expires_at IS NULL AND created_at>?))",
            _owner(user_id), _stamp(moment), self._pat_cutoff(moment))

    async def revoke_token(self, *, user_id: str, token_id: str, now=None) -> bool:
        owner = _owner(user_id)
        if not isinstance(token_id, str) or not _TOKEN.fullmatch(token_id):
            return False
        row = await self._first("SELECT id FROM padiem_mcp_tokens WHERE id=? AND user_id=?", token_id, owner)
        if not row:
            return False
        await self._run("UPDATE padiem_mcp_tokens SET revoked_at=COALESCE(revoked_at,?) WHERE id=? AND user_id=?", _stamp(now), token_id, owner)
        return True

    async def revoke_all_tokens(self, *, user_id: str, now=None) -> int:
        """Revoke every live credential of one owner: personal tokens and the
        OAuth grants (access hash plus rotating refresh hash) alike.

        The owner predicate is part of the same UPDATE, so another account's
        rows can never be touched, and the write is idempotent: rows already
        revoked stay revoked and are not counted.
        """
        owner = _owner(user_id)
        rows = await self._all(
            "UPDATE padiem_mcp_tokens SET revoked_at=COALESCE(revoked_at,?) "
            "WHERE user_id=? AND revoked_at IS NULL RETURNING id", _stamp(now), owner)
        return len(rows)

    # --- OAuth 2.1 clients, authorization codes and refreshable grants -----

    @staticmethod
    def _split_oauth_token(token):
        if not isinstance(token, str) or len(token) > 256 or "." not in token:
            return None
        token_id, secret = token.split(".", 1)
        if not _TOKEN.fullmatch(token_id) or not secret:
            return None
        return token_id, secret

    async def register_oauth_client(self, *, client_name: str, redirect_uris: list[str],
                                    token_endpoint_auth_method: str, now=None) -> dict:
        if (not isinstance(client_name, str) or not client_name.strip()
                or not isinstance(redirect_uris, list) or not redirect_uris
                or token_endpoint_auth_method not in {"none", "client_secret_post", "client_secret_basic"}):
            raise McpGatewayStoreError("Invalid OAuth client")
        client_id = "mcpc_" + uuid4().hex
        secret = None if token_endpoint_auth_method == "none" else "mcs_" + secrets.token_urlsafe(32)
        moment = _stamp(now or datetime.now(timezone.utc))
        await self._run(
            "INSERT INTO padiem_mcp_oauth_clients (client_id,client_secret_sha256,client_name,"
            "redirect_uris_json,token_endpoint_auth_method,created_at) VALUES (?,?,?,?,?,?)",
            client_id, None if secret is None else hashlib.sha256(secret.encode()).hexdigest(),
            client_name.strip(), json.dumps(redirect_uris, ensure_ascii=False, separators=(",", ":")),
            token_endpoint_auth_method, moment)
        return {"client_id": client_id, "client_secret": secret, "client_name": client_name.strip(),
                "redirect_uris": list(redirect_uris),
                "token_endpoint_auth_method": token_endpoint_auth_method,
                "client_id_issued_at": moment}

    async def get_oauth_client(self, client_id: str) -> dict | None:
        if not isinstance(client_id, str) or not _CLIENT.fullmatch(client_id):
            return None
        row = await self._first(
            "SELECT client_id,client_secret_sha256,client_name,redirect_uris_json,"
            "token_endpoint_auth_method,created_at,last_used_at "
            "FROM padiem_mcp_oauth_clients WHERE client_id=?", client_id)
        if row is None:
            return None
        try:
            redirect_uris = json.loads(row["redirect_uris_json"])
        except (TypeError, ValueError):
            return None
        if not isinstance(redirect_uris, list) or not all(isinstance(value, str) for value in redirect_uris):
            return None
        return {**row, "redirect_uris": redirect_uris}

    async def touch_oauth_client(self, client_id: str, *, now=None) -> None:
        if not isinstance(client_id, str) or not _CLIENT.fullmatch(client_id):
            return
        await self._run("UPDATE padiem_mcp_oauth_clients SET last_used_at=? WHERE client_id=?",
                        _stamp(now), client_id)

    async def create_oauth_code(self, *, client_id: str, user_id: str, device_id: str,
                                redirect_uri: str, code_challenge: str, scope: str,
                                resource: str, now=None,
                                device_scope: str | None = None,
                                device_scope_json: str | None = None) -> str:
        owner = _owner(user_id)
        if not isinstance(client_id, str) or not _CLIENT.fullmatch(client_id):
            raise McpGatewayStoreError("Invalid OAuth client")
        if device_scope not in (None, "all", "selected"):
            raise McpGatewayStoreError("Invalid OAuth device scope")
        moment = now or datetime.now(timezone.utc)
        code = "mca_" + secrets.token_urlsafe(32)
        await self._run(
            "INSERT INTO padiem_mcp_oauth_codes (code_sha256,client_id,user_id,device_id,redirect_uri,"
            "code_challenge,code_challenge_method,scope,resource,created_at,expires_at,"
            "device_scope,device_scope_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            hashlib.sha256(code.encode()).hexdigest(), client_id, owner, device_id, redirect_uri,
            code_challenge, "S256", scope, resource, _stamp(moment),
            _stamp(moment + timedelta(seconds=MCP_OAUTH_CODE_SECONDS)),
            device_scope, device_scope_json)
        return code

    async def consume_oauth_code(self, *, code: str, client_id: str, redirect_uri: str,
                                 now=None) -> dict | None:
        if (not isinstance(code, str) or not code or len(code) > 256
                or not isinstance(client_id, str) or not _CLIENT.fullmatch(client_id)):
            return None
        moment = now or datetime.now(timezone.utc)
        stamp = _stamp(moment)
        row = await self._first(
            "UPDATE padiem_mcp_oauth_codes SET consumed_at=? WHERE code_sha256=? AND client_id=? "
            "AND redirect_uri=? AND consumed_at IS NULL AND expires_at>? "
            "RETURNING user_id,device_id,code_challenge,code_challenge_method,scope,resource,"
            "device_scope,device_scope_json",
            stamp, hashlib.sha256(code.encode()).hexdigest(), client_id, redirect_uri, stamp)
        return _row_to_dict(row) if row else None

    async def issue_oauth_tokens(self, *, client_name: str, client_id: str, user_id: str,
                                 device_id: str, scope: str, resource: str, now=None,
                                 device_scope: str | None = None,
                                 device_scope_json: str | None = None) -> dict:
        owner = _owner(user_id)
        if not isinstance(client_id, str) or not _CLIENT.fullmatch(client_id):
            raise McpGatewayStoreError("Invalid OAuth client")
        if not is_pc_device_id(device_id):
            raise McpGatewayStoreError("Invalid OAuth device")
        if device_scope not in (None, "all", "selected"):
            raise McpGatewayStoreError("Invalid OAuth device scope")
        moment = now or datetime.now(timezone.utc)
        token_id = "mcp_" + uuid4().hex
        access_secret = secrets.token_urlsafe(32)
        refresh_secret = secrets.token_urlsafe(32)
        name = ((client_name.strip()[:96] if isinstance(client_name, str) and client_name.strip()
                 else "MCP OAuth") + " (OAuth)")
        access_token = token_id + "." + access_secret
        refresh_token = token_id + "." + refresh_secret
        access_expires = moment + timedelta(seconds=MCP_OAUTH_ACCESS_SECONDS)
        refresh_expires = moment + timedelta(seconds=MCP_OAUTH_REFRESH_SECONDS)
        await self._run(
            "INSERT INTO padiem_mcp_tokens (id,user_id,device_id,name,token_sha256,created_at,kind,"
            "expires_at,refresh_token_sha256,refresh_expires_at,client_id,scope,resource,"
            "device_scope,device_scope_json) VALUES (?,?,?,?,?,?,'oauth',?,?,?,?,?,?,?,?)",
            token_id, owner, device_id, name,
            hashlib.sha256(access_token.encode()).hexdigest(), _stamp(moment),
            _stamp(access_expires), hashlib.sha256(refresh_token.encode()).hexdigest(),
            _stamp(refresh_expires), client_id, scope, resource, device_scope, device_scope_json)
        return {"access_token": access_token, "refresh_token": refresh_token,
                "token_type": "Bearer", "expires_in": MCP_OAUTH_ACCESS_SECONDS,
                "scope": scope, "resource": resource}

    async def refresh_oauth_tokens(self, *, refresh_token: str, client_id: str, now=None) -> dict | None:
        split = self._split_oauth_token(refresh_token)
        if split is None or not isinstance(client_id, str) or not _CLIENT.fullmatch(client_id):
            return None
        token_id, provided = split
        moment = now or datetime.now(timezone.utc)
        stamp = _stamp(moment)
        row = await self._first(
            "SELECT id,user_id,device_id,name,refresh_token_sha256,refresh_expires_at,client_id,"
            "scope,resource,revoked_at,kind FROM padiem_mcp_tokens WHERE id=? AND client_id=? AND kind='oauth'",
            token_id, client_id)
        if (row is None or row.get("revoked_at") is not None
                or not isinstance(row.get("refresh_token_sha256"), str)
                or not hmac.compare_digest(row["refresh_token_sha256"], hashlib.sha256(refresh_token.encode()).hexdigest())
                or not isinstance(row.get("refresh_expires_at"), str)
                or row["refresh_expires_at"] <= stamp):
            return None
        access_secret = secrets.token_urlsafe(32)
        refresh_secret = secrets.token_urlsafe(32)
        access_token = token_id + "." + access_secret
        new_refresh = token_id + "." + refresh_secret
        access_expires = _stamp(moment + timedelta(seconds=MCP_OAUTH_ACCESS_SECONDS))
        refresh_expires = _stamp(moment + timedelta(seconds=MCP_OAUTH_REFRESH_SECONDS))
        rotated = await self._first(
            "UPDATE padiem_mcp_tokens SET token_sha256=?,refresh_token_sha256=?,expires_at=?,"
            "refresh_expires_at=?,last_used_at=? WHERE id=? AND client_id=? AND kind='oauth' "
            "AND refresh_token_sha256=? AND revoked_at IS NULL AND refresh_expires_at>? RETURNING id",
            hashlib.sha256(access_token.encode()).hexdigest(),
            hashlib.sha256(new_refresh.encode()).hexdigest(), access_expires,
            refresh_expires, stamp, token_id, client_id, row["refresh_token_sha256"], stamp)
        if rotated is None:
            return None
        return {"access_token": access_token, "refresh_token": new_refresh,
                "token_type": "Bearer", "expires_in": MCP_OAUTH_ACCESS_SECONDS,
                "scope": row.get("scope"), "resource": row.get("resource")}

    async def revoke_oauth_token(self, *, token: str, client_id: str, now=None) -> bool:
        split = self._split_oauth_token(token)
        if split is None or not isinstance(client_id, str) or not _CLIENT.fullmatch(client_id):
            return False
        token_id, _ = split
        row = await self._first(
            "SELECT id,token_sha256,refresh_token_sha256 FROM padiem_mcp_tokens "
            "WHERE id=? AND client_id=? AND kind='oauth'", token_id, client_id)
        if row is None:
            return False
        digest = hashlib.sha256(token.encode()).hexdigest()
        matches = (isinstance(row.get("token_sha256"), str)
                   and hmac.compare_digest(row["token_sha256"], digest)) or (
                   isinstance(row.get("refresh_token_sha256"), str)
                   and hmac.compare_digest(row["refresh_token_sha256"], digest))
        if not matches:
            return False
        await self._run("UPDATE padiem_mcp_tokens SET revoked_at=COALESCE(revoked_at,?) WHERE id=?",
                        _stamp(now), token_id)
        return True

    async def create_approval(self, *, identity: dict, tool_name: str, arguments: dict, now=None) -> dict:
        owner = _owner(identity["user_id"])
        moment = now or datetime.now(timezone.utc)
        digest = mcp_request_digest(tool_name, arguments)
        token = await self._first("SELECT id,name FROM padiem_mcp_tokens WHERE id=? AND user_id=? AND device_id=? AND revoked_at IS NULL",
                                  identity["token_id"], owner, identity["device_id"])
        if not token:
            raise McpGatewayStoreError("Credential is unavailable")
        same = (owner, token["id"], identity["device_id"], tool_name, digest, _stamp(moment))
        # #10306: asking again for the very same work, still unanswered, is the same question. A second row
        # would keep the member's notice up after the answer and let one work be approved twice.
        await self._run("INSERT INTO padiem_mcp_approvals (id,user_id,token_id,device_id,tool_name,arguments_json,request_digest,status,created_at,expires_at) "
                        "SELECT ?,?,?,?,?,?,?,'pending',?,? WHERE NOT EXISTS (" + _WAITING_SAME_WORK + ")",
                        "mcpa_" + uuid4().hex, owner, token["id"], identity["device_id"], tool_name,
                        json.dumps(arguments, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False), digest,
                        _stamp(moment), _stamp(moment + MAX_APPROVAL_WINDOW), *same)
        waiting = await self._first(_WAITING_SAME_WORK + " ORDER BY created_at,id LIMIT 1", *same)
        return await self.get_approval(user_id=owner, approval_id=waiting["id"])

    async def get_approval(self, *, user_id: str, approval_id: str) -> dict | None:
        if not isinstance(approval_id, str) or not _APPROVAL.fullmatch(approval_id):
            return None
        row = await self._first("SELECT a.*,t.name AS token_name FROM padiem_mcp_approvals a JOIN padiem_mcp_tokens t ON t.id=a.token_id WHERE a.id=? AND a.user_id=?",
                                approval_id, _owner(user_id))
        return _public_approval(row) if row else None

    async def get_approval_state(self, *, user_id: str, approval_id: str, now=None) -> dict | None:
        """Owner-scoped read with the state the screen needs to explain."""
        approval = await self.get_approval(user_id=user_id, approval_id=approval_id)
        if approval is None:
            return None
        if str(approval.get("expires_at") or "") <= _stamp(now):
            return {**approval, "state": "expired"}
        status = approval.get("status")
        connection = await self._first(
            "SELECT revoked_at FROM padiem_mcp_tokens WHERE id=? AND user_id=?", approval["token_id"], _owner(user_id))
        if status in ("denied", "consumed") or connection is None or connection["revoked_at"] is not None:
            # A disconnected AI can no longer use the answer, so there is nothing left to decide.
            return {**approval, "state": "finished"}
        return {**approval, "state": status if status in ("pending", "approved") else "finished"}

    async def list_approvals(self, *, user_id: str, now=None) -> list[dict]:
        rows = await self._all("SELECT a.*,t.name AS token_name FROM padiem_mcp_approvals a JOIN padiem_mcp_tokens t ON t.id=a.token_id "
                               "WHERE a.user_id=? AND a.status IN ('pending','approved') AND a.expires_at>? AND t.revoked_at IS NULL ORDER BY a.created_at,a.id",
                               _owner(user_id), _stamp(now))
        return [_public_approval(row) for row in rows]

    async def decide_approval(self, *, user_id: str, approval_id: str, request_digest: str, decision: str, now=None) -> dict | None:
        owner = _owner(user_id)
        if not isinstance(decision, str) or decision not in {"approve", "deny"} or not isinstance(request_digest, str) or not _DIGEST.fullmatch(request_digest):
            raise McpGatewayStoreError("Invalid decision")
        if not isinstance(approval_id, str) or not _APPROVAL.fullmatch(approval_id):
            return None
        # RETURNING makes this owner decision atomic under concurrent requests.
        row = await self._first("UPDATE padiem_mcp_approvals SET status=?,decided_at=? WHERE id=? AND user_id=? "
                                "AND request_digest=? AND status='pending' AND expires_at>? AND EXISTS "
                                "(SELECT 1 FROM padiem_mcp_tokens t WHERE t.id=padiem_mcp_approvals.token_id AND t.revoked_at IS NULL) RETURNING id",
                                "approved" if decision == "approve" else "denied", _stamp(now), approval_id, owner, request_digest, _stamp(now))
        return await self.get_approval(user_id=owner, approval_id=approval_id) if row else None

    async def consume_approval(self, *, identity: dict, approval_id: str, tool_name: str, arguments: dict, now=None) -> dict | None:
        """One exact retry; a lost response cannot replay the approved action."""
        if not isinstance(approval_id, str) or not _APPROVAL.fullmatch(approval_id):
            return None
        digest = mcp_request_digest(tool_name, arguments)
        row = await self._first("UPDATE padiem_mcp_approvals SET status='consumed',consumed_at=? WHERE id=? AND user_id=? "
                                "AND token_id=? AND device_id=? AND tool_name=? AND request_digest=? AND status='approved' AND expires_at>? "
                                "AND EXISTS (SELECT 1 FROM padiem_mcp_tokens t WHERE t.id=padiem_mcp_approvals.token_id AND t.revoked_at IS NULL) RETURNING id,request_digest",
                                _stamp(now), approval_id, _owner(identity["user_id"]), identity["token_id"], identity["device_id"], tool_name, digest, _stamp(now))
        return {"approval_id": row["id"], "request_digest": row["request_digest"]} if row else None

    async def consume_matching_approval(self, *, identity: dict, tool_name: str, arguments: dict, now=None) -> dict | None:
        """Ordinary MCP clients can retry the exact call without private metadata.

        Lookup alone does not authorize execution. The same owner/token/device
        and exact material are rechecked by the atomic one-use claim below.
        Missing, expired and already-consumed receipts all return no approval.
        """
        digest = mcp_request_digest(tool_name, arguments)
        row = await self._first(
            "SELECT id FROM padiem_mcp_approvals WHERE user_id=? AND token_id=? "
            "AND device_id=? AND tool_name=? AND request_digest=? AND status='approved' "
            "AND expires_at>? ORDER BY created_at,id LIMIT 1",
            _owner(identity["user_id"]), identity["token_id"], identity["device_id"],
            tool_name, digest, _stamp(now),
        )
        if row is None:
            return None
        return await self.consume_approval(identity=identity, approval_id=row["id"],
                                           tool_name=tool_name, arguments=arguments, now=now)

    async def audit(self, *, identity: dict, tool_name: str, arguments: dict, status: str,
                    approval_id: str | None = None, now=None,
                    exit_code: int | None = None, duration_ms: int | None = None,
                    output_bytes: int | None = None,
                    output_truncated: bool | None = None,
                    job_receipt_id: str | None = None,
                    command_bytes: int | None = None,
                    created_dirs_count: int | None = None) -> str:
        """Record metadata, never credential material or file contents/results."""
        if not isinstance(status, str) or not re.fullmatch(r"[a-z_]{1,64}", status):
            raise McpGatewayStoreError("Invalid audit status")
        if exit_code is not None and (
                not isinstance(exit_code, int) or isinstance(exit_code, bool)):
            raise McpGatewayStoreError("Invalid audit metadata")
        for value in (duration_ms, output_bytes, command_bytes, created_dirs_count):
            if value is not None and (
                    not isinstance(value, int) or isinstance(value, bool) or value < 0):
                raise McpGatewayStoreError("Invalid audit metadata")
        if output_truncated is not None and not isinstance(output_truncated, bool):
            raise McpGatewayStoreError("Invalid audit metadata")
        if job_receipt_id is not None and (
                not isinstance(job_receipt_id, str) or not _JOB_RECEIPT.fullmatch(job_receipt_id)
                or tool_name not in _JOB_RECEIPT_TOOLS):
            raise McpGatewayStoreError("Invalid job receipt")
        receipt_sha256 = (hashlib.sha256(job_receipt_id.encode("ascii")).hexdigest()
                          if job_receipt_id is not None else None)
        event_id = "mcpe_" + uuid4().hex
        columns = ("id,user_id,token_id,device_id,tool_name,request_digest,status,"
                   "approval_id,created_at,exit_code,duration_ms,output_bytes,"
                   "output_truncated,job_receipt_sha256")
        values = (
            event_id, _owner(identity["user_id"]), identity["token_id"],
            identity["device_id"], tool_name,
            mcp_request_digest(tool_name, arguments), status, approval_id,
            _stamp(now), exit_code, duration_ms, output_bytes,
            None if output_truncated is None else int(output_truncated),
            receipt_sha256,
        )
        insert = "INSERT INTO padiem_mcp_audit (" + columns
        placeholders = "?,?,?,?,?,?,?,?,?,?,?,?,?,?"
        # Migrations 103 and 158 add optional columns. An older database (the
        # queue schema stops at 102) still keeps the audit record; a missing
        # column must never block PC execution. Try the richest shape first.
        optional = [(name, value) for name, value in (
            ("command_bytes", command_bytes),
            ("created_dirs_count", created_dirs_count),
        ) if value is not None]
        while True:
            try:
                await self._run(
                    insert + "".join("," + name for name, _ in optional)
                    + ") VALUES (" + placeholders + ",?" * len(optional) + ")",
                    *values, *(value for _, value in optional),
                )
                break
            except Exception as exc:
                text = str(exc).lower()
                missing = next((name for name, _ in optional if name in text), None)
                if missing is None and optional and (
                        "no such column" in text or "has no column named" in text):
                    missing = optional[-1][0]
                if missing is not None:
                    optional = [(name, value) for name, value in optional
                                if name != missing]
                    continue
                raise
        return event_id

    async def owns_job_receipt(self, *, identity: dict, job_id: str) -> bool:
        return await self.job_receipt_tool(identity=identity, job_id=job_id) is not None

    async def job_receipt_tool(self, *, identity: dict, job_id: str) -> str | None:
        """Read the starting tool for this exact token, account, device and dispatch.

        Only the receipt hash is retained in the MCP database. The canonical
        Claw dispatch remains the source of job state, run, PC and output.
        """
        if (not isinstance(identity, dict) or not isinstance(job_id, str)
                or not _JOB_RECEIPT.fullmatch(job_id)
                or not isinstance(identity.get("token_id"), str)
                or not _TOKEN.fullmatch(identity["token_id"])
                or not is_pc_device_id(identity.get("device_id"))):
            return None
        try:
            owner = _owner(identity.get("user_id"))
        except McpGatewayStoreError:
            return None
        digest = hashlib.sha256(job_id.encode("ascii")).hexdigest()
        row = await self._first(
            "SELECT a.tool_name FROM padiem_mcp_audit a JOIN padiem_mcp_tokens t "
            "ON t.id=a.token_id AND t.user_id=a.user_id "
            "WHERE a.user_id=? AND a.token_id=? AND a.device_id=? "
            "AND a.job_receipt_sha256=? AND a.tool_name IN "
            f"({','.join('?' for _ in _JOB_START_TOOLS)}) "
            "AND t.revoked_at IS NULL LIMIT 1",
            owner, identity["token_id"], identity["device_id"], digest, *_JOB_START_TOOLS,
        )
        return row["tool_name"] if isinstance(row, dict) and row.get("tool_name") in _JOB_START_TOOLS else None

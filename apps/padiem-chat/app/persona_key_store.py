"""#9377: AI 고객 전용 로그인 키 저장소와 발급 함수.

일반 API 키가 아니다. 키 하나로 그 AI 고객 계정의 보통 세션만 얻는다. 서버에는 SHA-256
해시만 저장하고, 원본은 발급 때 한 번 돌려줄 뿐 어디에도 남기지 않는다.
관리자 화면 라우트와 운영 명령줄 도구가 같은 `issue_persona_key` 를 쓴다.
"""
from __future__ import annotations

import hashlib
import inspect
import re
import secrets
from datetime import datetime, timezone
from typing import Any

from .d1_rows import rows_from_result
from .history_ids import _user_id

# #9555 0단계: 키 차수는 온전한 관리자(ADMIN·SUPER_ADMIN)에게만 닫혀 있다. 저장된
# 보기 전용 관리자는 키 로그인·발급·세션 유지를 그대로 쓴다(디자인 작업용 계정이
# 이 역할로 키 로그인해 관리자 화면에 들어온다). 이 조각을 쓰는 모든 질의가 하나의
# 뜻을 공유한다: 역할 행이 있어도 온전한 관리자 역할이 아니면 막지 않는다.
_NO_POWER_ROLE = ("NOT EXISTS (SELECT 1 FROM platform_admin_roles a "
                  "WHERE a.user_id={ref} AND a.role IN ('ADMIN', 'SUPER_ADMIN'))")

KEY_RE = re.compile(r"pak_[A-Za-z0-9_-]{43}\Z")
KEY_ID_RE = re.compile(r"pkey_[0-9a-f]{32}\Z")
ACCOUNT_RE = re.compile(r"usr_[0-9a-f]{32}\Z")
KEY_PREFIX_CHARS = 8  # tier-limit-keep: 1 #9377 public key prefix; never disclose the full credential.


class PersonaKeyError(Exception):
    def __init__(self, code: str, status: int = 400):
        super().__init__(code)
        self.code = code
        self.status = status


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode("ascii")).hexdigest()


def new_key() -> str:
    return "pak_" + secrets.token_urlsafe(32)


def public_row(row: dict) -> dict:
    return {
        "id": row["id"], "account_id": row["user_id"],
        "account_name": row.get("display_name") or "",
        "label": row.get("label") or "", "key_prefix": row.get("key_prefix"),
        "created_at": row["created_at"], "last_used_at": row.get("last_used_at"),
        "revoked": bool(row.get("revoked_at")), "revoked_at": row.get("revoked_at"),
    }


_SELECT = ("SELECT k.id, k.user_id, k.created_at, k.last_used_at, k.revoked_at,"
           " m.label, m.key_prefix, u.display_name, u.ai_tester,"
           " u.auth_provider, u.provider_subject, c.username AS password_username"
           " FROM persona_keys k"
           " LEFT JOIN persona_key_metadata m ON m.key_id = k.id"
           " LEFT JOIN users u ON u.id = k.user_id"
           " LEFT JOIN password_credentials c ON c.user_id = k.user_id")


class PersonaKeyStore:
    def __init__(self, db: Any):
        if db is None or not callable(getattr(db, "prepare", None)):
            raise ValueError("persona key binding missing")
        self._db = db

    async def _rows(self, sql: str, *values):
        result = await self._db.prepare(sql).bind(*values).run()
        return [dict(row.to_py() if callable(getattr(row, "to_py", None)) else row)
                for row in rows_from_result(result)]

    async def is_ai_customer(self, user_id: str) -> bool:
        rows = await self._rows(
            "SELECT ai_tester FROM users WHERE id=? AND "
            + _NO_POWER_ROLE.format(ref="users.id"), user_id)
        return bool(rows) and rows[0].get("ai_tester") == 1

    async def account_exists(self, user_id: str) -> bool:
        return bool(await self._rows("SELECT 1 FROM users WHERE id=?", user_id))

    async def set_ai_tester(self, user_id: str) -> bool:
        """Set the marker once; return whether this call changed the account."""
        result = await self._db.prepare(
            "UPDATE users SET ai_tester=1 WHERE id=? AND COALESCE(ai_tester,0)<>1"
        ).bind(user_id).run()
        meta = result.get("meta", {}) if isinstance(result, dict) else getattr(result, "meta", {})
        return bool(meta.get("changes", 0))

    async def is_canonical_google_account(self, user_id: str) -> bool:
        """#9475 후속: 이메일이 이미 서버가 확인한 구글 정준 행인지.

        확정 계약은 비밀번호 자격 시대(credential_epoch·지문)를 묶는다. 구글
        정준 행(주제 해시가 곧 id)은 로그인 때 구글이 이메일을 확인했으므로
        그 계약을 요구할 수 없다. 이메일 가입(비밀번호) 행과 주제를 증명하지
        못하는 공용 로그인 행은 여전히 확정을 요구한다 — 요구를 건너뛰는 예외는
        이 한 경우뿐이다.
        """
        rows = await self._rows(
            "SELECT auth_provider, provider_subject FROM users WHERE id=?", user_id)
        if not rows:
            return False
        if rows[0].get("auth_provider") != "google":
            return False
        subject = rows[0].get("provider_subject")
        if not isinstance(subject, str) or not subject or subject.startswith("password:"):
            return False
        return _user_id(subject) == user_id

    async def has_key_for_ai_customer(self, user_id: str) -> bool:
        """Whether persona access applies, including accounts with only revoked keys."""
        rows = await self._rows(
            "SELECT 1 FROM users u JOIN persona_keys k ON k.user_id=u.id "
            "WHERE u.id=? AND u.ai_tester=1 AND " + _NO_POWER_ROLE.format(ref="u.id")
            + " LIMIT 1", user_id)
        return bool(rows)

    async def live_persona_key_identity(self, user_id: str) -> dict | None:
        """The password identity behind a current key, only for a non-admin AI customer."""
        rows = await self._rows(
            "SELECT u.id, u.email, c.created_at AS credential_epoch FROM users u "
            "LEFT JOIN password_credentials c ON c.user_id=u.id "
            "WHERE u.id=? AND u.ai_tester=1 AND " + _NO_POWER_ROLE.format(ref="u.id") + " AND EXISTS "
            "(SELECT 1 FROM persona_keys k WHERE k.user_id=u.id AND k.revoked_at IS NULL) "
            "LIMIT 1", user_id)
        return rows[0] if rows else None

    async def create(self, user_id: str, key: str, created_by: str, label: str = "") -> dict:
        key_id = "pkey_" + secrets.token_hex(16)
        await self._db.batch([
            self._db.prepare(
                "INSERT INTO persona_keys (id, user_id, key_hash, created_by, created_at)"
                " VALUES (?,?,?,?,?)").bind(key_id, user_id, hash_key(key), created_by, _now()),
            self._db.prepare(
                "INSERT INTO persona_key_metadata (key_id, label, key_prefix) VALUES (?,?,?)"
            ).bind(key_id, label, key[:KEY_PREFIX_CHARS]),
        ])
        return await self.get(key_id)

    async def get(self, key_id: str) -> dict | None:
        rows = await self._rows(_SELECT + " WHERE k.id=?", key_id)
        return rows[0] if rows else None

    async def find_live_by_key(self, key: str) -> dict | None:
        """The live key row for this raw key, only while the account is still an AI customer."""
        rows = await self._rows(
            _SELECT + " WHERE k.key_hash=? AND k.revoked_at IS NULL AND "
        + _NO_POWER_ROLE.format(ref="k.user_id"), hash_key(key))
        if not rows or rows[0].get("ai_tester") != 1:
            return None
        return rows[0]

    async def is_revoked(self, key_id: str) -> bool:
        rows = await self._rows(
            _SELECT + " WHERE k.id=? AND " + _NO_POWER_ROLE.format(ref="k.user_id"), key_id)
        return not rows or rows[0].get("ai_tester") != 1 or bool(rows[0].get("revoked_at"))

    async def touch(self, key_id: str) -> None:
        await self._db.prepare("UPDATE persona_keys SET last_used_at=? WHERE id=?").bind(
            _now(), key_id).run()

    async def revoke(self, key_id: str) -> dict | None:
        await self._db.prepare(
            "UPDATE persona_keys SET revoked_at=? WHERE id=? AND revoked_at IS NULL").bind(
            _now(), key_id).run()
        return await self.get(key_id)

    async def list_all(self) -> list[dict]:
        return await self._rows(_SELECT + " ORDER BY k.created_at DESC, k.id DESC")


async def account_is_admin(authority: Any, account_id: str) -> bool:
    """Reuse the host-verified legacy/central administrator authority."""
    verify = getattr(authority, "is_global_model_admin", None)
    if not callable(verify):
        return False
    value = verify(user_id=account_id)
    return (await value if inspect.isawaitable(value) else value) is True


async def issue_persona_key(store: PersonaKeyStore, audit: Any, *, account_id: Any,
                            actor: str, label: Any = "", admin_authority: Any = None) -> tuple[dict, str]:
    """Issue one key for an AI customer account. Returns (public row, raw key)."""
    if (not isinstance(account_id, str) or ACCOUNT_RE.fullmatch(account_id) is None
            or not await store.is_ai_customer(account_id)
            or await account_is_admin(admin_authority, account_id)):
        raise PersonaKeyError("persona_key_account_not_ai_customer")
    if not isinstance(label, str) or re.search(r"pak_[A-Za-z0-9_-]{43}", label):
        raise PersonaKeyError("persona_key_invalid_label")
    key = new_key()
    row = await store.create(account_id, key, actor, label)
    if audit is not None:
        await audit.append(actor_user_id=actor, action="persona_key_issue",
                           target_type="persona_key", target_id=row["id"],
                           detail={"account_id": account_id})
    return public_row(row), key


async def mark_ai_customer(store: PersonaKeyStore, audit: Any, *, account_id: Any,
                           actor: str, admin_authority: Any = None) -> str:
    """Mark a validated existing non-admin account; report marked/already_marked."""
    if not isinstance(account_id, str) or ACCOUNT_RE.fullmatch(account_id) is None:
        raise PersonaKeyError("ai_customer_account_invalid")
    if not await store.account_exists(account_id):
        raise PersonaKeyError("ai_customer_account_not_found", 404)
    if await account_is_admin(admin_authority, account_id):
        raise PersonaKeyError("ai_customer_admin_refused", 403)
    if await store.is_ai_customer(account_id):
        return "already_marked"
    if not await store.set_ai_tester(account_id):
        # A concurrent marker is an idempotent success; disappearance is not.
        if not await store.account_exists(account_id):
            raise PersonaKeyError("ai_customer_account_not_found", 404)
        return "already_marked"
    if audit is not None:
        await audit.append(actor_user_id=actor, action="ai_customer_mark",
                           target_type="user", target_id=account_id,
                           detail={"account_id": account_id})
    return "marked"

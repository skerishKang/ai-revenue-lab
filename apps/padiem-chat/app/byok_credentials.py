"""PADIEM Custom (BYOK) owner-scoped provider credential store.

A customer-owned provider key is sealed with AES-GCM before D1 storage and is
looked up only by the server-side direct execution path. No response, log or
browser contract carries the raw key. Ownership is the canonical session
``user_id``; this module never mints a second account or login authority.

A credential is bound to the canonical owner, the provider id and the
effective endpoint. Custom endpoints use an endpoint-bound AAD so a tampered
D1 row cannot redirect a sealed key to another host; pre-endpoint rows remain
readable through the legacy AAD and are re-sealed on the next read.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from padiem_control_plane.cloudflare_aes_gcm import CloudflareAesGcmPort

from .model_request_tier import current_model_limits
from .byok_endpoint import CustomEndpointError, normalize_custom_endpoint
from .swallowed_failure_log import log_swallowed_failure_named
from .trash_cursor import trash_after_sql, trash_page

BYOK_MASK_VISIBLE_CHARS = 4  # tier-limit-keep: 1 보안 — 화면 가림 글자 수, 사용량 한도 아님
MIN_CUSTOM_KEY_CHARS = 16
MAX_CUSTOM_KEY_CHARS = 512

# The dedicated key purpose never shares a derived key with the session-cookie
# secret. v1 is retained for decryption only so pre-separation rows stay
# readable until their next read re-seals them under v2.
CUSTOM_KEY_PURPOSE = b"padiem-chat-custom-provider-key-aes-gcm-v2"
LEGACY_CUSTOM_KEY_PURPOSE = b"padiem-chat-custom-provider-key-aes-gcm-v1"
MIN_KEY_SECRET_CHARS = 32

_MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]*$")


def mask_custom_key(first4: str | None, last4: str | None) -> str:
    """#9346: the browser never needs more than the edge characters."""
    if not last4:
        return ""
    return f"{first4}…{last4}" if first4 else f"…{last4}"


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def credential_trash_expired(deleted_at: str | None, *, now: datetime | None = None) -> bool:
    """#9911 keys: same 30-day window as project files and conversations."""
    if not deleted_at:
        return False
    try:
        deleted = datetime.fromisoformat(str(deleted_at).replace("Z", "+00:00"))
    except ValueError:
        return True
    if deleted.tzinfo is None:
        deleted = deleted.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    from .conversation_purge import DEFAULT_RETENTION_DAYS

    return deleted < current - timedelta(days=DEFAULT_RETENTION_DAYS)


class CustomProviderSelectionError(ValueError):
    """The explicit provider/model pair is not a supported PADIEM Custom route."""


class CustomCredentialDecryptionError(RuntimeError):
    """Stored ciphertext is unreadable with every configured key.

    The message is fixed and never carries key material, plaintext or the
    stored envelope.
    """


class CustomEndpointStorageUnavailable(RuntimeError):
    """The additive endpoint column has not been applied to this database."""


def _derive_key(secret: str, purpose: bytes) -> bytes:
    return hmac.digest(secret.encode("utf-8"), purpose, "sha256")


def _strong_secret(value: Any, *, name: str) -> str:
    if not isinstance(value, str) or len(value) < MIN_KEY_SECRET_CHARS:
        raise ValueError(f"{name} must be at least {MIN_KEY_SECRET_CHARS} characters")
    return value


@dataclass(frozen=True, slots=True)
class CustomProvider:
    provider_id: str
    display_name: str
    base_origin: str
    wire: str
    auth: str
    models: tuple[str, ...] = ()
    models_path: str | None = None
    allowed_models: tuple[str, ...] | None = None
    extra_headers: tuple[tuple[str, str], ...] = ()
    stream_by_default: bool = True

    @property
    def model_id(self) -> str:
        """First registry model, kept for the original OpenCode Go contract."""
        return self.models[0] if self.models else ""

    def accepts_model(self, model_id: str) -> bool:
        if self.allowed_models is None:
            return True
        return model_id in self.allowed_models

    def upstream_model(self, model_id: str) -> str:
        """Map the public model id to the vendor wire id."""
        prefix = self.provider_id + "/"
        if model_id.startswith(prefix) and model_id[len(prefix):]:
            candidate = model_id[len(prefix):]
            if self.allowed_models is None or model_id in self.allowed_models:
                return candidate
        return model_id


@dataclass(frozen=True, slots=True)
class ResolvedCustomSelection:
    provider: CustomProvider
    model_id: str
    upstream_model: str


# Official provider base URLs and wire contracts. Model catalogs are fetched
# from each provider at runtime where the provider exposes a list endpoint;
# only the pre-existing OpenCode Go model stays a fixed registry entry.
CUSTOM_PROVIDERS: dict[str, CustomProvider] = {
    "opencode-go": CustomProvider(
        provider_id="opencode-go",
        display_name="Padiem Custom",
        base_origin="https://opencode.ai/inference/go/v1",
        wire="openai-chat",
        auth="bearer",
        models=("opencode-go/beam-free",),
        allowed_models=("opencode-go/beam-free",),
        stream_by_default=False,
    ),
    "deepseek": CustomProvider(provider_id="deepseek", display_name="DeepSeek",
        base_origin="https://api.deepseek.com", wire="openai-chat", auth="bearer",
        models=('deepseek-flash',), models_path='models'),
    "groq": CustomProvider(provider_id="groq", display_name="Groq",
        base_origin="https://api.groq.com/openai/v1", wire="openai-chat", auth="bearer",
        models=('llama-3.1-8b-instant',), models_path='models'),
    "xai": CustomProvider(provider_id="xai", display_name="xAI",
        base_origin="https://api.x.ai/v1", wire="openai-chat", auth="bearer",
        models=('grok-4-1-fast-non-reasoning',), models_path='models'),
    "perplexity": CustomProvider(provider_id="perplexity", display_name="Perplexity",
        base_origin="https://api.perplexity.ai", wire="openai-chat", auth="bearer",
        models=('sonar',), models_path=None),
    "huggingface": CustomProvider(provider_id="huggingface", display_name="Hugging Face",
        base_origin="https://router.huggingface.co/v1", wire="openai-chat", auth="bearer",
        models=('Qwen/Qwen3-8B',), models_path='models'),
    "openai": CustomProvider(
        provider_id="openai",
        display_name="OpenAI",
        base_origin="https://api.openai.com/v1",
        wire="openai-chat",
        auth="bearer",
        models_path="models",
    ),
    "openrouter": CustomProvider(
        provider_id="openrouter",
        display_name="OpenRouter",
        base_origin="https://openrouter.ai/api/v1",
        wire="openai-chat",
        auth="bearer",
        models_path="models",
        extra_headers=(("X-Title", "PADIEM Chat"),),
    ),
    "anthropic": CustomProvider(
        provider_id="anthropic",
        display_name="Anthropic",
        base_origin="https://api.anthropic.com/v1",
        wire="anthropic-messages",
        auth="anthropic",
        models_path="models",
    ),
    "gemini": CustomProvider(
        provider_id="gemini",
        display_name="Google Gemini",
        base_origin="https://generativelanguage.googleapis.com/v1beta",
        wire="google-generate-content",
        auth="google",
        models_path="models",
    ),
}

DEFAULT_CUSTOM_PROVIDER = "opencode-go"


def validate_custom_model_id(value: Any) -> str:
    if not isinstance(value, str):
        raise CustomProviderSelectionError(
            "PADIEM Custom 모델 ID 형식이 올바르지 않습니다."
        )
    model = value.strip()
    limit = current_model_limits.get().custom_model_chars
    if (limit is not None and len(model) > limit) or not _MODEL_ID.fullmatch(model):
        raise CustomProviderSelectionError(
            "PADIEM Custom 모델 ID 형식이 올바르지 않습니다."
        )
    return model


def resolve_custom_selection(provider_id: str, model_id: str) -> ResolvedCustomSelection:
    if not isinstance(provider_id, str) or not isinstance(model_id, str):
        raise CustomProviderSelectionError("지원하지 않는 PADIEM Custom 공급사/모델입니다.")
    spec = CUSTOM_PROVIDERS.get(provider_id.strip())
    if spec is None:
        raise CustomProviderSelectionError("지원하지 않는 PADIEM Custom 공급사입니다.")
    model = validate_custom_model_id(model_id)
    if not spec.accepts_model(model):
        raise CustomProviderSelectionError("지원하지 않는 PADIEM Custom 모델입니다.")
    return ResolvedCustomSelection(
        provider=spec,
        model_id=model,
        upstream_model=spec.upstream_model(model),
    )


def validate_custom_api_key(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("PADIEM Custom API 키 형식이 올바르지 않습니다.")
    key = value.strip()
    if not MIN_CUSTOM_KEY_CHARS <= len(key) <= MAX_CUSTOM_KEY_CHARS:
        raise ValueError("PADIEM Custom API 키 길이가 올바르지 않습니다.")
    if any(ord(ch) < 33 or ord(ch) > 126 for ch in key):
        raise ValueError("PADIEM Custom API 키에 허용되지 않는 문자가 있습니다.")
    return key


def _row(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if isinstance(value, dict):
        return value
    if hasattr(value, "to_py"):
        candidate = value.to_py()
        return candidate if isinstance(candidate, dict) else None
    return dict(value) if hasattr(value, "items") else None


class D1CustomProviderCredentialStore:
    def __init__(
        self,
        db: Any,
        *,
        key_secret: str,
        session_secret: str | None = None,
        cipher: Any | None = None,
        previous_key_secrets: tuple[str, ...] | list[str] = (),
        legacy_session_secrets: tuple[str, ...] | list[str] = (),
    ):
        """Seal customer keys under a dedicated encryption secret.

        ``key_secret`` is mandatory and only its purpose-separated derivation is
        retained. ``session_secret`` and ``legacy_session_secrets`` are accepted
        solely to decrypt v1 rows written before the separation; successful
        reads are re-sealed under the current dedicated key. Raw secrets are
        never stored on the instance.
        """
        if db is None:
            raise ValueError("Trusted D1 required")
        current = _strong_secret(key_secret, name="custom key secret")

        keys: list[bytes] = [_derive_key(current, CUSTOM_KEY_PURPOSE)]
        for secret in previous_key_secrets or ():
            keys.append(
                _derive_key(
                    _strong_secret(secret, name="previous custom key secret"),
                    CUSTOM_KEY_PURPOSE,
                )
            )
        # The active session secret is the most recent legacy source, so it is
        # tried first; explicit history follows.
        legacy = list(legacy_session_secrets or ())
        if session_secret is not None:
            legacy.insert(
                0, _strong_secret(session_secret, name="session secret")
            )
        for secret in legacy:
            keys.append(
                _derive_key(
                    _strong_secret(secret, name="legacy session secret"),
                    LEGACY_CUSTOM_KEY_PURPOSE,
                )
            )

        unique: list[bytes] = []
        for key in keys:
            if key not in unique:
                unique.append(key)
        self.db = db
        self.key = unique[0]
        self._decryption_keys = tuple(unique)
        self.cipher = cipher if cipher is not None else CloudflareAesGcmPort()
        self._endpoint_column: bool | None = None
        self._first4_column: bool | None = None
        self._trash_columns: bool | None = None

    @staticmethod
    def _legacy_aad(user_id: str, provider_id: str) -> bytes:
        return f"padiem-custom:{user_id}:{provider_id}".encode("utf-8")

    @staticmethod
    def _endpoint_aad(user_id: str, provider_id: str, endpoint: str) -> bytes:
        return (
            f"padiem-custom:v3:{user_id}:{provider_id}:{endpoint}".encode("utf-8")
        )

    @classmethod
    def _aad(
        cls, user_id: str, provider_id: str, endpoint: str, default_endpoint: str
    ) -> bytes:
        if endpoint == default_endpoint:
            return cls._legacy_aad(user_id, provider_id)
        return cls._endpoint_aad(user_id, provider_id, endpoint)

    async def _has_endpoint_column(self) -> bool:
        if self._endpoint_column is None:
            try:
                rows = await self.db.prepare(
                    "PRAGMA table_info(chat_custom_provider_credentials)"
                ).all()
                self._endpoint_column = any(
                    (_row(row) or {}).get("name") == "endpoint" for row in rows or []
                )
            except Exception:
                self._endpoint_column = False
        return self._endpoint_column

    async def _has_first4_column(self) -> bool:
        # #9346: additive masked-hint column, discovered like the endpoint one
        # so a database that has not taken migration 161 still reads/writes.
        if self._first4_column is None:
            try:
                rows = await self.db.prepare(
                    "PRAGMA table_info(chat_custom_provider_credentials)"
                ).all()
                self._first4_column = any(
                    (_row(row) or {}).get("name") == "key_first4" for row in rows or []
                )
            except Exception:
                self._first4_column = False
        return self._first4_column

    async def _has_trash_columns(self) -> bool:
        # #9911 keys: discovered like the endpoint/first4 columns so a
        # database that has not taken migration 175 keeps today's hard
        # delete and never reads a column that is not there.
        if self._trash_columns is None:
            try:
                rows = await self.db.prepare(
                    "PRAGMA table_info(chat_custom_provider_credentials)"
                ).all()
                names = {(_row(row) or {}).get("name") for row in rows or []}
                self._trash_columns = {"deleted_at", "purging_at"} <= names
            except Exception:
                self._trash_columns = False
        return self._trash_columns

    async def _first(self, sql: str, *values: Any) -> dict[str, Any] | None:
        return _row(await self.db.prepare(sql).bind(*values).first())

    async def _run(self, sql: str, *values: Any) -> Any:
        return await self.db.prepare(sql).bind(*values).run()

    async def save(
        self,
        *,
        user_id: str,
        provider_id: str,
        api_key: str,
        endpoint: str | None = None,
        now: int | None = None,
    ) -> dict[str, Any]:
        if not isinstance(user_id, str) or not user_id:
            raise ValueError("canonical owner required")
        spec = CUSTOM_PROVIDERS.get(provider_id)
        if spec is None:
            raise ValueError("unsupported custom provider")
        key = validate_custom_api_key(api_key)
        try:
            effective_endpoint = normalize_custom_endpoint(
                endpoint, default_endpoint=spec.base_origin
            )
        except CustomEndpointError:
            raise
        supports_endpoint = await self._has_endpoint_column()
        if effective_endpoint != spec.base_origin and not supports_endpoint:
            raise CustomEndpointStorageUnavailable(
                "custom endpoint storage is not available"
            )
        timestamp = int(time.time() if now is None else now)
        iv = self.cipher.random_bytes(12)
        plaintext = json.dumps(
            {"api_key": key}, separators=(",", ":"), ensure_ascii=True
        ).encode("utf-8")
        aad = self._aad(
            user_id, provider_id, effective_endpoint, spec.base_origin
        )
        ciphertext = await self.cipher.encrypt(
            key=self.key,
            iv=iv,
            plaintext=plaintext,
            additional_data=aad,
        )
        sealed = base64.b64encode(iv + ciphertext).decode("ascii")
        supports_first4 = await self._has_first4_column()
        columns = ["user_id", "provider_id", "key_last4", "sealed_credential"]
        values: list[Any] = [user_id, provider_id, key[-BYOK_MASK_VISIBLE_CHARS:], sealed]
        updates = [
            "key_last4=excluded.key_last4",
            "sealed_credential=excluded.sealed_credential",
        ]
        if supports_first4:
            columns.append("key_first4")
            values.append(key[:BYOK_MASK_VISIBLE_CHARS])
            updates.append("key_first4=excluded.key_first4")
        if supports_endpoint:
            columns.append("endpoint")
            values.append(effective_endpoint)
            updates.append("endpoint=excluded.endpoint")
        if await self._has_trash_columns():
            # A fresh save over a trashed row brings the key back live.
            columns.extend(["deleted_at", "purging_at"])
            values.extend([None, None])
            updates.append("deleted_at=NULL")
            updates.append("purging_at=NULL")
        columns.extend(["created_at", "updated_at"])
        values.extend([timestamp, timestamp])
        updates.append("updated_at=excluded.updated_at")
        placeholders = ",".join("?" for _ in columns)
        await self._run(
            f"INSERT INTO chat_custom_provider_credentials ({','.join(columns)}) "
            f"VALUES({placeholders}) ON CONFLICT(user_id,provider_id) DO UPDATE SET "
            + ",".join(updates),
            *values,
        )
        return {
            "provider": provider_id,
            "key_first4": key[:BYOK_MASK_VISIBLE_CHARS] if supports_first4 else None,
            "key_last4": key[-BYOK_MASK_VISIBLE_CHARS:],
            "key_masked": mask_custom_key(
                key[:BYOK_MASK_VISIBLE_CHARS] if supports_first4 else None,
                key[-BYOK_MASK_VISIBLE_CHARS:],
            ),
            "endpoint": effective_endpoint,
            "endpoint_is_default": effective_endpoint == spec.base_origin,
            "updated_at": timestamp,
        }

    async def credential(
        self, user_id: str, provider_id: str
    ) -> tuple[str, str] | None:
        """Return ``(api_key, effective_endpoint)`` for one owner/provider."""
        if not isinstance(user_id, str) or not user_id:
            return None
        spec = CUSTOM_PROVIDERS.get(provider_id)
        if spec is None:
            return None
        supports_endpoint = await self._has_endpoint_column()
        # #9911 keys: a trashed key is never used, from the moment it moves.
        live_only = " AND deleted_at IS NULL" if await self._has_trash_columns() else ""
        if supports_endpoint:
            row = await self._first(
                "SELECT sealed_credential,endpoint FROM chat_custom_provider_credentials "
                f"WHERE user_id=? AND provider_id=?{live_only}",
                user_id,
                provider_id,
            )
        else:
            row = await self._first(
                "SELECT sealed_credential FROM chat_custom_provider_credentials "
                f"WHERE user_id=? AND provider_id=?{live_only}",
                user_id,
                provider_id,
            )
        if not row:
            return None
        stored_endpoint = row.get("endpoint") if supports_endpoint else None
        try:
            endpoint = normalize_custom_endpoint(
                stored_endpoint, default_endpoint=spec.base_origin
            )
        except CustomEndpointError:
            raise CustomCredentialDecryptionError(
                "PADIEM Custom credential endpoint is invalid"
            ) from None
        api_key = await self._decrypt_and_reseal(
            row["sealed_credential"],
            user_id,
            provider_id,
            endpoint,
            spec.base_origin,
            supports_endpoint,
        )
        return api_key, endpoint

    async def api_key(self, user_id: str, provider_id: str) -> str | None:
        credential = await self.credential(user_id, provider_id)
        return credential[0] if credential else None

    async def _decrypt_and_reseal(
        self,
        sealed: Any,
        user_id: str,
        provider_id: str,
        endpoint: str,
        default_endpoint: str,
        supports_endpoint: bool,
    ) -> str:
        try:
            data = base64.b64decode(str(sealed), validate=True)
        except Exception:
            raise CustomCredentialDecryptionError(
                "PADIEM Custom credential could not be decrypted"
            ) from None
        if len(data) <= 12:
            raise CustomCredentialDecryptionError(
                "PADIEM Custom credential could not be decrypted"
            )

        current_aad = self._aad(user_id, provider_id, endpoint, default_endpoint)

        value: str | None = None
        matched_current = False
        for key in self._decryption_keys:
            try:
                plaintext = await self.cipher.decrypt(
                    key=key,
                    iv=data[:12],
                    ciphertext=data[12:],
                    additional_data=current_aad,
                )
                parsed = json.loads(plaintext.decode("utf-8"))
            except Exception as exc:
                log_swallowed_failure_named(
                    __name__, event="byok_credentials",
                    stage="decrypt_and_reseal", exc=exc)
                continue
            candidate = parsed.get("api_key") if isinstance(parsed, dict) else None
            if isinstance(candidate, str) and candidate:
                value = candidate
                matched_current = key == self.key
                break

        if value is None:
            raise CustomCredentialDecryptionError(
                "PADIEM Custom credential could not be decrypted"
            )

        # A custom-endpoint row is sealed under the endpoint-bound AAD. The
        # default endpoint intentionally uses the legacy AAD so pre-059 rows
        # stay readable, and that is the only AAD ever offered there.
        if not matched_current:
            await self._reseal(
                sealed,
                value,
                user_id,
                provider_id,
                current_aad,
                endpoint if supports_endpoint else None,
            )
        return value

    async def _reseal(
        self,
        previous_sealed: Any,
        api_key: str,
        user_id: str,
        provider_id: str,
        aad: bytes,
        endpoint: str | None,
    ) -> None:
        """Move one row to the current key/AAD without changing its metadata.

        A concurrent explicit save must win, so the update is conditional on
        the envelope that was just decrypted. A failed rewrite leaves the row
        readable through the legacy key ring and is retried on the next read.
        """
        iv = self.cipher.random_bytes(12)
        plaintext = json.dumps(
            {"api_key": api_key}, separators=(",", ":"), ensure_ascii=True
        ).encode("utf-8")
        try:
            ciphertext = await self.cipher.encrypt(
                key=self.key, iv=iv, plaintext=plaintext, additional_data=aad
            )
            sealed = base64.b64encode(iv + ciphertext).decode("ascii")
            if endpoint is None:
                await self._run(
                    """UPDATE chat_custom_provider_credentials
                       SET sealed_credential=?
                       WHERE user_id=? AND provider_id=? AND sealed_credential=?""",
                    sealed,
                    user_id,
                    provider_id,
                    previous_sealed,
                )
            else:
                await self._run(
                    """UPDATE chat_custom_provider_credentials
                       SET sealed_credential=?, endpoint=?
                       WHERE user_id=? AND provider_id=? AND sealed_credential=?""",
                    sealed,
                    endpoint,
                    user_id,
                    provider_id,
                    previous_sealed,
                )
        except Exception as exc:
            # Availability of the recovered key wins; the legacy ring remains
            # usable and the next read retries the migration.
            log_swallowed_failure_named(
                __name__, event="byok_credentials", stage="reseal", exc=exc)
            return

    async def status(self, user_id: str) -> list[dict[str, Any]]:
        if not isinstance(user_id, str) or not user_id:
            return []
        supports_endpoint = await self._has_endpoint_column()
        supports_first4 = await self._has_first4_column()
        columns = "provider_id,key_last4,created_at,updated_at"
        if supports_endpoint:
            columns += ",endpoint"
        if supports_first4:
            columns += ",key_first4"
        live_only = " AND deleted_at IS NULL" if await self._has_trash_columns() else ""
        rows = await self.db.prepare(
            f"SELECT {columns} FROM chat_custom_provider_credentials "
            f"WHERE user_id=?{live_only} ORDER BY provider_id"
        ).bind(user_id).all()
        result = []
        for value in rows or []:
            row = _row(value)
            spec = (
                CUSTOM_PROVIDERS.get(row.get("provider_id"))
                if isinstance(row, dict) else None
            )
            if row is None or spec is None:
                continue
            stored_endpoint = row.get("endpoint") if supports_endpoint else None
            try:
                endpoint = normalize_custom_endpoint(
                    stored_endpoint, default_endpoint=spec.base_origin
                )
            except CustomEndpointError:
                continue
            result.append(
                {
                    "provider": row["provider_id"],
                    "key_first4": (row.get("key_first4") or None)
                    if supports_first4
                    else None,
                    "key_last4": row["key_last4"],
                    "key_masked": mask_custom_key(
                        (row.get("key_first4") or None) if supports_first4 else None,
                        row["key_last4"],
                    ),
                    "endpoint": endpoint,
                    "endpoint_is_default": endpoint == spec.base_origin,
                    "created_at": int(row["created_at"]),
                    "updated_at": int(row["updated_at"]),
                }
            )
        return result

    async def trashed_status(self, user_id: str) -> list[dict[str, Any]]:
        """#9911 keys: masked view of this owner's trashed keys, for restore."""
        if not isinstance(user_id, str) or not user_id:
            return []
        if not await self._has_trash_columns():
            return []
        supports_first4 = await self._has_first4_column()
        columns = "provider_id,key_last4,deleted_at"
        if supports_first4:
            columns += ",key_first4"
        rows = await self.db.prepare(
            f"SELECT {columns} FROM chat_custom_provider_credentials "
            "WHERE user_id=? AND deleted_at IS NOT NULL ORDER BY provider_id"
        ).bind(user_id).all()
        result = []
        for value in rows or []:
            row = _row(value)
            if row is None or row.get("provider_id") not in CUSTOM_PROVIDERS:
                continue
            result.append(
                {
                    "provider": row["provider_id"],
                    "key_first4": (row.get("key_first4") or None)
                    if supports_first4
                    else None,
                    "key_last4": row["key_last4"],
                    "key_masked": mask_custom_key(
                        (row.get("key_first4") or None) if supports_first4 else None,
                        row["key_last4"],
                    ),
                    "deleted_at": row["deleted_at"],
                }
            )
        return result

    async def trashed_status_page(
        self, user_id: str, *, limit: int | None = None, cursor: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Trashed keys newest deletion first, one page at a time.

        An owner holds at most one row per provider, so the provider list is the
        store's own page bound; the cursor is the shared (deleted_at, provider) one.
        """
        if not isinstance(user_id, str) or not user_id:
            return [], None
        if not await self._has_trash_columns():
            return [], None
        everyone = len(CUSTOM_PROVIDERS)
        size = everyone if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 else min(limit, everyone)
        after, values = trash_after_sql(cursor, key="provider_id")
        supports_first4 = await self._has_first4_column()
        columns = "provider_id,key_last4,deleted_at"
        if supports_first4:
            columns += ",key_first4"
        raw = await self.db.prepare(
            f"SELECT {columns} FROM chat_custom_provider_credentials "
            "WHERE user_id=? AND deleted_at IS NOT NULL" + after
            + " ORDER BY deleted_at DESC, provider_id DESC LIMIT ?"
        ).bind(user_id, *values, size + 1).all()
        rows = [row for row in (_row(value) for value in raw or []) if row is not None]
        page, next_cursor = trash_page(rows, size, lambda row: (row["deleted_at"], row["provider_id"]))
        result = []
        for row in page:
            if row.get("provider_id") not in CUSTOM_PROVIDERS:
                continue
            first4 = (row.get("key_first4") or None) if supports_first4 else None
            result.append({
                "provider": row["provider_id"], "key_first4": first4,
                "key_last4": row["key_last4"], "key_masked": mask_custom_key(first4, row["key_last4"]),
                "deleted_at": row["deleted_at"],
            })
        return result, next_cursor

    async def delete(self, user_id: str, provider_id: str) -> bool:
        """Move the owner's key to trash (hard-delete only pre-175)."""
        if not isinstance(user_id, str) or not user_id:
            return False
        if provider_id not in CUSTOM_PROVIDERS:
            return False
        if await self._has_trash_columns():
            await self._run(
                "UPDATE chat_custom_provider_credentials SET deleted_at=? "
                "WHERE user_id=? AND provider_id=? AND deleted_at IS NULL",
                _now_iso(),
                user_id,
                provider_id,
            )
            row = await self._first(
                "SELECT 1 AS present FROM chat_custom_provider_credentials "
                "WHERE user_id=? AND provider_id=? AND deleted_at IS NOT NULL",
                user_id,
                provider_id,
            )
            return row is not None
        await self._run(
            "DELETE FROM chat_custom_provider_credentials WHERE user_id=? AND provider_id=?",
            user_id,
            provider_id,
        )
        row = await self._first(
            "SELECT 1 AS present FROM chat_custom_provider_credentials WHERE user_id=? AND provider_id=?",
            user_id,
            provider_id,
        )
        return row is None

    async def restore(self, user_id: str, provider_id: str) -> bool:
        """Bring one trashed key back, unless purging already claimed it."""
        if not isinstance(user_id, str) or not user_id:
            return False
        if provider_id not in CUSTOM_PROVIDERS:
            return False
        if not await self._has_trash_columns():
            return False
        row = await self._first(
            "SELECT deleted_at,purging_at FROM chat_custom_provider_credentials "
            "WHERE user_id=? AND provider_id=?",
            user_id,
            provider_id,
        )
        if not row or not row.get("deleted_at") or row.get("purging_at"):
            return False
        if credential_trash_expired(row["deleted_at"]):
            return False
        await self._run(
            "UPDATE chat_custom_provider_credentials SET deleted_at=NULL "
            "WHERE user_id=? AND provider_id=? AND deleted_at=? AND purging_at IS NULL",
            user_id,
            provider_id,
            row["deleted_at"],
        )
        restored = await self._first(
            "SELECT 1 AS present FROM chat_custom_provider_credentials "
            "WHERE user_id=? AND provider_id=? AND deleted_at IS NULL",
            user_id,
            provider_id,
        )
        return restored is not None

    async def purge(self, user_id: str, provider_id: str) -> bool:
        """Permanently delete one trashed key behind a purging claim."""
        if not isinstance(user_id, str) or not user_id:
            return False
        if provider_id not in CUSTOM_PROVIDERS:
            return False
        if not await self._has_trash_columns():
            await self._run(
                "DELETE FROM chat_custom_provider_credentials WHERE user_id=? AND provider_id=?",
                user_id,
                provider_id,
            )
            return True
        claimed_at = _now_iso()
        await self._run(
            "UPDATE chat_custom_provider_credentials SET purging_at=? "
            "WHERE user_id=? AND provider_id=? "
            "AND deleted_at IS NOT NULL AND purging_at IS NULL",
            claimed_at,
            user_id,
            provider_id,
        )
        row = await self._first(
            "SELECT purging_at FROM chat_custom_provider_credentials "
            "WHERE user_id=? AND provider_id=?",
            user_id,
            provider_id,
        )
        if not row or row.get("purging_at") != claimed_at:
            return False
        await self._run(
            "DELETE FROM chat_custom_provider_credentials "
            "WHERE user_id=? AND provider_id=? AND purging_at=?",
            user_id,
            provider_id,
            claimed_at,
        )
        gone = await self._first(
            "SELECT 1 AS present FROM chat_custom_provider_credentials "
            "WHERE user_id=? AND provider_id=?",
            user_id,
            provider_id,
        )
        return gone is None

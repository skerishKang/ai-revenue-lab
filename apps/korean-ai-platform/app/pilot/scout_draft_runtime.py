"""#9586 scout_draft wiring: a dedicated app cache/ledger over the formal B14 path.

The registry's free-grade order is the scout route order: the primary model
is tried first, then each fallback in declared order, each once. Provider
credentials resolve through the registry bindings on the formal platform
path, never through scout-only settings. The ledger shares neither the
Chat/Claw call aggregate nor a member-grade quota, and records only the
answering rank number — never a model identity.
"""
from __future__ import annotations

import json
import sqlite3
import threading

from .scout_draft import ScoutModelUnavailable, model_response_text

SCOUT_CLIENT_KEY_ENV = "PADIEM_LOVETREE_SCOUT_CLIENT_KEY"
SCOUT_STORE_PATH_ENV = "PADIEM_LOVETREE_SCOUT_STORE_PATH"
SCOUT_MAX_OUTPUT_TOKENS = 400  # tier-limit-keep: 3 bounded draft response, not a member grade


class SqliteScoutStore:
    """Small dedicated store: the reuse table and the independent call ledger."""

    def __init__(self, path: str):
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._sql_lock = threading.RLock()
        with self.conn:
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS lovetree_scout_cache ("
                "video_id TEXT NOT NULL, tag_catalog_version TEXT NOT NULL, locale TEXT NOT NULL, "
                "draft_json TEXT NOT NULL, PRIMARY KEY (video_id, tag_catalog_version, locale))"
            )
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS lovetree_scout_calls ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, app_id TEXT NOT NULL, "
                "task TEXT NOT NULL, outcome TEXT NOT NULL, elapsed_ms INTEGER NOT NULL, "
                "rank INTEGER, "
                "recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
            )

    async def get(self, key):
        with self._sql_lock:
            row = self.conn.execute(
                "SELECT draft_json FROM lovetree_scout_cache "
                "WHERE video_id=? AND tag_catalog_version=? AND locale=?", key
            ).fetchone()
        return json.loads(row["draft_json"]) if row else None

    async def put(self, key, draft):
        with self._sql_lock:
            self.conn.execute(
                "INSERT INTO lovetree_scout_cache "
                "(video_id,tag_catalog_version,locale,draft_json) VALUES(?,?,?,?) "
                "ON CONFLICT(video_id,tag_catalog_version,locale) DO UPDATE SET "
                "draft_json=excluded.draft_json",
                (*key, json.dumps(draft, ensure_ascii=False, separators=(",", ":"))),
            )
            self.conn.commit()

    async def record(self, *, outcome: str, elapsed_ms: int, rank: int | None = None):
        with self._sql_lock:
            self.conn.execute(
                "INSERT INTO lovetree_scout_calls (app_id,task,outcome,elapsed_ms,rank) "
                "VALUES('lovetree','scout_draft',?,?,?)", (outcome, elapsed_ms, rank)
            )
            self.conn.commit()

    def close(self):
        with self._sql_lock:
            self.conn.close()


class FormalFreeScoutClient:
    """Walk the registry free roster through the formal platform path.

    Each candidate resolves with ``resolve_manual_route`` (credential check
    included) and completes with ``call_platform_chat_completions``, which
    resolves the provider secret through its registry binding. A failed
    candidate advances to the next rank; the answering rank is recorded.
    """

    def __init__(self, *, caller=None, transport=None):
        self.caller = caller
        self.transport = transport
        self.last_rank: int | None = None

    async def complete(self, *, system: str, user: str) -> str:
        if self.caller is not None:
            call = self.caller
        else:
            from .platform import call_platform_chat_completions
            call = call_platform_chat_completions
        from .router_core import resolve_manual_route

        primary = None
        from .tier_fallback import effective_tier_default
        primary_id = effective_tier_default()
        if primary_id:
            # The router's credential guard is synchronous: the free
            # candidates' secrets must be loaded into the request scope
            # first, exactly as the gateway does before routing. Without
            # this the primary resolves as credential-missing even when
            # the binding is configured on the host.
            from .platform_secrets import ensure_route_secrets
            await ensure_route_secrets(primary_id, product_tier="free")
            primary = resolve_manual_route(primary_id, product_tier="free")
        candidates: list[dict[str, str]] = []
        if primary is not None:
            candidates.append({
                "model_id": primary.selected_model,
                "upstream_model": primary.selected_upstream_model,
                "provider": primary.selected_provider,
                "platform_provider_id": primary.platform_provider_id,
            })
            candidates.extend(primary.eligible_fallback)
        if not candidates:
            raise ScoutModelUnavailable()
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        for rank, current in enumerate(candidates, start=1):
            try:
                response = await call(
                    model_id=current["model_id"],
                    upstream_model=current["upstream_model"],
                    provider=current["provider"],
                    platform_provider_id=current.get("platform_provider_id") or primary.platform_provider_id,
                    messages=messages,
                    max_tokens=SCOUT_MAX_OUTPUT_TOKENS,
                    transport=self.transport,
                )
                text = model_response_text(response)
            except Exception:
                continue
            self.last_rank = rank
            return text
        raise ScoutModelUnavailable()

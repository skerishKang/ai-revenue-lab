"""#9586 scout_draft wiring: a dedicated app cache/ledger and free-model client.

Only configuration values select a provider/model. No model is named here. The
ledger shares neither the Chat/Claw call aggregate nor a member-grade quota.
"""
from __future__ import annotations

import json
import sqlite3
import threading

import httpx

from .scout_draft import ScoutModelUnavailable

SCOUT_CLIENT_KEY_ENV = "PADIEM_LOVETREE_SCOUT_CLIENT_KEY"
SCOUT_API_KEY_ENV = "PADIEM_LOVETREE_SCOUT_API_KEY"
SCOUT_COMPLETION_URL_ENV = "PADIEM_LOVETREE_SCOUT_COMPLETION_URL"
SCOUT_FREE_MODEL_ENV = "PADIEM_LOVETREE_SCOUT_FREE_MODEL"
SCOUT_FREE_FALLBACK_MODEL_ENV = "PADIEM_LOVETREE_SCOUT_FREE_FALLBACK_MODEL"
SCOUT_STORE_PATH_ENV = "PADIEM_LOVETREE_SCOUT_STORE_PATH"
SCOUT_MAX_OUTPUT_TOKENS = 400  # tier-limit-keep: 3 bounded draft response, not a member grade
SCOUT_PROVIDER_TIMEOUT_SECONDS = 20.0  # tier-limit-keep: 3 background calculation cap, not the 8s caller wait
_SCOUT_CONGESTION = frozenset({408, 429, 500, 502, 503, 504})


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

    async def record(self, *, outcome: str, elapsed_ms: int):
        with self._sql_lock:
            self.conn.execute(
                "INSERT INTO lovetree_scout_calls (app_id,task,outcome,elapsed_ms) "
                "VALUES('lovetree','scout_draft',?,?)", (outcome, elapsed_ms)
            )
            self.conn.commit()

    def close(self):
        with self._sql_lock:
            self.conn.close()


class FreeModelScoutClient:
    """Use the configured free route, then exactly one different free route."""

    def __init__(self, *, completion_url: str, api_key: str, models: tuple[str, ...], transport=None):
        self.completion_url = completion_url.strip()
        self.api_key = api_key
        self.models = models
        self.transport = transport

    async def complete(self, *, system: str, user: str) -> str:
        if (not self.completion_url.startswith("https://") or not self.models
                or not self.api_key):
            raise ScoutModelUnavailable()
        seen = set()
        for model_id in self.models:
            if not isinstance(model_id, str) or not model_id.strip() or model_id in seen:
                continue
            seen.add(model_id)
            payload = {
                "model": model_id,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                "max_tokens": SCOUT_MAX_OUTPUT_TOKENS,
            }
            try:
                timeout = httpx.Timeout(SCOUT_PROVIDER_TIMEOUT_SECONDS)
                options = {"timeout": timeout, "follow_redirects": False}
                if self.transport is not None:
                    options["transport"] = self.transport
                async with httpx.AsyncClient(**options) as client:
                    response = await client.post(
                        self.completion_url,
                        headers={"Authorization": f"Bearer {self.api_key}",
                                 "Content-Type": "application/json"},
                        json=payload,
                    )
                    if response.status_code in _SCOUT_CONGESTION:
                        continue
                    if response.status_code < 200 or response.status_code >= 300:
                        break
                    from .scout_draft import model_response_text

                    return model_response_text(response.json())
            except (httpx.HTTPError, ValueError):
                continue
        raise ScoutModelUnavailable()

"""Fresh Playwright session export for persona login; never print credentials."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
NO_REDIRECTS = 0  # tier-limit-keep: 1 Never forward a login key to another origin.


def output_path(key_file: str, out: str) -> Path | None:
    key = Path(key_file).resolve()
    target = Path(out).resolve()
    if (target.is_relative_to(REPO_ROOT) or key.is_relative_to(REPO_ROOT)
            or target in (key, Path(key_file + ".id").resolve())):
        return None
    return target


class StorageStateDriver:
    def __init__(self, origin: str):
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        try:
            self._ctx = self._pw.request.new_context(
                base_url=origin, extra_http_headers={"Origin": origin, "Accept": "application/json"})
        except Exception:
            self._pw.stop()
            raise

    def open(self, url: str) -> None:
        pass

    def fetch(self, method: str, path: str, body=None):
        response = self._ctx.fetch(path, method=method, data=body, max_redirects=NO_REDIRECTS)
        try:
            try:
                payload = response.json()
            except Exception:
                payload = None
            return response.status, payload
        finally:
            response.dispose()

    def save(self, target: Path) -> None:
        state = self._ctx.storage_state()
        if not state["cookies"]:
            raise RuntimeError("no session cookie")
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                                             dir=target.parent, delete=False) as stream:
                temporary = Path(stream.name)
                json.dump(state, stream)
            os.replace(temporary, target)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def close(self) -> None:
        try:
            self._ctx.dispose()
        finally:
            self._pw.stop()

"""The public /health names the running release (#10039 follow-up).

The host deploy runs Chat through a link to
<release root>/<sha>/apps/padiem-chat/app, so the real path of the loaded code
names the commit. Pinned here:

- a release tree, reached directly or through the live link, gives its SHA and
  the public body carries it;
- anything else is "unknown", and /health still answers 200;
- the public body is status, app and sha only: no path, environment or
  configuration detail.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from app import app_factory_health_static as health_module
from app.config import Settings
from app.main import create_app

SHA = "0123456789abcdef0123456789abcdef01234567"
ORIGIN = "https://chat.example.test"
FORWARDED = {"X-Forwarded-For": "203.0.113.9"}


def _module_in(root: Path, *parts: str) -> Path:
    target = root.joinpath(*parts, "app_factory_health_static.py")
    target.parent.mkdir(parents=True)
    target.write_text("", encoding="utf-8")
    return target


def _settings() -> Settings:
    return Settings.from_values(
        runtime_mode="mock",
        auth_mode="google",
        public_base_url=ORIGIN,
        google_client_id="health-sha-client.apps.googleusercontent.com",
        google_client_secret="health-sha-secret",
        session_secret="health-sha-session-secret-0123456789abcdef",
        session_max_age_seconds=3600,
    )


class _AuthReadyStore:
    async def get_user(self, user_id: str):
        return None

    async def list_projects(self, user_id: str):
        return []


def _public_health() -> tuple[int, dict, str]:
    app = create_app(settings=_settings(), history_store=_AuthReadyStore())
    with TestClient(app, base_url=ORIGIN) as client:
        response = client.get("/health", headers=FORWARDED)
    return response.status_code, response.json(), response.text


def test_a_release_tree_names_its_commit(tmp_path) -> None:
    module = _module_in(tmp_path, "src", SHA, "apps", "padiem-chat", "app")
    assert health_module.release_sha_of(module) == SHA


def test_the_live_link_is_followed_to_the_release(tmp_path) -> None:
    release_app = _module_in(tmp_path, "previous", SHA, "apps", "padiem-chat", "app").parent
    live = tmp_path / "chat-com2"
    live.mkdir()
    try:
        os.symlink(release_app, live / "app", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available on this host")
    assert health_module.release_sha_of(live / "app" / "app_factory_health_static.py") == SHA


@pytest.mark.parametrize("parts", [
    ("ai-revenue-lab", "apps", "padiem-chat", "app"),
    (SHA.upper(), "apps", "padiem-chat", "app"),
    (SHA + "0", "apps", "padiem-chat", "app"),
    ("v" + SHA, "apps", "padiem-chat", "app"),
    (SHA, "apps", "korean-ai-platform", "app"),
    (SHA, "apps", "padiem-chat", "static"),
    (SHA, "packages", "padiem-chat", "app"),
])
def test_anything_but_a_release_tree_is_unknown(tmp_path, parts) -> None:
    assert health_module.release_sha_of(_module_in(tmp_path, *parts)) == "unknown"


def test_an_unreadable_path_is_unknown(monkeypatch) -> None:
    def refuse(self, *args, **kwargs):
        raise OSError("permission denied")

    monkeypatch.setattr(Path, "resolve", refuse)
    assert health_module.release_sha_of("/srv/x/app/app_factory_health_static.py") == "unknown"


def test_the_public_body_carries_the_running_release(monkeypatch) -> None:
    monkeypatch.setattr(health_module, "RUNNING_RELEASE_SHA", SHA)
    status, body, _ = _public_health()
    assert status == 200
    assert body == {"status": "ok", "app": "padiem-chat", "sha": SHA}


def test_an_unknown_release_still_answers_200(monkeypatch) -> None:
    monkeypatch.setattr(health_module, "RUNNING_RELEASE_SHA", "unknown")
    status, body, _ = _public_health()
    assert status == 200
    assert body == {"status": "ok", "app": "padiem-chat", "sha": "unknown"}


def test_the_public_body_leaks_nothing_else(tmp_path, monkeypatch) -> None:
    module = _module_in(tmp_path, "opt-padiem-env-production", "apps", "padiem-chat", "app")
    monkeypatch.setattr(health_module, "RUNNING_RELEASE_SHA", health_module.release_sha_of(module))
    status, body, text = _public_health()
    assert status == 200
    assert set(body) == {"status", "app", "sha"}
    assert re.fullmatch(r"[0-9a-f]{40}|unknown", body["sha"])
    for fragment in ("opt-padiem-env-production", str(tmp_path), "runtime", "live_enabled", "b14"):
        assert fragment not in text

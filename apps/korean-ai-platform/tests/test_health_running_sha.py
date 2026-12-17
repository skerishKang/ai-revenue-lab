"""B14's public /health names the running release (#10039 follow-up).

The host deploy runs B14 from a link to
<release root>/<sha>/apps/korean-ai-platform, so the real path of the loaded
code names the commit. Anything else is "unknown"; /health still answers 200
and gains no other field.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from app import factory

SHA = "89abcdef0123456789abcdef0123456789abcdef"
EXISTING_FIELDS = {"status", "app", "phase", "demo_mode"}


def _module_in(root: Path, *parts: str) -> Path:
    target = root.joinpath(*parts, "factory.py")
    target.parent.mkdir(parents=True)
    target.write_text("", encoding="utf-8")
    return target


def test_a_release_tree_names_its_commit(tmp_path) -> None:
    assert factory.release_sha_of(_module_in(tmp_path, "src", SHA, "apps", "korean-ai-platform", "app")) == SHA


@pytest.mark.parametrize("parts", [
    ("ai-revenue-lab", "apps", "korean-ai-platform", "app"),
    (SHA.upper(), "apps", "korean-ai-platform", "app"),
    (SHA, "apps", "padiem-chat", "app"),
    (SHA, "apps", "korean-ai-platform", "pilot"),
])
def test_anything_but_a_release_tree_is_unknown(tmp_path, parts) -> None:
    assert factory.release_sha_of(_module_in(tmp_path, *parts)) == "unknown"


def test_an_unreadable_path_is_unknown(monkeypatch) -> None:
    def refuse(self, *args, **kwargs):
        raise OSError("permission denied")

    monkeypatch.setattr(Path, "resolve", refuse)
    assert factory.release_sha_of("/srv/b14/app/app/factory.py") == "unknown"


@pytest.mark.parametrize("value", [SHA, "unknown"])
def test_health_carries_the_running_release_and_nothing_else(monkeypatch, value) -> None:
    monkeypatch.setattr(factory, "RUNNING_RELEASE_SHA", value)
    with TestClient(factory.create_app()) as client:
        response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["sha"] == value
    assert set(body) == EXISTING_FIELDS | {"sha"}
    assert re.fullmatch(r"[0-9a-f]{40}|unknown", body["sha"])

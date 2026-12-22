"""#9309 - the public helper-version answer names the pinned updater script only when the server's switch is on."""
from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from app.app_factory import create_app
from app.pc_helper_update import UPDATER_SHA256, updater_download_url
from app.pc_helper_version_routes import HELPER_VERSION_PATH, MIN_SUPPORTED_VERSION
from _support.ops_audit_helpers import SETTINGS
from _support.pc_rollout_row import record_candidate

URL = "https://downloads.example.test/pc-helper/0.3.0-rc1/padiem-user-helper.exe"
SHA = "a" * 64
BASE = {"version": "0.3.0-rc1", "sha256": SHA, "download_url": URL, "min_supported_version": MIN_SUPPORTED_VERSION}


def _answer(monkeypatch, value):
    monkeypatch.delenv("PC_HELPER_UPDATER_SELF_REFRESH", raising=False)
    if value is not None:
        monkeypatch.setenv("PC_HELPER_UPDATER_SELF_REFRESH", value)
    app = create_app(settings=SETTINGS, history_store=object())
    app.state.pc_pairing_user_helper_url = URL
    app.state.pc_pairing_user_helper_sha256 = SHA
    record_candidate(app.state)
    with TestClient(app) as client:
        return client.get(HELPER_VERSION_PATH).json()


def test_the_answer_is_unchanged_without_the_switch(monkeypatch):
    assert _answer(monkeypatch, None) == BASE


@pytest.mark.parametrize("value", ["1", "true", " ON "])
def test_the_answer_names_the_pinned_updater_when_the_switch_is_on(monkeypatch, value):
    answer = _answer(monkeypatch, value)
    assert answer == {**BASE, "updater_sha256": UPDATER_SHA256, "updater_url": updater_download_url()}
    assert answer["updater_url"] == "https://downloads.padiem.net/pc-helper-updater/" + UPDATER_SHA256 + "/update.ps1"


@pytest.mark.parametrize("value", ["", "0", "off", "yes", "2"])
def test_anything_but_one_true_or_on_leaves_it_off(monkeypatch, value):
    assert _answer(monkeypatch, value) == BASE

"""#9309 - the public helper-version answer names the pinned updater script only when the server's switch is on."""
from __future__ import annotations

import os

import pytest
from starlette.testclient import TestClient

from app import local_cpython
from app.app_factory import create_app
from app.pc_helper_update import UPDATER_SHA256, updater_download_url
from app.pc_helper_version_routes import HELPER_VERSION_PATH, MIN_SUPPORTED_VERSION
from _support.ops_audit_helpers import SETTINGS

URL = "https://downloads.example.test/pc-helper/0.3.0-rc1/padiem-user-helper.exe"
SHA = "a" * 64
BASE = {"version": "0.3.0-rc1", "sha256": SHA, "download_url": URL, "min_supported_version": MIN_SUPPORTED_VERSION}


def _app(**flag):
    app = create_app(settings=SETTINGS, history_store=object())
    app.state.pc_pairing_user_helper_url = URL
    app.state.pc_pairing_user_helper_sha256 = SHA
    for key, value in flag.items():
        setattr(app.state, key, value)
    return app


def test_the_answer_is_unchanged_without_the_switch():
    with TestClient(_app()) as client:
        assert client.get(HELPER_VERSION_PATH).json() == BASE


def test_the_answer_names_the_pinned_updater_when_the_switch_is_on():
    with TestClient(_app(pc_helper_updater_self_refresh=True)) as client:
        answer = client.get(HELPER_VERSION_PATH).json()
    assert answer == {**BASE, "updater_sha256": UPDATER_SHA256, "updater_url": updater_download_url()}
    assert answer["updater_url"] == "https://downloads.padiem.net/pc-helper-updater/" + UPDATER_SHA256 + "/update.ps1"


@pytest.mark.parametrize("value", ["yes", 1, "1", None])
def test_only_a_real_true_turns_it_on(value):
    with TestClient(_app(pc_helper_updater_self_refresh=value)) as client:
        assert client.get(HELPER_VERSION_PATH).json() == BASE


@pytest.mark.parametrize("env,expected", [
    (None, False), ("", False), ("0", False), ("off", False), ("yes", False),
    ("1", True), ("true", True), (" ON ", True),
])
def test_the_switch_is_off_unless_the_environment_says_on(monkeypatch, env, expected):
    monkeypatch.delenv("PC_HELPER_UPDATER_SELF_REFRESH", raising=False)
    if env is not None:
        monkeypatch.setenv("PC_HELPER_UPDATER_SELF_REFRESH", env)
    app = create_app(settings=SETTINGS, history_store=object())
    local_cpython._install_pc_helper_release_pins(app)
    assert app.state.pc_helper_updater_self_refresh is expected

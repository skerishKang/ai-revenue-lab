"""Confirm dialog default copy follows the screen locale (#10173 pattern).

The shared a11y.js dialog still hard-coded the default title, message, cancel
and confirm labels in Korean. They now read the shared locale text through
``globalThis.__padiemLocale?.text?.(...)``, keep caller-supplied copy first,
and fall back to Korean when no locale is present.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

import locale_bundle
from _support.saved_outputs import a11y_js

TESTS = Path(__file__).resolve().parent
STATIC = TESTS.parent / "static"
HARNESS = TESTS / "confirm_dialog_defaults_harness.js"
KEYS = {
    "confirm-dialog-default-title": ("삭제할까요?", "Delete this?"),
    "confirm-dialog-default-message": ("이 작업은 되돌릴 수 없습니다.", "This action cannot be undone."),
    "confirm-dialog-default-cancel": ("취소", "Cancel"),
    "confirm-dialog-default-confirm": ("삭제", "Delete"),
}


def test_common_locale_group_has_korean_and_english_confirm_defaults() -> None:
    ko, en = locale_bundle.keys("ko"), locale_bundle.keys("en")
    for key, (ko_copy, en_copy) in KEYS.items():
        assert ko[key] == ko_copy
        assert en[key] == en_copy


def test_merged_locale_fixture_carries_the_confirm_default_keys() -> None:
    merged = locale_bundle.SOURCE.read_text(encoding="utf-8")
    for key, (ko_copy, en_copy) in KEYS.items():
        assert f'"{key}": "{ko_copy}"' in merged
        assert f'"{key}": "{en_copy}"' in merged


def test_a11y_reads_confirm_defaults_through_global_this_locale() -> None:
    source = a11y_js()
    assert "window.__padiemLocale" not in source
    for key in KEYS:
        assert f'globalThis.__padiemLocale?.text?.("{key}")' in source
    for literal in (
        ': "삭제할까요?"',
        ': "이 작업은 되돌릴 수 없습니다."',
        ': "취소"',
        ': "삭제"',
    ):
        assert literal not in source


def test_confirm_dialog_defaults_korean_english_no_locale_and_caller_copy_under_node() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed in this runner")
    completed = subprocess.run(
        [node, str(HARNESS), str(STATIC / "a11y.js"), str(STATIC / "locale-common.js")],
        cwd=TESTS.parent,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "CONFIRM_DIALOG_DEFAULTS=PASS" in completed.stdout
    assert "FAIL" not in completed.stdout

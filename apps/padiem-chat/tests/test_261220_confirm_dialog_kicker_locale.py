"""Confirm dialog header follows the screen locale (#10168 pattern).

The shared a11y.js dialog used to hard-code "확인", so an English screen still
showed Korean. The header now reads the shared locale text through
``globalThis.__padiemLocale?.text?.(...)`` and falls back to Korean when no
locale is present.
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
HARNESS = TESTS / "confirm_dialog_kicker_harness.js"
KEY = "confirm-dialog-kicker"


def test_common_locale_group_has_korean_and_english_header_copy() -> None:
    assert locale_bundle.keys("ko")[KEY] == "확인"
    assert locale_bundle.keys("en")[KEY] == "Confirm"


def test_a11y_reads_kicker_through_global_this_locale() -> None:
    source = a11y_js()
    assert 'globalThis.__padiemLocale?.text?.("confirm-dialog-kicker")' in source
    assert "window.__padiemLocale" not in source
    assert 'kicker.textContent = "확인"' not in source


def test_confirm_dialog_kicker_korean_english_and_no_locale_under_node() -> None:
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
    assert "CONFIRM_DIALOG_KICKER=PASS" in completed.stdout
    assert "FAIL" not in completed.stdout

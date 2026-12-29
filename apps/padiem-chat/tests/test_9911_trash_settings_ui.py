"""#9911 settings trash view: run the contract through the real static module."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
HARNESS = Path(__file__).resolve().parent / "trash_settings_runtime_9911.mjs"


def test_settings_trash_view_contract():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is not installed in this local Python test environment")
    completed = subprocess.run(
        [node, str(HARNESS)], cwd=ROOT, text=True, capture_output=True,
        check=False, timeout=60,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout
    assert "TRASH_SETTINGS_RUNTIME_CONTRACT=PASS" in completed.stdout


def test_restores_during_a_pending_list_read():
    from _support import claw_static

    api = pytest.importorskip("playwright.sync_api")
    with api.sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.route("**/*", lambda route: route.abort())
            page.evaluate("""html => {
                const dom = new DOMParser().parseFromString(html, 'text/html');
                dom.querySelectorAll('script, link').forEach(node => node.remove());
                document.body.replaceChildren(...dom.body.childNodes);
            }""", claw_static.sheet("index.html"))
            page.add_script_tag(path=str(HARNESS.with_name("settings_restore_pending.js")))
            for name in ("meeting-trash", "meeting-capture", "outputs", "claw-account-skills", "trash-settings"):
                page.add_script_tag(content=claw_static.sheet(name + ".js"))
            # 기대값: 먼저 시작한 조회가 끝난 뒤 두 번째 복원 항목까지 표시한다.
            page.evaluate("() => window.checkRestoredLists()")
        finally:
            browser.close()

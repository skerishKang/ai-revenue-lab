"""The admin page itself: a PC whose update stopped is first, with the reason in plain words."""
import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

from app.pc_helper_update import helper_update_script

STATIC = Path(__file__).resolve().parents[1] / "static"
ORIGIN = "http://ops-pc-failure.invalid"
SEEN = {"received_at": "2026-12-25T01:00:00Z", "helper_version": "0.3.0-rc15"}
FAILED = {**SEEN, "update_result": "run_failed"}
#: In the order the server gives them: the device, what it says, and what the page must say.
PCS = [
    ("good", {**SEEN, "update_result": "current"}, "0.3.0-rc15 · 최신"),
    ("silent", {}, "정보 없음"),
    ("replace", {**FAILED, "update_failed_step": "replace", "update_failed_error": "replace_failed"},
     "0.3.0-rc15 · 업데이트 실패 (멈춘 단계: 새 파일로 바꾸기, 까닭: 새 파일로 바꾸지 못함)"),
    ("newword", {**FAILED, "update_failed_step": "download", "update_failed_error": "a_later_word"},
     "0.3.0-rc15 · 업데이트 실패 (멈춘 단계: 내려받기, 까닭 모름 - a_later_word)"),
    ("oldway", {**FAILED, "update_failed_error": "constructor"}, "0.3.0-rc15 · 업데이트 실패 (까닭 모름 - constructor)"),
    ("nowords", FAILED, "0.3.0-rc15 · 업데이트 실패 (까닭 모름)"),
    ("waiting", {**SEEN, "update_result": "available"}, "0.3.0-rc15 · 새 버전 있음"),
    ("broken", {"received_at": SEEN["received_at"], "install_record": "broken"}, "설치 기록 깨짐"),
    ("missing", {"received_at": SEEN["received_at"], "install_record": "missing"}, "설치 기록 없음"),
    ("unknown", {"received_at": SEEN["received_at"], "install_record": "unknown"}, "설치 기록 확인 안 됨"),
    ("noversion", {"received_at": SEEN["received_at"]}, "버전 확인 안 됨"),
]
ORDER = ["replace", "newword", "oldway", "nowords", "broken", "missing", "unknown",
         "good", "silent", "waiting", "noversion"]


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
@pytest.mark.parametrize("width", [1440, 390])
def test_a_stopped_update_and_a_broken_record_come_first_in_plain_words(width):
    devices = [{"device_id": "node//" + name, "display_name": name, **said} for name, said, _ in PCS]

    def route(intercept):
        path = urlsplit(intercept.request.url).path
        if path == "/api/admin/session":
            data = {"ok": True, "authenticated": True, "role": "ADMIN",
                    "capabilities": {"admin_hub": True, "chat_admin": True}}
        elif path == "/api/admin/ops-pc-versions":
            data = {"ok": True, "rollout": None, "devices": devices}
        elif path.startswith("/api/"):
            data = {"ok": True, "members": [], "feedback": [], "audit": []}
        else:
            file = STATIC / path.lstrip("/")
            intercept.fulfill(path=str(file)) if file.is_file() else intercept.fulfill(status=404, body="")
            return
        intercept.fulfill(content_type="application/json", body=json.dumps(data))

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": width, "height": 900})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route(ORIGIN + "/**", route)
            page.goto(ORIGIN + "/admin.html#pc", wait_until="domcontentloaded")
            page.wait_for_selector("#opsPcVersionsBody tr")
            shown = page.locator("#opsPcVersionsBody tr").evaluate_all(
                "rows => rows.map(row => [row.cells[0].textContent, row.cells[1].textContent, row.cells[1].offsetWidth > 0,"
                " row.cells[1].querySelector('strong') !== null])")
            said = {name: text for name, _, text in PCS}
            assert [row[0] for row in shown] == ORDER
            assert [row[:3] for row in shown] == [[name, said[name], True] for name in ORDER]
            assert [row[0] for row in shown if row[3]] == ORDER[:7]
            assert [name for name, text in said.items() if "정보 없음" in text] == ["silent"]
            assert page.locator("#opsPcVersionsBody", has_text="정보 없음").count() == 1
            assert page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth")
            assert errors == []
            folder = os.environ.get("ADMIN_PC_SHOTS")
            if folder:
                page.locator("table[aria-labelledby='opsPcVersionsHeading']").screenshot(
                    path=str(Path(folder) / f"admin-pc-update-failure-{width}.png"))
        finally:
            browser.close()


def _words_that_stop_a_run():
    """Every reason word the shipped updater can leave in a stopped run's record."""
    script = helper_update_script()
    #: Words of -Force, of registering or removing the updater, and of refreshing the script itself: none ends a run's record.
    elsewhere = {"force_not_permitted", "missing_fixed_source", "pending_rollback", "task_registration_failed",
                 "updater_running", "invalid_updater_pin", "updater_sha_mismatch"}
    records = {name + tail for name in re.findall(r"Read-UpdateRecord \S+ '([a-z_]+)'", script)
               for tail in re.findall(r"throw \(\$name \+ '([a-z_]+)'\)", script)}
    return sorted((set(re.findall(r"throw '([a-z_]+)'", script)) - elsewhere) | records)


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_every_word_the_updater_can_stop_a_run_with_has_a_plain_reason():
    words = _words_that_stop_a_run()
    assert len(words) > 40 and {"invalid_install_record", "install_record_empty", "replace_failed"} <= set(words)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = browser.new_page()
            page.add_script_tag(path=str(STATIC / "admin-ops-pc.js"))
            said = page.evaluate("words => words.map(word => PadiemOpsPc.helper({helper_version: '1', "
                                 "update_result: 'run_failed', update_failed_error: word}))", words)
        finally:
            browser.close()
    assert [word for word, text in zip(words, said) if "까닭: " not in text or word in text] == []

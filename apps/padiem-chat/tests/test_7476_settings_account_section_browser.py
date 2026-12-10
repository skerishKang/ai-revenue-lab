"""#7476 본문 2: the basic settings dialog's account section.

Signed in, the section shows the full session email and the secondary logout
button; signed out, the whole section is hidden. The value comes from the
existing /api/auth/status projection (no new request).
"""

from __future__ import annotations

import http.server
import json
import secrets
import threading
from pathlib import Path

import pytest

try:  # pragma: no cover - environment dependent
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - environment dependent
    sync_playwright = None

requires_browser = pytest.mark.skipif(
    sync_playwright is None, reason="playwright is not installed in this environment"
)

STATIC = Path(__file__).resolve().parents[1] / "static"
MEMBER = {
    "ready": True,
    "authenticated": True,
    "history_ready": True,
    "member_grade": "max",
    "user": {"email": "member@example.com", "name": "Member", "picture": ""},
}
GUEST = {"ready": True, "authenticated": False, "history_ready": True, "user": None}


class _Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC))

    def log_message(self, *args):
        pass


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True


@pytest.fixture(scope="module")
def server():
    web = None
    for _ in range(64):
        port = 49152 + secrets.randbelow(16384)
        try:
            web = _Server(("127.0.0.1", port), _Handler)
            break
        except OSError:
            continue
    if web is None:
        raise OSError("no safe ephemeral test port was available")
    with web:
        threading.Thread(target=web.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{web.server_address[1]}/index.html"
        web.shutdown()


@pytest.fixture(scope="module")
def browser():
    if sync_playwright is None:
        pytest.skip("playwright is not installed in this environment")
    with sync_playwright() as pw:
        instance = pw.chromium.launch(headless=True)
        yield instance
        instance.close()


def _open_settings(browser, server_url: str, status: dict, viewport: dict) -> tuple:
    page = browser.new_page(viewport=viewport)
    page.route(
        "**/api/auth/status",
        lambda route: route.fulfill(
            status=200, content_type="application/json", body=json.dumps(status)
        ),
    )
    page.goto(server_url, wait_until="domcontentloaded")
    page.wait_for_timeout(1400)
    page.evaluate(
        """() => {
          const dialog = document.getElementById('settingsDialog');
          if (dialog && !dialog.open && typeof dialog.showModal === 'function') dialog.showModal();
        }"""
    )
    page.wait_for_timeout(200)
    return page


@requires_browser
def test_signed_in_shows_the_full_email_and_the_logout_button(browser, server) -> None:
    page = _open_settings(browser, server, MEMBER, {"width": 1280, "height": 800})
    try:
        state = page.evaluate(
            """() => {
              const section = document.getElementById('accountSettingsSection');
              const email = document.getElementById('settingsAccountEmail');
              const logout = document.getElementById('settingsLogoutButton');
              const grade = document.getElementById('settingsAccountGrade');
              const savedWrap = document.getElementById('savedMemorySettingsSection');
              return {
                sectionHidden: section.hidden,
                sectionVisible: section.getBoundingClientRect().height > 0,
                emailHidden: email.hidden,
                emailText: email.textContent,
                logoutVisible: logout.getBoundingClientRect().height >= 44,
                heading: document.getElementById('accountSettingsTitle').textContent.trim(),
                gradeHidden: grade.hidden,
                gradeText: grade.innerText,
                savedWrapHidden: savedWrap.hidden,
              };
            }"""
        )
        assert state["sectionHidden"] is False, state
        assert state["sectionVisible"] is True, state
        assert state["heading"] == "계정", state
        assert state["emailHidden"] is False, state
        assert state["emailText"] == "member@example.com", state
        assert state["logoutVisible"] is True, state
        # #9601: a member's account line names the grade; the saved-memory
        # section (#9658) is visible to a signed-in account.
        assert state["gradeHidden"] is False, state
        assert state["gradeText"] == "내 등급: Padiem Max", state
        assert state["savedWrapHidden"] is False, state
    finally:
        page.close()


@requires_browser
def test_signed_out_hides_the_whole_account_section(browser, server) -> None:
    page = _open_settings(browser, server, GUEST, {"width": 390, "height": 844})
    try:
        state = page.evaluate(
            """() => {
              const section = document.getElementById('accountSettingsSection');
              const email = document.getElementById('settingsAccountEmail');
              const savedWrap = document.getElementById('savedMemorySettingsSection');
              return {hidden: section.hidden, height: section.getBoundingClientRect().height,
                      emailText: email.textContent, emailHidden: email.hidden,
                      savedWrapHidden: savedWrap.hidden,
                      savedWrapHeight: savedWrap.getBoundingClientRect().height};
            }"""
        )
        assert state["hidden"] is True, state
        assert state["height"] == 0, state
        assert state["emailText"] == "", state
        assert state["emailHidden"] is True, state
        # #9601/#9658: the saved-memory wrapper hides with its panel for a
        # guest, leaving no empty padded band between memory and BYOK.
        assert state["savedWrapHidden"] is True, state
        assert state["savedWrapHeight"] == 0, state
    finally:
        page.close()


@requires_browser
def test_settings_open_account_first_with_byok_in_settings(browser, server) -> None:
    page = _open_settings(browser, server, MEMBER, {"width": 1280, "height": 800})
    try:
        state = page.evaluate(
            """() => {
              const dialog = document.getElementById('settingsDialog');
              const sections = [...dialog.querySelectorAll(':scope section')];
              const names = sections.map(s => s.id
                || (s.querySelector('h3')?.textContent || '').trim()
                || s.className);
              const byok = document.getElementById('byokSettingsSection');
              return {
                names,
                byokHasCustomTitle: !!byok?.querySelector('#modeCustomTitle'),
                byokHasCustomForm: !!byok?.querySelector('.mode-custom-credential'),
              };
            }"""
        )
        assert state["names"][0] == "accountSettingsSection", state
        # #9601 order with the #9658 saved-memory section pinned inside the
        # memory group, still ahead of BYOK and automatic updates.
        assert state["names"][1:9] == [
            "화면", "언어", "clawPushSetting", "accountSkillAutoReferenceSection",
            "memorySuggestionSettingsSection", "savedMemorySettingsSection",
            "clawApprovedMemory", "byokSettingsSection",
        ], state
        auto_at = state["names"].index("pc-helper-update-settings settings-section")
        admin_at = state["names"].index("adminSettingsSection")
        byok_at = state["names"].index("byokSettingsSection")
        assert byok_at < auto_at < admin_at, state
        assert state["byokHasCustomTitle"] is True, state
        assert state["byokHasCustomForm"] is True, state
    finally:
        page.close()


@requires_browser
def test_popover_byok_link_opens_settings_at_the_byok_section(browser, server) -> None:
    page = _open_settings(browser, server, MEMBER, {"width": 1280, "height": 800})
    try:
        page.evaluate("document.getElementById('settingsDialog')?.close()")
        page.wait_for_timeout(300)
        page.locator(".composer-tier-trigger").click()
        page.wait_for_timeout(1200)
        link = page.locator("#modeByokSettingsLink")
        assert link.is_visible(), "BYOK settings link must show in the popover"
        assert "설정에서 키 등록" in link.inner_text()
        link.click()
        page.wait_for_timeout(600)
        state = page.evaluate(
            """() => ({
              dialogOpen: document.getElementById('settingsDialog')?.open === true,
              byokVisible: !!document.querySelector('#byokSettingsSection .mode-custom-section'),
              focusedId: document.activeElement?.id || '',
            })"""
        )
        assert state["dialogOpen"] is True, state
        assert state["byokVisible"] is True, state
        assert state["focusedId"] == "modeCustomTitle", state
    finally:
        page.close()

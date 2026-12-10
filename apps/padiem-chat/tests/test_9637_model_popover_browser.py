"""#9637 — Chat 모델 선택 팝오버 정리 브라우저 시험.

- 제목은 "모델 · 생각 깊이" 하나뿐이고 등급 안내는 문장이 없다.
- 관리자는 등급을 카드가 아닌 드롭다운으로 고르고, 회원은 선택이 없다.
- 모델+생각 깊이는 한 줄이며 닫힌 모델 표시가 짧고 전체 이름은 목록·툴팁에 있다.
- 키 확인 중("확인 중") 표시는 어디에도 없고, 마지막 확정 상태가 바로 보인다.
"""
from __future__ import annotations

import os
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import expect, sync_playwright

ORIGIN = "https://chat.test"
STATIC = Path(__file__).resolve().parents[1] / "static"
CID = "chat_" + "b" * 32

CAPTURE_DIR = os.getenv("B62_POPOVER_CAPTURE_DIR")


def capture(page, name):
    if CAPTURE_DIR:
        out = Path(CAPTURE_DIR)
        out.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=out / f"{name}.png", animations="disabled")


def serve_asset(route, path):
    if urlsplit(route.request.url).netloc != urlsplit(ORIGIN).netloc:
        return route.abort()
    local = STATIC / path.lstrip("/")
    if local.is_file() and local.resolve().is_relative_to(STATIC):
        return route.fulfill(path=local)
    return route.fulfill(status=404)


class PopoverFixture:
    def __init__(self, administrator=False, credential=False, credential_delay=0.0):
        self.administrator = administrator
        self.credential = credential
        self.credential_delay = credential_delay

    def route(self, route):
        url = urlsplit(route.request.url)
        path, query = url.path, parse_qs(url.query)
        if url.netloc != urlsplit(ORIGIN).netloc:
            return route.abort()
        if path == "/api/auth/status":
            return route.fulfill(json={"ok": True, "ready": True, "authenticated": True,
                "user": {"name": "시험 계정"}, "member_grade": "max", "history_ready": True,
                "project_files_ready": False, "session_state": "signed_in"})
        if path == "/api/b66/admin/me":
            state = "admin" if self.administrator else "not_admin"
            return route.fulfill(json={"ok": True, "state": state, "admin": self.administrator})
        if path == "/api/account/model-selection":
            return route.fulfill(json={"ok": True, "selection": {"tier": "max"}, "restorable_tier": "max"})
        if path == "/api/chat/custom/credential" and route.request.method == "GET":
            if self.credential_delay:
                time.sleep(self.credential_delay)
            providers = [{"provider": "openai-x", "display_name": "OpenAI X", "models": ["gpt-x"],
                          "manual_model": False, "supports_model_listing": False,
                          "supports_connection_test": False, "supports_custom_endpoint": False,
                          "default_endpoint": ""}]
            credentials = [{"provider": "openai-x", "key_last4": "1234",
                            "endpoint": "", "endpoint_is_default": True}] if self.credential else []
            return route.fulfill(json={"ok": True, "byok_engine_enabled": False,
                                        "providers": providers, "credentials": credentials})
        if path == "/api/chat/conversation-options":
            tier = query["tier"][0]
            if self.administrator:
                models = [
                    {"ref": "muse", "basis": "basis-a", "label": "Muse Ember 1.1 (Sugar)",
                     "depth_default": "normal", "depth_choices": ["off", "normal", "deep"],
                     "input_default": 4000, "input_max": 4000},
                    {"ref": "long", "basis": "basis-b",
                     "label": "Very Long Model Name Exceeding Panel (Provider)",
                     "depth_default": "normal", "depth_choices": ["off", "normal", "deep"],
                     "input_default": 4000, "input_max": 4000},
                ]
                show = True
            else:
                models = [{"ref": None, "basis": "basis-a", "label": None,
                           "depth_default": "normal", "depth_choices": ["off", "normal", "deep"],
                           "input_default": None, "input_max": None}]
                show = False
            return route.fulfill(json={"tier": tier, "models": models,
                "administrator": self.administrator, "show_models": show,
                "selection": {"tier": tier, "model": None, "basis": "basis-a",
                              "depth": None, "input_chars": None}})
        if path == "/health":
            return route.fulfill(json={"ok": True, "history": True, "mode": "mock"})
        if path.startswith("/api/"):
            return route.fulfill(json={"ok": True, "conversations": [], "list": [], "items": [],
                                        "providers": [], "credentials": []})
        return serve_asset(route, "/index.html" if path == "/" else path)


def open_popover(page):
    page.locator(".composer-tier-trigger").click()
    expect(page.locator("#modePresentationPanel")).to_be_visible()
    expect(page.locator("[data-mode-title]")).to_have_text("모델 · 생각 깊이")
    expect(page.locator("[data-mode-description]")).to_be_hidden()


@pytest.mark.parametrize("width", [1440, 390])
def test_administrator_grade_dropdown_and_one_line_model_depth(width):
    fixture = PopoverFixture(administrator=True)
    with sync_playwright() as playwright, playwright.chromium.launch(headless=True) as browser:
        page = browser.new_page(viewport={"width": width, "height": 900}, service_workers="block")
        page.route("**/*", fixture.route)
        page.goto(ORIGIN + "/")
        page.wait_for_function(
            "() => document.querySelector('.composer-tier-trigger span:first-child')"
            "?.textContent === '관리자'", timeout=15000)
        open_popover(page)
        # Grade: dropdown labelled "등급" only; the five cards are gone.
        expect(page.locator(".mode-option-list")).to_be_hidden()
        row_text = page.evaluate(
            "() => document.querySelector('[data-admin-grade-row]')?.innerText || ''")
        assert row_text.strip().startswith("등급")
        values = page.evaluate(
            "() => [...document.querySelectorAll('#modeAdminGradeSelect option')].map((o) => o.value)")
        assert values == ["free", "plus", "pro", "max", "admin"]
        # Model + depth on one line, depth inside the panel width.
        page.wait_for_function(
            "() => document.querySelectorAll('#conversationModel option').length === 2", timeout=15000)
        panel_box = page.locator("#modePresentationPanel").bounding_box()
        model_box = page.locator("#conversationModel").bounding_box()
        depth_box = page.locator("#conversationDepth").bounding_box()
        assert model_box and depth_box and panel_box
        assert abs(model_box["y"] - depth_box["y"]) < 16
        assert depth_box["width"] >= 56  # depth label ("보통" 등)가 잘리지 않는다
        assert depth_box["x"] + depth_box["width"] <= panel_box["x"] + panel_box["width"] + 1
        # Closed model label is short; the full name is in the list and tooltip.
        closed = page.evaluate(
            "() => [...document.querySelectorAll('#conversationModel option')].map((o) => o.textContent)")
        assert closed == ["Muse Ember 1.1 (기본)", "Very Long Model Name Exceeding Panel"], closed
        tooltip = page.locator("#conversationModel").get_attribute("title") or ""
        assert "(Sugar)" in tooltip
        page.locator("#conversationModel").focus()
        opened = page.evaluate(
            "() => [...document.querySelectorAll('#conversationModel option')].map((o) => o.textContent)")
        assert opened[0] == "Muse Ember 1.1 (Sugar) (등급 기본)", opened
        page.evaluate("document.activeElement?.blur()")
        closed_again = page.evaluate(
            "() => document.querySelectorAll('#conversationModel option')[0].textContent")
        assert closed_again == "Muse Ember 1.1 (기본)"
        capture(page, f"admin-popover-{width}")
        page.locator("#modeAdminGradeSelect").select_option("pro")
        page.wait_for_function(
            "() => document.querySelector('.composer-tier-trigger span:first-child')"
            "?.textContent === '관리자 → Pro'", timeout=15000)
        # #9601: the settings account line names the administrator role as a
        # role, never as a member grade.
        page.evaluate("document.getElementById('settingsDialog')?.showModal()")
        expect(page.locator("#settingsAccountGrade")).to_have_text("역할: 관리자")
        page.evaluate("document.getElementById('settingsDialog')?.close()")


def test_member_popover_has_no_grade_choice_and_key_line():
    fixture = PopoverFixture(administrator=False, credential=False)
    with sync_playwright() as playwright, playwright.chromium.launch(headless=True) as browser:
        page = browser.new_page(viewport={"width": 1440, "height": 900}, service_workers="block")
        page.route("**/*", fixture.route)
        page.goto(ORIGIN + "/")
        page.wait_for_function(
            "() => document.querySelector('.composer-tier-trigger span:first-child')"
            "?.textContent === 'Padiem Max'", timeout=15000)
        open_popover(page)
        expect(page.locator("#modeAdminGradeSelect")).to_be_hidden()
        expect(page.locator(".mode-option-list")).to_be_hidden()
        expect(page.locator("[data-my-grade]")).to_contain_text("Padiem Max 등급이에요")
        expect(page.locator("[data-conversation-model-field]")).to_be_hidden()
        expect(page.locator("#conversationDepth")).to_be_visible()
        expect(page.locator("#modeByokSettingsLink")).to_have_text("설정에서 키 등록 →")
        capture(page, "member-popover-1440")
        # #9601: a member's settings account line keeps the grade wording.
        page.evaluate("document.getElementById('settingsDialog')?.showModal()")
        expect(page.locator("#settingsAccountGrade")).to_have_text("내 등급: Padiem Max")
        page.evaluate("document.getElementById('settingsDialog')?.close()")


SAMPLER = """
window.__byokSamples = [];
setInterval(() => {
  const chip = document.querySelector('#byokSettingsSection .mode-option-state');
  const status = document.querySelector('#byokSettingsSection .mode-custom-status');
  const text = [chip?.textContent || '', status?.textContent || ''].join('|');
  if (window.__byokSamples[window.__byokSamples.length - 1] !== text) window.__byokSamples.push(text);
}, 25);
"""


def test_no_checking_text_and_last_state_shows_immediately():
    # Slow credential read: the chip must never say "확인 중"; with no known
    # state it defaults to "키 필요", then settles to "사용 가능".
    fixture = PopoverFixture(credential=True, credential_delay=1.5)
    with sync_playwright() as playwright, playwright.chromium.launch(headless=True) as browser:
        page = browser.new_page(viewport={"width": 1440, "height": 900}, service_workers="block")
        page.add_init_script(SAMPLER)
        page.route("**/*", fixture.route)
        page.goto(ORIGIN + "/")
        page.wait_for_function(
            "() => [...document.querySelectorAll('#byokSettingsSection .mode-option-state')]"
            ".some((el) => el.textContent === '사용 가능')", timeout=15000)
        page.wait_for_timeout(300)
        samples = page.evaluate("window.__byokSamples")
        joined = "\n".join(samples)
        assert "확인 중" not in joined, samples
        assert "키 필요" in joined, samples  # unknown state defaults to key-needed
        # Settings copy explains the key in plain words.
        page.evaluate("document.getElementById('settingsDialog')?.showModal()")
        section_text = page.locator("#byokSettingsSection").inner_text()
        assert "요금은 내 키 계정에서 나가요" in section_text
        assert "암호화되어 보관" in section_text
        assert "확인 중" not in section_text


def test_registered_state_stays_while_a_refresh_is_slow():
    # The boot read confirms "사용 가능"; a later slow refresh (opening the
    # popover re-reads) keeps showing it — no "키 필요" flash, no "확인 중".
    # The remembered state is in-memory only (browser storage is forbidden
    # in this file by the persistence audit and the #1816/#7459 contracts).
    fixture = PopoverFixture(credential=True)
    with sync_playwright() as playwright, playwright.chromium.launch(headless=True) as browser:
        page = browser.new_page(viewport={"width": 1440, "height": 900}, service_workers="block")
        page.route("**/*", fixture.route)
        page.goto(ORIGIN + "/")
        page.wait_for_function(
            "() => [...document.querySelectorAll('#byokSettingsSection .mode-option-state')]"
            ".some((el) => el.textContent === '사용 가능')", timeout=15000)
        page.evaluate(SAMPLER)
        fixture.credential_delay = 1.5
        page.locator(".composer-tier-trigger").click()  # opening re-reads BYOK state
        page.wait_for_timeout(2500)
        samples = page.evaluate("window.__byokSamples")
        joined = "\n".join(samples)
        assert "확인 중" not in joined, samples
        assert "키 필요" not in joined, samples
        assert "사용 가능" in joined, samples

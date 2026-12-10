"""#9658 — Claw 시작 화면 정리 브라우저 시험.

- Chat→Claw로 가면 메시지 영역이 비고(빈 시작 화면), Chat으로 돌아오면 복원된다.
  새로고침 후 #padiem-claw로 직접 열어도 빈 시작 화면이다.
- 시작 화면에는 문서 초안 작성 단추와 메모리·작업 기록 줄이 없다.
  수동 양식은 유틸 견적서 도구의 "클로에서 이어서 작업하기"로만 열리고,
  그 경로가 양식을 실제로 연다.
- 저장한 메모리는 설정에, 최근 작업 기록은 라이브러리에 있다.
  실패 안내의 "최근 작업 기록"은 라이브러리 링크이고 중복 실행 방지 안내는 남는다.
"""
from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import expect, sync_playwright

ORIGIN = "https://chat.test"
STATIC = Path(__file__).resolve().parents[1] / "static"
CID = "chat_" + "b" * 32

CAPTURE_DIR = os.getenv("B62_CLAW_START_CAPTURE_DIR")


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


class ClawStartFixture:
    def __init__(self, execute_abort=False, authenticated=True, stream_abort=False):
        self.execute_abort = execute_abort
        self.stream_abort = stream_abort
        self.authenticated = authenticated
        self.memory_requests = 0
        self.sent = []

    def route(self, route):
        url = urlsplit(route.request.url)
        path, query = url.path, parse_qs(url.query)
        if url.netloc != urlsplit(ORIGIN).netloc:
            return route.abort()
        if path == "/api/auth/status":
            if not self.authenticated:
                return route.fulfill(json={"ok": True, "ready": True, "authenticated": False,
                    "user": None, "member_grade": "free", "history_ready": False,
                    "project_files_ready": False, "session_state": "guest"})
            return route.fulfill(json={"ok": True, "ready": True, "authenticated": True,
                "user": {"name": "시험 계정", "email": "tester@example.test"},
                "member_grade": "max", "history_ready": True,
                "project_files_ready": False, "session_state": "signed_in"})
        if path == "/api/b66/admin/me":
            return route.fulfill(json={"ok": True, "state": "not_admin", "admin": False})
        if path == "/api/account/model-selection":
            return route.fulfill(json={"ok": True, "selection": {"tier": "max"}, "restorable_tier": "max"})
        if path == "/api/chat/custom/credential":
            return route.fulfill(json={"ok": True, "providers": [], "credentials": []})
        if path == "/api/chat/conversation-options":
            tier = query["tier"][0]
            return route.fulfill(json={"tier": tier,
                "models": [{"ref": None, "basis": "basis-a", "label": None,
                            "depth_default": "normal", "depth_choices": ["off", "normal", "deep"],
                            "input_default": None, "input_max": None}],
                "administrator": False, "show_models": False,
                "selection": {"tier": tier, "model": None, "basis": "basis-a",
                              "depth": None, "input_chars": None}})
        if path == "/api/chat/stream":
            if self.stream_abort:
                return route.abort()
            self.sent.append(route.request.post_data_json)
            return route.fulfill(content_type="text/event-stream", body=(
                'event: meta\ndata: {"stream":true}\n\n'
                'event: delta\ndata: {"delta":"시험 답변"}\n\n'
                'event: done\ndata: {"done":true,"conversation_id":"' + CID + '","answer":"시험 답변"}\n\n'
            ))
        if path.startswith("/api/claw/memory"):
            self.memory_requests += 1
        if path == "/api/claw/memory" and route.request.method == "GET":
            return route.fulfill(json={"ok": True, "memories": [
                {"memory_id": "mem-1", "memory_type": "preference", "name": "선호도 메모",
                 "note": "합성 메모", "status": "approved",
                 "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z"}]})
        if path == "/api/claw/runs":
            return route.fulfill(json={"ok": True, "runs": [
                {"run_id": "run-quote-1", "channel": "web", "action": "quote",
                 "title": "견적서 작업", "status": "completed",
                 "result_summary": "견적서 초안 완성", "created_at": "2026-12-09T00:00:00Z"}]})
        if path == "/api/util/quote/preview":
            return route.fulfill(json={"ok": True, "preview": {
                "result_text": "견적서 초안 본문", "title": "견적서 초안"}})
        if path == "/api/claw/manual-intake/execute":
            if self.execute_abort:
                return route.abort()
            return route.fulfill(json={"ok": True, "result": {
                "title": "견적서", "status": "completed",
                "result_text": "견적서 완성본", "conversation_id": CID}})
        if path == "/health":
            return route.fulfill(json={"ok": True, "history": True, "mode": "mock"})
        if path.startswith("/api/"):
            return route.fulfill(json={"ok": True, "conversations": [], "list": [], "items": [],
                                        "providers": [], "credentials": [], "memories": [],
                                        "runs": [], "files": [], "skills": []})
        if path.startswith("/api/project-files"):
            return route.fulfill(json={"ok": True, "files": [], "items": []})
        return serve_asset(route, "/index.html" if path == "/" else path)


def boot(page):
    page.goto(ORIGIN + "/")
    page.wait_for_function(
        "() => document.querySelector('.app-shell')?.dataset.state === 'home'"
        " || document.querySelector('.composer-tier-trigger span:first-child')"
        "?.textContent === 'Padiem Max'", timeout=15000)


def send_chat(page, text):
    page.locator("#messageInput").fill(text)
    page.locator("#sendButton").click()
    page.wait_for_function(
        "() => [...document.querySelectorAll('.assistant-message')]"
        ".some((el) => el.textContent.includes('시험 답변'))", timeout=15000)


def test_chat_to_claw_clears_message_area_and_back_restores():
    fixture = ClawStartFixture()
    with sync_playwright() as playwright, playwright.chromium.launch(headless=True) as browser:
        page = browser.new_page(viewport={"width": 1440, "height": 900}, service_workers="block")
        page.route("**/*", fixture.route)
        boot(page)
        send_chat(page, "Chat에서 보낸 질문")
        expect(page.locator("#messageList")).to_be_visible()
        expect(page.locator("#messageList")).to_contain_text("Chat에서 보낸 질문")

        page.locator("#clawNavButton").click()
        page.wait_for_function(
            "() => document.querySelector('.app-shell')?.dataset.state === 'claw'", timeout=15000)
        # Message area is cleared to the empty Claw start surface.
        assert page.evaluate("document.getElementById('messageList').hidden") is True
        expect(page.locator("#emptyState")).to_be_visible()
        # No start-screen document button or foldable memory/history lines.
        for element_id in ("clawManualEntryButton", "clawDocumentStartButton",
                           "clawApprovedDisclosure", "clawRunHistoryDisclosure"):
            assert page.locator(f"#{element_id}").count() == 0, element_id
        assert page.locator("#clawWorkspace").get_by_text("문서 초안 작성").count() == 0
        capture(page, "claw-start-1440")

        # Back to Chat restores the same turns.
        page.evaluate("window.PadiemAppSwitch.openChat()")
        page.wait_for_function(
            "() => document.querySelector('.app-shell')?.dataset.state === 'home'", timeout=15000)
        expect(page.locator("#messageList")).to_be_visible()
        expect(page.locator("#messageList")).to_contain_text("Chat에서 보낸 질문")


def test_direct_claw_load_opens_empty_start():
    fixture = ClawStartFixture()
    with sync_playwright() as playwright, playwright.chromium.launch(headless=True) as browser:
        page = browser.new_page(viewport={"width": 1440, "height": 900}, service_workers="block")
        page.route("**/*", fixture.route)
        page.goto(ORIGIN + "/#padiem-claw")
        page.wait_for_function(
            "() => document.querySelector('.app-shell')?.dataset.state === 'claw'", timeout=15000)
        assert page.evaluate("document.getElementById('messageList').hidden") is True
        expect(page.locator("#emptyState")).to_be_visible()


def test_utility_quote_path_opens_the_manual_document_form():
    fixture = ClawStartFixture()
    with sync_playwright() as playwright, playwright.chromium.launch(headless=True) as browser:
        page = browser.new_page(viewport={"width": 1440, "height": 900}, service_workers="block")
        page.route("**/*", fixture.route)
        boot(page)
        page.locator("#utilNavButton").click()
        page.locator('[data-util-route="#util/quote"]').click()
        page.wait_for_selector("#utilQuoteField-content", timeout=15000)
        page.locator("#utilQuoteField-content").fill("견적 요청 원문입니다.")
        page.get_by_role("button", name="초안 만들기").first.click()
        claw_button = page.locator("[data-util-claw]")
        expect(claw_button).to_be_enabled(timeout=15000)
        claw_button.click()
        page.wait_for_function(
            "() => document.querySelector('.app-shell')?.dataset.state === 'claw'", timeout=15000)
        expect(page.locator("#clawManualForm")).to_be_visible()
        assert page.locator("#clawQuoteCard").get_attribute("aria-pressed") == "true"
        capture(page, "claw-manual-form-via-utility-1440")


def test_saved_memory_in_settings_and_run_history_in_library():
    fixture = ClawStartFixture()
    with sync_playwright() as playwright, playwright.chromium.launch(headless=True) as browser:
        page = browser.new_page(viewport={"width": 1440, "height": 900}, service_workers="block")
        page.route("**/*", fixture.route)
        boot(page)
        # The settings button lives in the profile menu; its click handler is
        # the shipped entry (same seam the profile menu uses).
        page.evaluate("document.getElementById('settingsButton').click()")
        expect(page.locator("#settingsDialog")).to_be_visible()
        expect(page.locator("#clawApprovedMemory")).to_be_visible()
        expect(page.locator("#clawApprovedMemoryTitle")).to_have_text("저장한 메모리")
        expect(page.locator("#clawApprovedList")).to_contain_text("선호도 메모")
        assert fixture.memory_requests >= 1  # signed-in owner: the list loads
        assert page.evaluate(
            "() => document.getElementById('clawApprovedMemory')"
            ".closest('#savedMemorySettingsSection') !== null") is True
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)

        page.locator("#filesNavButton").click()
        expect(page.locator("#libraryView")).to_be_visible()
        expect(page.locator("#clawRunHistory")).to_be_visible()
        expect(page.locator("#clawRunHistoryTitle")).to_have_text("최근 작업 기록")
        expect(page.locator("#clawRunHistoryList")).to_contain_text("견적서 작업")
        assert page.evaluate(
            "() => document.getElementById('clawRunHistory')"
            ".closest('#libraryView') !== null") is True
        capture(page, "library-run-history-1440")


def test_failure_hint_links_to_library_run_history():
    fixture = ClawStartFixture(execute_abort=True)
    with sync_playwright() as playwright, playwright.chromium.launch(headless=True) as browser:
        page = browser.new_page(viewport={"width": 1440, "height": 900}, service_workers="block")
        page.route("**/*", fixture.route)
        boot(page)
        page.evaluate("window.dispatchEvent(new CustomEvent('padiem:claw-manual-open'))")
        expect(page.locator("#clawManualForm")).to_be_visible()
        page.locator("#messageInput").fill("견적 원문")
        page.locator("#clawExecuteButton").click()
        hint = page.locator("#clawRetryHint")
        expect(hint).to_be_visible(timeout=15000)
        # Duplicate-run guidance stays; the run-history phrase is a link.
        expect(hint).to_contain_text("자동으로 다시 작업하지 않았습니다")
        link = hint.locator("a[href='#padiem-library']")
        expect(link).to_have_text("최근 작업 기록")
        link.click()
        page.wait_for_function(
            "() => document.querySelector('.app-shell')?.dataset.state === 'library'", timeout=15000)
        expect(page.locator("#libraryView")).to_be_visible()


def test_saved_memory_visible_in_settings_from_claw_state():
    # Pair of the home-state settings check above: opening Settings while on
    # the Claw start screen must still show the saved-memory section.
    fixture = ClawStartFixture()
    with sync_playwright() as playwright, playwright.chromium.launch(headless=True) as browser:
        page = browser.new_page(viewport={"width": 1440, "height": 900}, service_workers="block")
        page.route("**/*", fixture.route)
        boot(page)
        page.locator("#clawNavButton").click()
        page.wait_for_function(
            "() => document.querySelector('.app-shell')?.dataset.state === 'claw'", timeout=15000)
        page.evaluate("document.getElementById('settingsButton').click()")
        expect(page.locator("#settingsDialog")).to_be_visible(timeout=15000)
        expect(page.locator("#clawApprovedMemory")).to_be_visible()
        expect(page.locator("#clawApprovedList")).to_contain_text("선호도 메모")
        capture(page, "settings-memory-from-claw-1440")


def test_general_failure_history_button_opens_library():
    fixture = ClawStartFixture(stream_abort=True)
    with sync_playwright() as playwright, playwright.chromium.launch(headless=True) as browser:
        page = browser.new_page(viewport={"width": 1440, "height": 900}, service_workers="block")
        page.route("**/*", fixture.route)
        boot(page)
        page.locator("#clawNavButton").click()
        page.wait_for_function(
            "() => document.querySelector('.app-shell')?.dataset.state === 'claw'", timeout=15000)
        page.locator("#messageInput").fill("Claw에서 보낸 질문")
        page.locator("#sendButton").click()
        button = page.locator(".claw-check-runs-button")
        expect(button).to_be_visible(timeout=15000)
        button.click()
        page.wait_for_function(
            "() => document.querySelector('.app-shell')?.dataset.state === 'library'", timeout=15000)
        expect(page.locator("#libraryView")).to_be_visible()
        expect(page.locator("#clawRunHistory")).to_be_visible()
        expect(page.locator("#clawRunHistoryList")).to_contain_text("견적서 작업")
        capture(page, "general-failure-to-library-1440")


def test_guest_saved_memory_stays_hidden_without_any_memory_request():
    # Pair of test_saved_memory_in_settings_and_run_history_in_library: a
    # guest opening Settings sees no saved-memory panel and the page never
    # requests the memory list or any memory detail.
    fixture = ClawStartFixture(authenticated=False)
    with sync_playwright() as playwright, playwright.chromium.launch(headless=True) as browser:
        page = browser.new_page(viewport={"width": 1440, "height": 900}, service_workers="block")
        page.route("**/*", fixture.route)
        page.goto(ORIGIN + "/")
        page.wait_for_function(
            "() => document.querySelector('.app-shell')?.dataset.state === 'home'", timeout=15000)
        page.evaluate("document.getElementById('settingsButton').click()")
        expect(page.locator("#settingsDialog")).to_be_visible(timeout=15000)
        expect(page.locator("#clawApprovedMemory")).to_be_hidden()
        page.wait_for_timeout(1000)
        assert page.evaluate("document.getElementById('clawApprovedMemory').hidden") is True
        assert fixture.memory_requests == 0


def test_saved_memory_card_shows_localized_type_label():
    # #9658: the Settings card for a preference-type memory showed the
    # generic clawT fallback sentence because preference/response_style/work
    # had no locale label. The card must show the Korean type label instead.
    fixture = ClawStartFixture()
    with sync_playwright() as playwright, playwright.chromium.launch(headless=True) as browser:
        page = browser.new_page(viewport={"width": 1440, "height": 900}, service_workers="block")
        page.route("**/*", fixture.route)
        boot(page)
        page.evaluate("document.getElementById('settingsButton').click()")
        expect(page.locator("#settingsDialog")).to_be_visible(timeout=15000)
        expect(page.locator("#clawApprovedList")).to_contain_text("선호도 메모")
        meta = page.locator(".claw-approved-card-meta").first.inner_text()
        assert "직접 말한 선호" in meta, meta
        assert "Unable to update" not in meta, meta
        assert "2026-01-01" in meta, meta
        capture(page, "settings-memory-type-label-1440")


def test_calendar_run_link_opens_library_run_history():
    # #9658 sibling of the general-failure button: a calendar run deep link
    # used to land on the Claw workspace, where the history panel no longer
    # lives. It must open the Library and focus the matching run card.
    fixture = ClawStartFixture()
    with sync_playwright() as playwright, playwright.chromium.launch(headless=True) as browser:
        page = browser.new_page(viewport={"width": 1440, "height": 900}, service_workers="block")
        page.route("**/*", fixture.route)
        boot(page)
        page.evaluate(
            """() => window.dispatchEvent(new CustomEvent("padiem:calendar-open-link", """
            """{ detail: { kind: "run", targetId: "run-quote-1" } }))""")
        page.wait_for_function(
            "() => document.querySelector('.app-shell')?.dataset.state === 'library'", timeout=15000)
        expect(page.locator("#libraryView")).to_be_visible()
        expect(page.locator("#clawRunHistory")).to_be_visible()
        expect(page.locator("#clawRunHistoryList")).to_contain_text("견적서 작업")
        expect(page.locator('#clawRunHistoryList [data-run-id="run-quote-1"]')).to_be_visible()
        capture(page, "calendar-run-to-library-1440")


def test_start_screen_has_no_document_draft_entry_label():
    # #9658 minimal B: the start-screen document button is gone. Its locale
    # key stays in the dictionary (pinned by test_3531), but no visible
    # start-screen text may carry the label.
    fixture = ClawStartFixture()
    with sync_playwright() as playwright, playwright.chromium.launch(headless=True) as browser:
        page = browser.new_page(viewport={"width": 1440, "height": 900}, service_workers="block")
        page.route("**/*", fixture.route)
        page.goto(ORIGIN + "/#padiem-claw")
        page.wait_for_function(
            "() => document.querySelector('.app-shell')?.dataset.state === 'claw'", timeout=15000)
        page.wait_for_timeout(500)
        assert page.locator("#clawManualEntryButton").count() == 0
        assert "문서 초안 작성" not in page.locator("#clawWorkspace").inner_text()
        assert "문서 초안 작성" not in page.locator(".composer-wrap").inner_text()

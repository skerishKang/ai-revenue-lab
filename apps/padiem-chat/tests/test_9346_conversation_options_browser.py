"""Browser journeys and evidence using the shipped screens and synthetic responses."""
from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import expect, sync_playwright

ORIGIN = "https://chat.test"
STATIC = Path(__file__).resolve().parents[1] / "static"
A = "fixture/first"
B = "fixture/second"
CID = "chat_" + "b" * 32


def capture(page, name, width):
    target = os.getenv("B62_CONVERSATION_OPTIONS_CAPTURE_DIR")
    if target:
        out = Path(target)
        out.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=out / f"{name}-{width}.png", full_page=True, animations="disabled")


def serve_asset(route, path):
    if urlsplit(route.request.url).netloc != urlsplit(ORIGIN).netloc:
        return route.abort()
    local = STATIC / path.lstrip("/")
    if local.is_file() and local.resolve().is_relative_to(STATIC):
        return route.fulfill(path=local)
    return route.fulfill(status=404)


class Console:
    def __init__(self):
        self.changes = []
        self.models = [
            {"id": A, "provider_id": "fixture", "upstream_model": "first",
             "display_name": "시험 모델 하나", "enabled": True, "context_window": 6400,
             "input_ceilings": {"max": 4800}, "depth_wires": ["effort"], "visible_tiers": ["max"]},
        ]
        self.toggles = {"free": False, "max": True}

    def route(self, route):
        path = urlsplit(route.request.url).path
        if path == "/api/admin/models/me":
            return route.fulfill(json={"ok": True, "admin": True})
        if path == "/api/admin/models/snapshot":
            return route.fulfill(json={"ok": True, "mode": "read_only", "write_enabled": False,
                                       "b14": {"models": []}, "products": {}})
        if path == "/api/admin/models/routes":
            return route.fulfill(json={"ok": True, "routes": [], "static": {}, "write_enabled": False})
        if path == "/api/admin/model-admin/registry":
            return route.fulfill(json={"ok": True, "models": self.models, "retired_models": [],
                                       "conversation_model_selection": self.toggles})
        if path == "/api/admin/model-admin/model-apply":
            assert route.request.header_value("origin") == ORIGIN
            change = route.request.post_data_json["conversation_policy"]
            self.changes.append(change)
            if "select_model" in change:
                self.toggles[change["tier"]] = change["select_model"]
            else:
                row = next(row for row in self.models if row["id"] == change["model_id"])
                row.setdefault("conversation_policy", {})[change["tier"]] = change["policy"]
            return route.fulfill(json={"ok": True, "tier": change["tier"]})
        if path == "/api/admin/model-admin/audit":
            return route.fulfill(json={"ok": True, "entries": []})
        return serve_asset(route, path)


class Composer:
    def __init__(self):
        self.saves = {}
        self.fixed = False
        self.refuse = False
        self.sent = []
        self.grade = "max"

    def options(self, tier):
        # #9569: 회원 세션은 모델 이름·참조·입력 길이를 받지 않는다.
        rows = [{"ref": None, "basis": "fixture-basis-a", "label": None,
                 "depth_default": "normal", "depth_choices": ["normal"] if self.fixed else ["off", "normal", "deep"],
                 "input_default": None, "input_max": None}]
        if not self.fixed:
            rows.append({**rows[0], "basis": "fixture-basis-b"})
        return rows

    def route(self, route):
        url = urlsplit(route.request.url)
        path, query = url.path, parse_qs(url.query)
        if url.netloc != urlsplit(ORIGIN).netloc:
            return route.abort()
        if path == "/api/auth/status":
            return route.fulfill(json={"ok": True, "ready": True, "authenticated": True,
                "user": {"name": "시험 계정"}, "member_grade": "max", "history_ready": True,
                "project_files_ready": False, "session_state": "signed_in"})
        if path == "/api/account/model-selection":
            return route.fulfill(json={"ok": True, "selection": {"tier": self.grade}, "restorable_tier": self.grade})
        if path == "/api/chat/conversation-options":
            tier, cid = query["tier"][0], query.get("conversation_id", [None])[0]
            defaults = {"tier": tier, "model": None, "basis": "fixture-basis-a", "depth": None, "input_chars": None}
            if route.request.method == "PUT":
                self.saves[cid] = route.request.post_data_json
            selection = defaults if self.fixed else {**defaults, **self.saves.get(cid, {})}
            return route.fulfill(json={"tier": tier, "models": self.options(tier),
                "administrator": False, "show_models": False, "grade_label": "Max",
                "selection": selection})
        if path == "/api/chat/stream":
            self.sent.append(route.request.post_data_json)
            if self.refuse:
                return route.fulfill(status=422, json={"error": {"code": "input_too_long"}})
            return route.fulfill(content_type="text/event-stream", body=(
                'event: meta\ndata: {"stream":true}\n\n'
                'event: delta\ndata: {"delta":"시험 답변"}\n\n'
                'event: done\ndata: {"done":true,"conversation_id":"' + CID + '","answer":"시험 답변"}\n\n'
            ))
        if path == "/api/orchestration/status":
            return route.fulfill(json={"orchestration_ready": False, "authenticated": True})
        if path == "/health":
            return route.fulfill(json={"ok": True, "history": True, "mode": "mock"})
        if path.startswith("/api/"):
            return route.fulfill(json={"ok": True, "conversations": [], "list": [], "items": [], "providers": [], "credentials": []})
        return serve_asset(route, "/index.html" if path == "/" else path)


@pytest.mark.parametrize("width", [1440, 390])
def test_operator_sets_grade_and_model_options(width):
    fixture = Console()
    with sync_playwright() as playwright, playwright.chromium.launch(headless=True) as browser:
        page = browser.new_page(viewport={"width": width, "height": 900}, service_workers="block")
        page.route("**/*", fixture.route)
        page.goto(ORIGIN + "/admin-models.html")
        page.get_by_role("tab", name="대화 옵션").click()
        page.locator("#conversationPolicyGrade").select_option("max")
        expect(page.get_by_label("이 등급에 모델 선택 허용")).to_be_checked()
        page.get_by_label("이 등급에 모델 선택 허용").uncheck()
        page.get_by_role("button", name="등급 옵션 저장").click()
        expect(page.locator("#conversationPolicyResult")).to_have_text("대화 설정을 저장했습니다.")
        assert fixture.changes[-1] == {"tier": "max", "select_model": False}

        page.get_by_label("이 등급에 모델 선택 허용").check()
        page.get_by_role("button", name="등급 옵션 저장").click()
        expect(page.locator("#conversationPolicyResult")).to_have_text("대화 설정을 저장했습니다.")
        page.locator("#conversationPolicyModel").select_option(A)
        page.get_by_label("생각 깊이 지원").check()
        page.get_by_role("checkbox", name="끔", exact=True).check()
        page.get_by_role("checkbox", name="깊게", exact=True).check()
        page.get_by_label("생각 깊이 기본값").select_option("normal")
        page.get_by_label("입력 길이 기본값 (자)").fill("800")
        page.get_by_label("사용자 허용 최대 (자)").fill("2400")
        page.get_by_role("button", name="모델 옵션 저장").click()
        expect(page.locator("#conversationPolicyResult")).to_have_text("대화 설정을 저장했습니다.")
        assert fixture.changes[-1]["policy"]["depth_default"] == "normal"
        assert fixture.changes[-1]["policy"]["input_max"] == 2400
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        expect(page.locator("#accessNotice")).to_be_hidden()
        expect(page.get_by_role("button", name="등급 옵션 저장")).to_be_enabled()
        capture(page, "admin-options", width)


@pytest.mark.parametrize("width", [1440, 390])
def test_composer_options_are_conversation_scoped_and_hidden_if_fixed(width):
    fixture = Composer()
    with sync_playwright() as playwright, playwright.chromium.launch(headless=True) as browser:
        page = browser.new_page(viewport={"width": width, "height": 900}, service_workers="block")
        page.route("**/*", fixture.route)
        page.goto(ORIGIN + "/")
        controls = page.locator("#conversationModelOptions")
        # #9569: 칩은 하나다. 등급 칩을 누르면 등급 패널이 열리고, 회원 메뉴에는
        # 생각 깊이만 있다(모델 고르기·입력 길이는 보이지 않는다). 칩의 생각
        # 깊이 글자가 채워진 뒤(첫 display 이후) 누른다.
        page.wait_for_function(
            "() => (document.getElementById('conversationChipDepth')||{})"
            ".textContent !== ''")
        page.locator(".composer-tier-trigger").click()
        expect(controls).to_be_visible()
        expect(controls.locator("#conversationModel")).to_be_hidden()
        expect(controls.locator("#conversationInputLength")).to_be_hidden()
        depth = controls.locator("#conversationDepth")
        depth.select_option("deep")
        expect(controls.get_by_text("답이 느리고 사용량이 더 들어요.")).to_be_visible()
        page.keyboard.press("Escape")  # 메뉴를 닫고 입력창으로 돌아간다
        page.locator("#messageInput").fill("시험 대화에만 생각 깊이를 적용해 주세요.")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.locator("#sendButton").click()
        expect(page.get_by_text("시험 답변", exact=True)).to_be_visible()
        assert fixture.sent[-1]["conversation_options"]["depth"] == "deep"
        page.wait_for_function("window.PadiemChatConversationState.getConversationId() !== null", timeout=6000)
        expect(depth).to_have_value("deep")
        expect(page.locator("#conversationJumpButton")).to_be_hidden()
        capture(page, "chat-options", width)
        page.evaluate("window.PadiemChatConversationState.reset()")
        expect(depth).to_have_value("normal")

        page.evaluate(f"window.PadiemChatConversationState.setConversationId('{CID}')")
        expect(depth).to_have_value("deep")
        fixture.fixed = True
        page.evaluate("window.dispatchEvent(new Event('focus'))")
        expect(controls).to_be_hidden()


def test_failed_draft_does_not_save_options_to_the_next_opened_thread():
    fixture = Composer()
    fixture.refuse = True
    with sync_playwright() as playwright, playwright.chromium.launch(headless=True) as browser:
        page = browser.new_page(viewport={"width": 1440, "height": 900}, service_workers="block")
        page.route("**/*", fixture.route)
        page.goto(ORIGIN + "/")
        page.wait_for_function(
            "() => (document.getElementById('conversationChipDepth')||{})"
            ".textContent !== ''")
        page.locator(".composer-tier-trigger").click()  # #9569: 칩 하나로 연다
        depth = page.locator("#conversationDepth")
        expect(depth).to_be_visible()
        depth.select_option("deep")
        page.locator("#messageInput").fill("새 대화에서 실패하는 시험 요청")
        page.locator("#sendButton").click()
        expect(page.get_by_text("보낼 수 있는 입력 길이를 넘었어요.", exact=False)).to_be_visible()
        assert fixture.sent[-1]["conversation_options"]["depth"] == "deep"

        page.evaluate(f"window.PadiemChatConversationState.setConversationId('{CID}')")
        expect(depth).to_have_value("normal")
        assert CID not in fixture.saves


class DeepDefaultComposer(Composer):
    def options(self, tier):
        return [{"ref": None, "basis": "fixture-basis-a", "label": None,
                 "depth_default": "deep", "depth_choices": ["off", "normal", "deep"],
                 "input_default": None, "input_max": None}]


def test_untouched_new_chat_sends_the_displayed_deep_default():
    # #9653: the GET selection still carries depth null for "default" in this
    # fixture (the pre-fix server shape). The picker shows the default
    # concretely, so an untouched send must carry that shown value itself,
    # and the post-turn re-read must show the same value again.
    fixture = DeepDefaultComposer()
    with sync_playwright() as playwright, playwright.chromium.launch(headless=True) as browser:
        page = browser.new_page(viewport={"width": 1440, "height": 900}, service_workers="block")
        page.route("**/*", fixture.route)
        page.goto(ORIGIN + "/")
        page.wait_for_function(
            "() => (document.getElementById('conversationChipDepth')||{})"
            ".textContent !== ''", timeout=6000)
        page.locator(".composer-tier-trigger").click()
        depth = page.locator("#conversationDepth")
        expect(depth).to_be_visible()
        expect(depth).to_have_value("deep")
        expect(page.locator("#conversationChipDepth")).to_have_text("깊게")
        page.keyboard.press("Escape")
        page.locator("#messageInput").fill("만지지 않고 그대로 보냅니다.")
        page.locator("#sendButton").click()
        expect(page.get_by_text("시험 답변", exact=True)).to_be_visible()
        assert fixture.sent[-1]["conversation_options"]["depth"] == "deep"
        page.wait_for_function("window.PadiemChatConversationState.getConversationId() !== null", timeout=6000)
        expect(depth).to_have_value("deep")
        expect(page.locator("#conversationChipDepth")).to_have_text("깊게")


class EmptyChoicesComposer(Composer):
    def options(self, tier):
        return [{"ref": None, "basis": "fixture-basis-a", "label": None,
                 "depth_default": "normal", "depth_choices": [],
                 "input_default": None, "input_max": None}]


def test_depth_without_choices_still_shows_its_current_value():
    fixture = EmptyChoicesComposer()
    with sync_playwright() as playwright, playwright.chromium.launch(headless=True) as browser:
        page = browser.new_page(viewport={"width": 1440, "height": 900}, service_workers="block")
        page.route("**/*", fixture.route)
        page.goto(ORIGIN + "/")
        page.wait_for_function(
            "() => (document.getElementById('conversationChipDepth')||{})"
            ".textContent !== ''")
        page.locator(".composer-tier-trigger").click()
        depth = page.locator("#conversationDepth")
        expect(depth).to_be_visible()
        expect(depth).to_have_value("normal")
        expect(depth.locator("option:checked")).to_have_text("보통")


class NoDepthComposer(Composer):
    def options(self, tier):
        return [{"ref": None, "basis": "fixture-basis-a", "label": None,
                 "depth_default": None, "depth_choices": [],
                 "input_default": None, "input_max": None}]


def test_depth_unsupported_model_shows_guidance_not_an_empty_select():
    fixture = NoDepthComposer()
    with sync_playwright() as playwright, playwright.chromium.launch(headless=True) as browser:
        page = browser.new_page(viewport={"width": 1440, "height": 900}, service_workers="block")
        page.route("**/*", fixture.route)
        page.goto(ORIGIN + "/")
        page.wait_for_timeout(2500)
        page.locator(".composer-tier-trigger").click()
        expect(page.locator("#conversationDepthUnsupported")).to_be_visible()
        expect(page.locator("#conversationDepthUnsupported")).to_contain_text("생각 깊이")
        expect(page.locator("#conversationDepth")).to_be_hidden()


class AdminProbeComposer(Composer):
    def route(self, route):
        if urlsplit(route.request.url).path == "/api/b66/admin/me":
            return route.fulfill(json={"ok": True, "state": "admin", "admin": True})
        return super().route(route)


def test_administrator_chip_banner_and_truth():
    fixture = AdminProbeComposer()
    with sync_playwright() as playwright, playwright.chromium.launch(headless=True) as browser:
        page = browser.new_page(viewport={"width": 1440, "height": 900}, service_workers="block")
        page.route("**/*", fixture.route)
        page.goto(ORIGIN + "/")
        page.wait_for_function(
            "() => document.querySelector('.composer-tier-trigger span:first-child')"
            "?.textContent === '관리자'", timeout=15000)
        page.locator(".composer-tier-trigger").click()
        banner = page.locator("[data-my-grade]")
        expect(banner).to_contain_text("관리자예요")
        expect(banner).not_to_contain_text("Max 등급이에요")
        assert page.evaluate("document.querySelector('[data-mode-truth]')?.hidden === true") is True
        page.evaluate("window.PadiemTierSelection.set('free')")
        page.wait_for_function(
            "() => document.querySelector('.composer-tier-trigger span:first-child')"
            "?.textContent === '관리자 → Free'", timeout=15000)


def test_administrator_popover_shows_grade_picker_and_two_line_banner():
    # #9601 follow-up: administrators pick the grade in the popover; the
    # banner is administrator-only in two lines; model/depth sit under the
    # grade list; the BYOK entry is one link-style action at the bottom.
    fixture = AdminProbeComposer()
    with sync_playwright() as playwright, playwright.chromium.launch(headless=True) as browser:
        page = browser.new_page(viewport={"width": 1440, "height": 900}, service_workers="block")
        page.route("**/*", fixture.route)
        page.goto(ORIGIN + "/")
        page.wait_for_function(
            "() => document.querySelector('.composer-tier-trigger span:first-child')"
            "?.textContent === '관리자'", timeout=15000)
        page.locator(".composer-tier-trigger").click()
        expect(page.locator("[data-mode-title]")).to_have_text("모델 · 생각 깊이")
        expect(page.locator("[data-mode-description]")).to_be_hidden()
        banner = page.locator("[data-my-grade]")
        expect(banner).to_contain_text("관리자예요.")
        expect(banner).to_contain_text("등록된 모든 모델과 생각 깊이를 고를 수 있어요.")
        assert page.evaluate(
            "() => document.querySelector('[data-my-grade]').innerText.split('\\n')") == [
                "관리자예요.", "등록된 모든 모델과 생각 깊이를 고를 수 있어요."]
        # #9637: the five grade cards are replaced by one "등급" dropdown.
        grade_list = page.locator(".mode-option-list")
        expect(grade_list).to_be_hidden()
        grade_select = page.locator("#modeAdminGradeSelect")
        expect(grade_select).to_be_visible()
        assert page.evaluate(
            "() => [...document.querySelectorAll('#modeAdminGradeSelect option')]"
            ".map((o) => o.value)") == ["free", "plus", "pro", "max", "admin"]
        assert page.evaluate(
            "() => document.querySelector('[data-admin-grade-row]')?.innerText.trim()").startswith("등급")
        assert page.evaluate(
            "() => { const list = document.querySelector('.mode-option-list');"
            " const root = document.getElementById('conversationModelOptions');"
            " return list.nextElementSibling === root; }") is True
        link = page.locator("#modeByokSettingsLink")
        # #9637: this fixture stores no key, so the one line is key registration.
        expect(link).to_have_text("설정에서 키 등록 →")
        assert page.evaluate(
            "() => { const el = document.getElementById('modeByokSettingsLink');"
            " const cs = getComputedStyle(el);"
            " return cs.backgroundColor === 'rgba(0, 0, 0, 0)' && cs.borderTopWidth === '0px'; }") is True
        # Picking a lower grade keeps the administrator lane label.
        grade_select.select_option("pro")
        page.wait_for_function(
            "() => document.querySelector('.composer-tier-trigger span:first-child')"
            "?.textContent === '관리자 → Pro'", timeout=15000)

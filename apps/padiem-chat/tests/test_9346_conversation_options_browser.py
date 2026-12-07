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
        rows = [{"ref": "fixture-ref-a", "basis": "fixture-basis-a", "label": "시험 모델 하나",
                 "depth_default": "normal", "depth_choices": ["normal"] if self.fixed else ["off", "normal", "deep"],
                 "input_default": 800, "input_max": 800 if self.fixed else 2400}]
        if not self.fixed:
            rows.append({**rows[0], "ref": "fixture-ref-b", "basis": "fixture-basis-b", "label": "시험 모델 둘"})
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
            return route.fulfill(json={"tier": tier, "models": self.options(tier), "selection": selection})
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
        # #9556: 모델 고르기는 칩 팝오버 안에 있다. 넓은 화면에서는 모델 칩을,
        # 폰(620px 이하)에서는 칩이 하나뿐이므로 등급 칩을 누른다. 칩 글자가
        # 채워진 뒤(첫 display 이후) 누른다 — 그 전에는 팝오버가 아직 비어 있다.
        page.wait_for_function(
            "() => (document.getElementById('conversationModelTriggerLabel')||{})"
            ".textContent !== ''")
        trigger = page.locator("#conversationModelTrigger")
        if trigger.is_visible():
            trigger.click()
        else:
            page.locator(".composer-tier-trigger").click()
        expect(controls).to_be_visible()
        model = controls.locator("#conversationModel")
        depth = controls.locator("#conversationDepth")
        length = controls.locator("#conversationInputLength")
        model.select_option("fixture-ref-b")
        depth.select_option("deep")
        length.fill("1600")
        length.press("Tab")
        expect(controls.get_by_text("답이 느리고 사용량이 더 들어요.")).to_be_visible()
        page.locator("#messageInput").fill("시험 대화에만 모델과 입력 길이를 적용해 주세요.")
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
            "() => (document.getElementById('conversationModelTriggerLabel')||{})"
            ".textContent !== ''")
        page.locator("#conversationModelTrigger").click()  # #9556: 칩 팝오버 안에서 고른다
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

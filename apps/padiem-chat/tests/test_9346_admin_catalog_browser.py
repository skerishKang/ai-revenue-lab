"""Browser coverage for the B14 administrator registration form using synthetic data."""
from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from _support.admin_models_browser import static_asset

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import expect, sync_playwright


ORIGIN = "https://chat.test"
PROVIDER = "fixture-provider"
MODEL_ID = PROVIDER + "/fixture-model"
SLOT = "PADIEM_B14_CREDENTIAL_01"
KEY = "fixture-credential-for-browser-q7rw"
STATIC = {
    "/admin-models.html": "text/html",
    "/padiem-tokens.css": "text/css",
    "/admin-models.css": "text/css",
    "/admin-theme.css": "text/css",
    "/credential-slots.css": "text/css",
    "/admin-model-ext.css": "text/css",
    "/admin-frame.css": "text/css",
    "/conversation-model-options.css": "text/css",
    "/admin-view-only.css": "text/css",
    "/admin-models.js": "application/javascript",
    "/admin-model-ext.js": "application/javascript",
    "/admin-view-only.js": "application/javascript",
    "/admin-conversation-options.js": "application/javascript",
}


class ConsoleFixture:
    def __init__(self):
        self.providers = {}
        self.models = {}
        self.configured = False
        self.probes = 0

    def route(self, route):
        path = urlsplit(route.request.url).path
        if path in STATIC:
            return route.fulfill(content_type=STATIC[path], body=static_asset(path))
        if path == "/api/admin/models/me":
            return route.fulfill(json={"ok": True, "admin": True, "write_enabled": False})
        if path == "/api/admin/models/snapshot":
            return route.fulfill(json=self.snapshot())
        if path == "/api/admin/models/routes":
            return route.fulfill(json={"ok": True, "routes": [], "static": {}, "write_enabled": False})
        if not path.startswith("/api/admin/model-admin/"):
            return route.fulfill(status=404)
        endpoint = path.rsplit("/", 1)[-1]
        if route.request.method == "POST":
            assert route.request.header_value("origin") == ORIGIN
        data = route.request.post_data_json if route.request.method == "POST" else {}
        return route.fulfill(json={"ok": True, **self.handle(endpoint, data)})

    def snapshot(self):
        rows = [{
            "model_id": row["id"], "name": row["display_name"], "provider_id": row["provider_id"],
            "b14_enabled": row["enabled"], "owner_excluded": False, "capabilities": ["chat"],
            "visible_tiers": row["visible_tiers"], "default_candidate": row["default_candidate"],
        } for row in self.models.values()]
        return {"ok": True, "mode": "read_only", "write_enabled": False, "products": {}, "b14": {
            "complete_registration_inventory": True, "registered_models": rows,
            "models": [row for row in rows if row["b14_enabled"]],
        }}

    def handle(self, endpoint, data):
        if endpoint == "registry":
            return {
                "providers": list(self.providers.values()), "models": list(self.models.values()),
                "retired_models": [], "slot_usage": [{
                    "slot_number": 1, "configured": self.configured, "providers": len(self.providers),
                }],
            }
        if endpoint == "audit":
            return {"entries": [], "next_cursor": None}
        if endpoint == "credential-write":
            assert data == {"slot_number": 1, "value": KEY}
            self.configured = True
            return {"slot_number": 1, "slot": SLOT, "configured": True}
        if endpoint == "provider-apply":
            row = data["provider"]
            assert row["credential_binding_name"] == SLOT and row["wire_format"] == "chat_completions"
            self.providers[row["provider_id"]] = row
            return {"provider_id": row["provider_id"], "provider_count": len(self.providers)}
        if endpoint == "model-probe":
            self.probes += 1
            probe = {"probe": {"status": "PASS", "latency_ms": 42}, "registered": "model_id" in data}
            return probe if "model_id" in data else {**probe, "probe_id": "fixture-probe", "expires_in": 600}
        if endpoint == "model-apply":
            if "model_id" in data:
                self.models[data["model_id"]]["enabled"] = data["enabled"]
                return {"model": self.models[data["model_id"]], "model_count": 1}
            model = {"id": MODEL_ID, **data["model"]}
            if MODEL_ID not in self.models:
                assert data["probe_id"] == "fixture-probe"
            self.models[MODEL_ID] = model
            return {"model": model, "model_count": 1}
        raise AssertionError("unexpected administrator request: " + endpoint)


def _capture(page, name, width):
    target = os.getenv("B14_ADMIN_CAPTURE_DIR")
    if target:
        path = Path(target)
        path.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=path / f"{name}-{width}.png", full_page=True, animations="disabled")


@pytest.mark.parametrize("width", [1440, 390])
def test_administrator_registers_edits_and_turns_off_a_grade_model(width):
    with sync_playwright() as playwright, playwright.chromium.launch(headless=True) as browser:
        page = browser.new_page(viewport={"width": width, "height": 880})
        fixture = ConsoleFixture()
        page.route("**/*", fixture.route)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(ORIGIN + "/admin-models.html")

        page.get_by_role("tab", name="키 슬롯", exact=True).click()
        key = page.get_by_label("슬롯 1 새 키 값", exact=True)
        key.fill(KEY)
        page.locator('button[data-slot-save="1"]').click()
        expect(page.locator("#slotResult")).to_contain_text("설정됨")
        expect(key).to_have_value("")
        assert KEY not in page.content() and KEY[-4:] not in page.content()

        page.get_by_role("tab", name="프로바이더").click()
        page.locator("#providerNameInput").fill("시험 프로바이더")
        page.locator("#providerIdInput").fill(PROVIDER)
        page.locator("#providerOriginInput").fill("https://provider.example/v1")
        page.locator("#providerSlotSelect").select_option(SLOT)
        page.get_by_role("button", name="프로바이더 저장").click()
        expect(page.locator("#providerBody")).to_contain_text("시험 프로바이더")
        expect(page.locator(".work-grid")).to_be_hidden()
        expect(page.locator("#providerSlotSelect").locator("option:checked")).to_contain_text("설정됨")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        _capture(page, "provider", width)

        page.get_by_role("button", name="모델 등록으로 이동").click()
        expect(page.locator("#modelProviderSelect")).to_have_value(PROVIDER)
        page.locator("#modelUpstreamInput").fill("fixture-model")
        page.locator("#modelDisplayNameInput").fill("시험 모델")
        page.get_by_role("checkbox", name="Plus", exact=True).check()
        page.get_by_role("checkbox", name="관리자", exact=True).check()
        page.get_by_role("checkbox", name="기본 후보로 표시").check()
        expect(page.locator("#modelApplyBtn")).to_be_disabled()
        page.locator("#modelProbeBtn").click()
        expect(page.locator("#modelResult")).to_contain_text("시험 성공 · 42 ms")
        expect(page.locator("#modelApplyBtn")).to_be_enabled()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        _capture(page, "model", width)
        page.locator("#modelApplyBtn").click()
        expect(page.locator("#modelAdminBody")).to_contain_text("Plus · 관리자 · 기본 후보")

        page.get_by_role("tab", name="모델·정책").click()
        choices = page.locator("#modelList button")
        page.locator("#catalogGrade").select_option("plus")
        expect(choices).to_have_count(1)
        expect(choices.first).to_contain_text("시험 모델 · 기본 후보")
        page.locator("#catalogGrade").select_option("max")
        expect(choices).to_have_count(0)
        page.locator("#catalogGrade").select_option("admin")
        expect(choices).to_have_count(1)

        page.get_by_role("tab", name="모델 등록").click()
        model_row = page.locator("#modelAdminBody tr")
        model_row.get_by_role("button", name="수정").click()
        page.get_by_role("checkbox", name="Plus", exact=True).uncheck()
        page.get_by_role("checkbox", name="Max", exact=True).check()
        page.locator("#modelDisplayNameInput").fill("수정한 시험 모델")
        page.locator("#modelApplyBtn").click()
        expect(model_row).to_contain_text("수정한 시험 모델")
        model_row.get_by_role("button", name="시험 호출").click()
        expect(page.locator("#modelResult")).to_contain_text("시험 성공 · 42 ms")
        assert fixture.probes == 2

        page.get_by_role("tab", name="모델·정책").click()
        page.locator("#catalogGrade").select_option("max")
        expect(choices).to_have_count(1)
        page.locator("#catalogGrade").select_option("plus")
        expect(choices).to_have_count(0)
        page.get_by_role("tab", name="모델 등록").click()
        model_row.get_by_role("button", name="끄기").click()
        expect(model_row.get_by_role("button", name="시험 호출")).to_be_disabled()

        page.get_by_role("tab", name="모델·정책").click()
        page.locator("#catalogGrade").select_option("max")
        expect(choices).to_have_count(0)
        assert fixture.models[MODEL_ID]["enabled"] is False
        assert not errors
        assert KEY not in page.content() and KEY[-4:] not in page.content()

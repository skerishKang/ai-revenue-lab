"""#10261 관리자 모델 순서 화면 headless 브라우저 시험 (합성 이름만)."""
from __future__ import annotations

import copy
import http.server
import json
import re
import threading
from pathlib import Path
from urllib.parse import urlsplit

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

STATIC = Path(__file__).resolve().parents[1] / "static"
ORIGIN = "https://chat.test"

PROVIDER = "maker-x"
MODEL_A = PROVIDER + "/model-a"
MODEL_B = PROVIDER + "/model-b"
MODEL_C = PROVIDER + "/model-c"
MODEL_D = PROVIDER + "/model-d"
MODEL_OFF = PROVIDER + "/model-off"
GRADES = ("free", "plus", "pro", "max", "admin")

MODELS = [
    {"id": MODEL_A, "display_name": "모델 알파", "provider_name": "메이커 엑스",
     "provider_id": PROVIDER, "capabilities": ["chat"], "enabled": True},
    {"id": MODEL_B, "display_name": "모델 베타", "provider_name": "메이커 엑스",
     "provider_id": PROVIDER, "capabilities": ["chat"], "enabled": True},
    {"id": MODEL_C, "display_name": "모델 감마", "provider_name": "메이커 엑스",
     "provider_id": PROVIDER, "capabilities": ["chat", "image"], "enabled": True},
    {"id": MODEL_D, "display_name": "모델 델타", "provider_name": "메이커 엑스",
     "provider_id": PROVIDER, "capabilities": ["chat", "image"], "enabled": True},
    {"id": MODEL_OFF, "display_name": "모델 꺼짐", "provider_name": "메이커 엑스",
     "provider_id": PROVIDER, "capabilities": ["chat", "image"], "enabled": False},
]
DEFAULTS = {
    "free": {"order": [MODEL_A, MODEL_B], "image_order": [MODEL_C]},
    "plus": {"order": [MODEL_A, MODEL_B, MODEL_C], "image_order": []},
    "pro": {"order": [MODEL_B, MODEL_A], "image_order": [MODEL_C]},
    "max": {"order": [MODEL_C, MODEL_B], "image_order": [MODEL_C]},
    "admin": {"order": [MODEL_D, MODEL_A], "image_order": []},
}
STORED = {
    "free": {"order": [MODEL_A, MODEL_B], "disabled": [], "image_order": [MODEL_C]},
    "plus": {"order": [MODEL_A, MODEL_B, MODEL_C], "disabled": [], "image_order": []},
    "pro": {"order": [MODEL_B, MODEL_A], "disabled": [], "image_order": []},
    "max": {"order": [MODEL_C, MODEL_B], "disabled": [], "image_order": []},
    "admin": {"order": [MODEL_D, MODEL_A], "disabled": [], "image_order": []},
}
HISTORY = [{
    "at": "2026-12-21T00:30:00+00:00", "version": 1,
    "grades": {
        "free": {"order": [MODEL_B, MODEL_A], "disabled": [], "image_order": []},
        "plus": {"order": [MODEL_A, MODEL_B, MODEL_C], "disabled": [], "image_order": []},
    },
}]


def _model_row(row: dict) -> dict:
    return {
        **row, "context_window": 8192, "input_price_usd_per_1m": 0.0,
        "output_price_usd_per_1m": 0.0, "source": "synthetic",
        "source_checked_at": "2026-12-01",
    }


class Fixture:
    def __init__(self):
        self.role = "SUPER_ADMIN"
        self.version = 2
        self.status = "ok"
        self.reason = None
        self.stored = copy.deepcopy(STORED)
        self.skipped = []
        self.history = copy.deepcopy(HISTORY)
        self.legacy_routes = []
        self.force_conflict = False
        self.fail_order_get = False
        self.fail_save_code = None
        self.order_posts = []
        self.revert_posts = []
        self.legacy_calls = []
        self.order_get_count = 0
        self.models = [dict(row) for row in MODELS]
        self.slot_configured = True
        self.fail_registry = False

    def order_view(self) -> dict:
        effective = {}
        for grade in GRADES:
            value = self.stored.get(grade)
            if value:
                off = set(value.get("disabled") or [])
                effective[grade] = {
                    "order": [m for m in value["order"] if m not in off],
                    "image_order": list(value.get("image_order") or []),
                }
            else:
                effective[grade] = copy.deepcopy(DEFAULTS[grade])
        return {
            "ok": True, "version": self.version, "updated_at": "2026-12-22T00:00:00+00:00",
            "status": self.status, "reason": self.reason,
            "stored": copy.deepcopy(self.stored), "effective": effective,
            "defaults": copy.deepcopy(DEFAULTS), "history": copy.deepcopy(self.history),
            "skipped": copy.deepcopy(self.skipped),
        }

    def handle(self, route):
        path = urlsplit(route.request.url).path
        method = route.request.method
        def send(status, body):
            route.fulfill(status=status, content_type="application/json", body=json.dumps(body))
        if path == "/api/admin/session":
            return send(200, {"ok": True, "authenticated": True, "role": self.role,
                              "capabilities": {"admin_hub": True, "central_model_admin": True}})
        if path == "/api/admin/models/me":
            return send(200, {"ok": True, "admin": True, "write_enabled": False})
        if path == "/api/admin/models/snapshot":
            return send(200, {"ok": True, "mode": "read_only", "write_enabled": False,
                              "b14": {"scope": "owner_allowed", "complete_registration_inventory": False,
                                      "models": [{"model_id": MODEL_A, "name": "모델 알파"}]},
                              "products": {"central": {"status": "not_wired"}, "chat": {"status": "not_wired"},
                                           "claw": {"status": "not_wired"}, "b66": {"status": "not_wired"},
                                           "b14-router": {"status": "not_wired"}}})
        if path == "/api/admin/models/routes":
            return send(200, {"ok": True, "workspace": "padiem-global", "revision": 3,
                              "routes": copy.deepcopy(self.legacy_routes),
                              "static": {p: {t: {"primary_model_id": None, "fallback_model_id": None}
                                             for t in ("FREE", "PLUS", "PRO", "MAX")}
                                         for p in ("chat", "claw", "b66")},
                              "write_enabled": True, "runtime_enforced": True, "events": []})
        if path == "/api/admin/models/audit":
            return send(200, {"ok": True, "events": []})
        if path == "/api/admin/models/route-preview" and method == "POST":
            body = json.loads(route.request.post_data)
            self.legacy_calls.append(("preview", body))
            return send(200, {"ok": True, "applied": False, "persisted": False,
                              "runtime_enforced": True, "confirmation_receipt": "receipt-legacy-1"})
        if path == "/api/admin/models/route-apply" and method == "POST":
            body = json.loads(route.request.post_data)
            self.legacy_calls.append(("apply", body))
            self.legacy_routes = [r for r in self.legacy_routes
                                  if not (r["product"] == "chat" and r["tier"] == "PLUS")]
            return send(200, {"ok": True, "persisted": True, "runtime_enforced": True, "revision": 4})
        if path == "/api/admin/model-admin/registry":
            if self.fail_registry:
                return send(503, {"ok": False, "error": {"code": "b14_model_ops_unreachable"}})
            return send(200, {"ok": True, "providers": [{"provider_id": PROVIDER, "display_name": "메이커 엑스",
                                                         "enabled": True, "credential_source": "platform_secret",
                                                         "credential_binding_name": "PADIEM_B14_CREDENTIAL_01",
                                                         "base_origin": "https://maker.example.test"}],
                              "slot_usage": [{"slot_number": 1, "configured": self.slot_configured}],
                              "models": [_model_row(row) for row in self.models],
                              "retired_models": [], "conversation_model_selection": {},
                              "groups": {"plus": [], "pro": [], "max": []}})
        if path == "/api/admin/model-admin/audit":
            return send(200, {"ok": True, "entries": []})
        if path == "/api/admin/credential-slots":
            return send(200, {"ok": True, "registry": "ok", "slots": [],
                              "ledger": {"state": "bound", "error_window_hours": 168}})
        if path == "/api/admin/model-admin/model-order" and method == "GET":
            self.order_get_count += 1
            if self.fail_order_get:
                return send(503, {"ok": False, "error": {"code": "b14_model_ops_unreachable"}})
            return send(200, self.order_view())
        if path == "/api/admin/model-admin/model-order" and method == "POST":
            body = json.loads(route.request.post_data)
            self.order_posts.append(body)
            if self.force_conflict:
                self.force_conflict = False
                return send(409, {"ok": False, "error": {"code": "model_order_version_conflict"}})
            if self.fail_save_code:
                code = self.fail_save_code
                self.fail_save_code = None
                return send(503, {"ok": False, "error": {"code": code}})
            if body.get("expected_version") != self.version:
                return send(409, {"ok": False, "error": {"code": "model_order_version_conflict"}})
            if body.get("recover"):
                self.status = "ok"
                self.reason = None
                self.history = []
                self.stored = {}
            merged = copy.deepcopy(self.stored)
            for grade, value in body.get("grades", {}).items():
                if value is None:
                    merged.pop(grade, None)
                else:
                    merged[grade] = copy.deepcopy(value)
            old = copy.deepcopy(self.stored)
            self.history = list(self.history) + [{
                "at": "2026-12-22T01:00:00+00:00", "version": self.version,
                "grades": {g: v for g, v in old.items()},
            }]
            self.stored = merged
            self.version += 1
            self.skipped = []
            return send(200, self.order_view())
        if path == "/api/admin/model-admin/model-order/revert" and method == "POST":
            body = json.loads(route.request.post_data)
            self.revert_posts.append(body)
            if body.get("expected_version") != self.version:
                return send(409, {"ok": False, "error": {"code": "model_order_version_conflict"}})
            target = next((e for e in self.history if e["version"] == body.get("history_version")), None)
            if target is None:
                return send(404, {"ok": False, "error": {"code": "model_order_history_missing"}})
            self.history = list(self.history) + [{
                "at": "2026-12-22T01:10:00+00:00", "version": self.version,
                "grades": copy.deepcopy(self.stored),
            }]
            self.stored = copy.deepcopy(target["grades"])
            self.version += 1
            return send(200, self.order_view())
        if path.startswith("/api/"):
            return send(200, {"ok": True})
        return route.continue_()


class _Server:
    def __init__(self):
        class Handler(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, directory=str(STATIC), **kwargs)

            def log_message(self, *args):
                pass

        self.web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.web.serve_forever, daemon=True).start()

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.web.server_address[1]}"

    def shutdown(self):
        self.web.shutdown()


def _open(browser, fixture: Fixture, *, theme=None, width=1280):
    ctx = browser.new_context(viewport={"width": width, "height": 1000},
                              locale="ko-KR", reduced_motion="reduce")
    page = ctx.new_page()
    page.add_init_script("window.confirm = () => true;")
    page.route(re.compile(r".*/api/.*$"), fixture.handle)
    query = f"?theme={theme}" if theme else ""
    page.goto(_SERVER.base + f"/admin-models.html{query}",
              wait_until="domcontentloaded")
    page.locator(".model-order-grade").first.wait_for(state="visible", timeout=15000)
    return ctx, page


_SERVER = None


@pytest.fixture(scope="module", autouse=True)
def _server():
    global _SERVER
    _SERVER = _Server()
    yield _SERVER
    _SERVER.shutdown()


pytestmark = pytest.mark.skipif(sync_playwright is None, reason="playwright not installed")


def _card(page, grade):
    return page.locator(f'.model-order-grade[data-grade="{grade}"]')


def _item(page, grade, model_id):
    return _card(page, grade).locator(f'.model-order-list li.model-order-item:has(code:text-is("{model_id}"))').first


def _order_codes(page, grade):
    return _card(page, grade).locator(".model-order-list li.model-order-item code").all_inner_texts()


def _click_and_confirm(page, selector):
    page.locator(selector).click()
    page.locator("#modelOrderConfirm").wait_for(state="visible")
    assert "다음 질문부터 바로 적용됩니다" in page.locator("#modelOrderConfirm").inner_text()
    page.locator("#modelOrderConfirmApply").click()
    page.wait_for_timeout(200)


def test_move_up_and_save_sends_the_new_order_and_keeps_focus():
    fixture = Fixture()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            second = _item(page, "free", MODEL_B)
            second.get_by_role("button", name="모델 베타 위로 옮기기").click()
            codes = _order_codes(page, "free")
            assert codes == [MODEL_B, MODEL_A]
            active = page.evaluate("document.activeElement && document.activeElement.getAttribute('aria-label')")
            assert active and "모델 베타" in active
            _click_and_confirm(page, "#modelOrderSaveBtn")
            assert fixture.order_posts, "no POST"
            post = fixture.order_posts[-1]
            assert post["expected_version"] == 2
            assert post["grades"] == {"free": {"order": [MODEL_B, MODEL_A], "disabled": [], "image_order": [MODEL_C]}}
            assert "저장했습니다. 다음 질문부터 바로 적용됩니다" in page.locator("#modelOrderNotice").inner_text()
            ctx.close()
        finally:
            browser.close()


def test_temporarily_disable_and_enable_and_zero_enabled_warning():
    fixture = Fixture()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            _item(page, "free", MODEL_A).get_by_role("button", name="모델 알파 잠시 끄기").click()
            assert "꺼짐" in _item(page, "free", MODEL_A).inner_text()
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 잠시 끄기").click()
            assert "켜진 모델이 하나 이상 있어야 저장할 수 있습니다" in _card(page, "free").inner_text()
            assert page.locator("#modelOrderSaveBtn").is_disabled()
            _item(page, "free", MODEL_A).get_by_role("button", name="모델 알파 켜기").click()
            assert not page.locator("#modelOrderSaveBtn").is_disabled()
            _click_and_confirm(page, "#modelOrderSaveBtn")
            post = fixture.order_posts[-1]
            assert post["grades"]["free"]["disabled"] == [MODEL_B]
            assert post["grades"]["free"]["order"] == [MODEL_A, MODEL_B]
            ctx.close()
        finally:
            browser.close()


def test_apply_same_order_to_all_grades_shows_each_grade_then_saves():
    fixture = Fixture()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 위로 옮기기").click()
            _card(page, "free").get_by_role("button", name=re.compile("모든 등급에 똑같이 적용")).click()
            confirm = page.locator("#modelOrderConfirm")
            confirm.wait_for(state="visible")
            assert confirm.locator(".model-order-diff-grade").count() == 5
            assert "다음 질문부터 바로 적용됩니다" in confirm.inner_text()
            page.locator("#modelOrderConfirmApply").click()
            page.wait_for_timeout(200)
            post = fixture.order_posts[-1]
            assert set(post["grades"]) == set(GRADES)
            for grade in GRADES:
                assert post["grades"][grade]["order"] == [MODEL_B, MODEL_A]
            ctx.close()
        finally:
            browser.close()


def test_image_order_can_be_added_and_reordered():
    fixture = Fixture()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            images = _card(page, "plus").locator(".model-order-images")
            images.locator("summary").click()
            select = images.locator('select[data-role="image-add-select"]')
            options = select.locator("option").all_inner_texts()
            assert any(MODEL_C in item for item in options) and any(MODEL_D in item for item in options)
            assert not any(MODEL_A in item for item in options)
            select.select_option(MODEL_C)
            images.locator('button[data-action="image-add"]').click()
            _card(page, "plus").locator(".model-order-images").locator("summary").click()
            select = _card(page, "plus").locator('select[data-role="image-add-select"]')
            select.select_option(MODEL_D)
            _card(page, "plus").locator('button[data-action="image-add"]').click()
            _card(page, "plus").locator(".model-order-images").locator("summary").click()
            _item_image = _card(page, "plus").locator(".model-order-image-list li.model-order-item")
            assert _item_image.locator("code").all_text_contents() == [MODEL_C, MODEL_D]
            _card(page, "plus").locator(".model-order-images").get_by_role(
                "button", name="모델 델타 사진용 순서 위로 옮기기").click()
            codes = _card(page, "plus").locator(".model-order-image-list li.model-order-item code").all_text_contents()
            assert codes == [MODEL_D, MODEL_C]
            _click_and_confirm(page, "#modelOrderSaveBtn")
            assert fixture.order_posts[-1]["grades"]["plus"]["image_order"] == [MODEL_D, MODEL_C]
            ctx.close()
        finally:
            browser.close()


def test_revert_shows_kst_time_and_before_after_then_reverts():
    fixture = Fixture()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            page.locator("#modelOrderHistory summary").click()
            history = page.locator("#modelOrderHistoryBody")
            text = history.text_content()
            assert "2026-12-21 09:30 KST" in text
            history.locator('button[data-action="revert"]').first.click()
            confirm = page.locator("#modelOrderConfirm")
            confirm.wait_for(state="visible")
            assert confirm.locator(".model-order-diff-grade").count() == 5
            assert "되돌리면 다음 질문부터 바로 적용됩니다" in confirm.inner_text()
            page.locator("#modelOrderConfirmApply").click()
            page.wait_for_timeout(200)
            assert fixture.revert_posts and fixture.revert_posts[-1] == {
                "expected_version": 2, "history_version": 1}
            assert "이전 순서로 되돌렸습니다" in page.locator("#modelOrderNotice").inner_text()
            ctx.close()
        finally:
            browser.close()


def test_conflict_keeps_draft_and_reload_is_explicit():
    fixture = Fixture()
    fixture.force_conflict = True
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 위로 옮기기").click()
            _click_and_confirm(page, "#modelOrderSaveBtn")
            notice = page.locator("#modelOrderNotice")
            assert "그사이 순서가 바뀌었습니다. 새로 불러온 뒤 다시 바꿔 주세요" in notice.inner_text()
            assert "바꾸던 내용은 그대로 남아 있습니다" in notice.inner_text()
            codes = _order_codes(page, "free")
            assert codes == [MODEL_B, MODEL_A]
            before = fixture.order_get_count
            notice.get_by_role("button", name="새로 불러오기").click()
            page.wait_for_timeout(250)
            assert fixture.order_get_count > before
            codes = _order_codes(page, "free")
            assert codes == [MODEL_A, MODEL_B]
            ctx.close()
        finally:
            browser.close()


def test_retired_skipped_models_are_announced():
    fixture = Fixture()
    fixture.skipped = [{"grade": "free", "model_id": "maker-x/retired-model", "reason": "model_not_registered"}]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            text = page.locator("#modelOrderNotice").inner_text()
            assert "건너뛴 모델이 있습니다" in text
            assert "maker-x/retired-model" in text
            ctx.close()
        finally:
            browser.close()


def test_corrupt_file_recovery_needs_extra_confirmation():
    fixture = Fixture()
    fixture.status = "unreadable"
    fixture.reason = "model_order_unreadable"
    fixture.stored = {}
    fixture.version = 0
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx = browser.new_context(viewport={"width": 1280, "height": 1000}, locale="ko-KR")
            page = ctx.new_page()
            dialogs = []
            accept_dialog = [False]
            page.on("dialog", lambda d: (dialogs.append(d.message),
                                         d.accept() if accept_dialog[0] else d.dismiss()))
            page.route(re.compile(r".*/api/.*$"), fixture.handle)
            page.goto(_SERVER.base + "/admin-models.html", wait_until="domcontentloaded")
            page.locator(".model-order-grade").first.wait_for(state="visible", timeout=15000)
            notice = page.locator("#modelOrderNotice")
            assert "저장된 순서 파일이 깨져 있습니다" in notice.inner_text()
            notice.get_by_role("button", name="기본 순서로 복구 저장").click()
            confirm = page.locator("#modelOrderConfirm")
            confirm.wait_for(state="visible")
            assert "깨진 순서 파일은 옆에 이름을 바꿔 남기고" in confirm.inner_text()
            page.locator("#modelOrderConfirmApply").click()
            page.wait_for_timeout(150)
            assert dialogs and "깨진 순서 파일" in dialogs[0]
            assert fixture.order_posts == []
            accept_dialog[0] = True
            page.locator("#modelOrderConfirmApply").click()
            page.wait_for_timeout(200)
            assert fixture.order_posts[-1]["recover"] is True
            assert fixture.order_posts[-1]["expected_version"] == 0
            ctx.close()
        finally:
            browser.close()


def test_server_unreachable_is_not_shown_as_default_order():
    fixture = Fixture()
    fixture.fail_order_get = True
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx = browser.new_context(viewport={"width": 1280, "height": 1000}, locale="ko-KR")
            page = ctx.new_page()
            page.route(re.compile(r".*/api/.*$"), fixture.handle)
            page.goto(_SERVER.base + "/admin-models.html", wait_until="domcontentloaded")
            page.locator("#modelOrderNotice").wait_for(state="visible", timeout=15000)
            body = page.locator("#modelOrderPanel").inner_text()
            assert "기본 순서를 쓰고 있습니다" not in body
            assert "불러오지 못했습니다" in body
            assert page.locator("#modelOrderSaveBtn").is_disabled()
            ctx.close()
        finally:
            browser.close()


def test_registry_status_shows_default_order_message():
    fixture = Fixture()
    fixture.status = "registry"
    fixture.stored = {}
    fixture.version = 0
    fixture.history = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            assert "기본 순서를 쓰고 있습니다" in page.locator("#modelOrderPanel").inner_text()
            assert page.locator("#modelOrderSaveBtn").is_disabled()
            ctx.close()
        finally:
            browser.close()


def test_legacy_route_row_warns_and_can_be_cleared():
    fixture = Fixture()
    fixture.legacy_routes = [{"product": "chat", "tier": "PLUS", "primary_model_id": MODEL_A,
                              "fallback_model_id": None, "enabled": True}]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            card = _card(page, "plus")
            assert "옛 설정이 우선하고 있습니다" in card.inner_text()
            card.get_by_role("button", name="옛 설정 해제").click()
            page.wait_for_timeout(250)
            assert fixture.legacy_calls[0] == ("preview", {"product": "chat", "tier": "PLUS", "action": "reset"})
            assert fixture.legacy_calls[1][0] == "apply"
            assert "옛 실행 경로 설정을 해제했습니다" in page.locator("#modelOrderNotice").inner_text()
            assert "옛 설정이 우선하고 있습니다" not in _card(page, "plus").inner_text()
            ctx.close()
        finally:
            browser.close()


def test_view_only_admin_can_see_but_not_change():
    fixture = Fixture()
    fixture.role = "VIEW_ONLY"
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            page.wait_for_timeout(250)
            assert "보기 전용 계정" in page.locator("body").inner_text()
            assert _card(page, "free").locator(".model-order-list li.model-order-item").count() == 2
            assert page.locator("#modelOrderSaveBtn").is_disabled()
            assert _item(page, "free", MODEL_A).get_by_role("button", name="모델 알파 잠시 끄기").is_disabled()
            assert _card(page, "free").get_by_role("button", name=re.compile("모든 등급에 똑같이 적용")).is_disabled()
            ctx.close()
        finally:
            browser.close()


def test_ranks_show_on_cards_confirm_and_history_and_disabled_models_are_unnumbered():
    fixture = Fixture()
    fixture.stored["free"]["image_order"] = [MODEL_A, MODEL_C]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            card = _card(page, "free")
            ranks = card.locator(".model-order-rank").all_text_contents()
            assert ranks == ["1순위", "2순위", "1순위", "2순위"]
            first_item = card.locator(".model-order-list li.model-order-item").first
            assert "1순위" in first_item.inner_text()
            assert first_item.locator(".model-order-rank").get_attribute("aria-hidden") is None
            _item(page, "free", MODEL_A).get_by_role("button", name="모델 알파 잠시 끄기").click()
            ranks = _card(page, "free").locator(".model-order-list .model-order-rank").all_text_contents()
            assert ranks == ["꺼짐", "1순위"]
            image_ranks = _card(page, "free").locator(".model-order-image-list .model-order-rank").all_text_contents()
            assert image_ranks == ["꺼짐", "1순위"]
            page.locator("#modelOrderSaveBtn").click()
            confirm = page.locator("#modelOrderConfirm")
            confirm.wait_for(state="visible")
            text = confirm.inner_text()
            assert "꺼짐 모델 알파" in text and "1순위 모델 베타" in text
            assert "1순위 모델 감마" in text  # image order rank
            page.locator("#modelOrderConfirmCancel").click()
            page.locator("#modelOrderHistory summary").click()
            history_text = page.locator("#modelOrderHistoryBody").inner_text()
            assert "1순위 모델 베타" in history_text and "2순위 모델 알파" in history_text
            ctx.close()
        finally:
            browser.close()


def test_apply_all_confirm_uses_server_initial_and_marks_unchanged():
    fixture = Fixture()
    fixture.stored["pro"]["image_order"] = [MODEL_C]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 위로 옮기기").click()
            _card(page, "free").get_by_role("button", name=re.compile("모든 등급에 똑같이 적용")).click()
            confirm = page.locator("#modelOrderConfirm")
            confirm.wait_for(state="visible")
            free_block = confirm.locator('.model-order-diff-grade:has(h4:text-is("Free"))')
            before_col = free_block.locator(".model-order-diff-col").first
            assert "1순위 모델 알파" in before_col.inner_text()
            assert "2순위 모델 베타" in before_col.inner_text()
            pro_block = confirm.locator('.model-order-diff-grade:has(h4:text-is("Pro"))')
            assert "바뀌지 않음" in pro_block.inner_text()
            ctx.close()
        finally:
            browser.close()


def test_revert_confirm_uses_server_initial_as_before_even_with_draft():
    fixture = Fixture()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 위로 옮기기").click()
            page.locator("#modelOrderHistory summary").click()
            page.locator("#modelOrderHistoryBody button[data-action='revert']").first.click()
            confirm = page.locator("#modelOrderConfirm")
            confirm.wait_for(state="visible")
            assert "저장하지 않은 바꾼 내용은 되돌리기로 사라집니다" in confirm.inner_text()
            free_block = confirm.locator('.model-order-diff-grade:has(h4:text-is("Free"))')
            before_col = free_block.locator(".model-order-diff-col").first
            assert "1순위 모델 알파" in before_col.inner_text()
            ctx.close()
        finally:
            browser.close()


def test_disabled_model_is_not_selectable_and_key_missing_is_shown():
    fixture = Fixture()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            select = _card(page, "free").locator('select[data-role="add-select"]')
            option = select.locator(f'option[value="{MODEL_OFF}"]')
            assert option.count() == 1
            assert option.evaluate("el => el.disabled") is True
            assert "등록부에서 사용 안 함" in option.inner_text()
            assert "키 없음" not in _card(page, "free").inner_text()
            ctx.close()
            fixture2 = Fixture()
            fixture2.slot_configured = False
            ctx, page = _open(browser, fixture2)
            assert "키 없음" in _card(page, "free").inner_text()
            select = _card(page, "free").locator('select[data-role="add-select"]')
            option = select.locator(f'option[value="{MODEL_C}"]')
            assert "키 없음" in option.inner_text()
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 위로 옮기기").click()
            assert not page.locator("#modelOrderSaveBtn").is_disabled()
            ctx.close()
        finally:
            browser.close()


def test_history_is_newest_first_and_marks_the_immediately_previous():
    fixture = Fixture()
    fixture.history = [
        {"at": "2026-12-20T00:00:00+00:00", "version": 0,
         "grades": {"free": {"order": [MODEL_A, MODEL_B], "disabled": [], "image_order": []}}},
        {"at": "2026-12-21T00:30:00+00:00", "version": 1,
         "grades": {"free": {"order": [MODEL_B, MODEL_A], "disabled": [], "image_order": []}}},
    ]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            page.locator("#modelOrderHistory summary").click()
            items = page.locator("#modelOrderHistoryBody .model-order-history-item")
            assert items.count() == 2
            first = items.nth(0).inner_text()
            second = items.nth(1).inner_text()
            assert "2026-12-21 09:30 KST" in first and "바로 전" in first
            assert "2026-12-20 09:00 KST" in second and "바로 전" not in second
            ctx.close()
        finally:
            browser.close()


def test_registry_load_failure_is_announced_and_retryable():
    fixture = Fixture()
    fixture.fail_registry = True
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            notice = page.locator("#modelOrderNotice")
            assert "모델 목록을 불러오지 못했습니다" in notice.inner_text()
            assert _card(page, "free").locator('button[data-action="add"]').is_disabled()
            fixture.fail_registry = False
            notice.get_by_role("button", name="모델 목록 다시 불러오기").click()
            page.wait_for_timeout(250)
            assert "모델 목록을 불러오지 못했습니다" not in page.locator("#modelOrderNotice").inner_text()
            assert "모델 알파" in _card(page, "free").inner_text()
            ctx.close()
        finally:
            browser.close()


def test_reasons_are_plain_korean_and_unknown_codes_are_not_shown():
    fixture = Fixture()
    fixture.skipped = [
        {"grade": "free", "model_id": "maker-x/old-model", "reason": "model_not_registered"},
        {"grade": "plus", "model_id": "maker-x/odd-model", "reason": "weird_future_reason"},
    ]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            text = page.locator("#modelOrderNotice").inner_text()
            assert "등록부에서 찾을 수 없음" in text and "확인이 필요한 이유" in text
            assert "model_not_registered" not in text and "weird_future_reason" not in text
            ctx.close()
            fixture2 = Fixture()
            fixture2.status = "unreadable"
            fixture2.reason = "model_order_unreadable"
            fixture2.stored = {}
            fixture2.version = 0
            ctx, page = _open(browser, fixture2)
            text = page.locator("#modelOrderNotice").inner_text()
            assert "저장 파일을 읽지 못했습니다" in text
            assert "model_order_unreadable" not in text
            ctx.close()
            fixture3 = Fixture()
            fixture3.fail_save_code = "brand_new_code"
            ctx, page = _open(browser, fixture3)
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 위로 옮기기").click()
            _click_and_confirm(page, "#modelOrderSaveBtn")
            text = page.locator("#modelOrderNotice").inner_text()
            assert "확인이 필요한 이유" in text and "brand_new_code" not in text
            ctx.close()
        finally:
            browser.close()


def test_draft_survives_catalog_change_and_warns_if_server_order_changed():
    fixture = Fixture()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 위로 옮기기").click()
            fixture.version = 5
            fixture.models.append(_model_row({
                "id": PROVIDER + "/model-new", "display_name": "모델 새것",
                "provider_name": "메이커 엑스", "provider_id": PROVIDER,
                "capabilities": ["chat"], "enabled": True,
            }))
            page.evaluate("window.dispatchEvent(new CustomEvent('padiem:b14-catalog-change'))")
            page.wait_for_timeout(300)
            assert _order_codes(page, "free") == [MODEL_B, MODEL_A]
            notice = page.locator("#modelOrderNotice").inner_text()
            assert "모델 목록을 새로 고쳤습니다" in notice
            assert "그사이 서버의 순서가 바뀌었습니다" in notice
            options = _card(page, "free").locator('select[data-role="add-select"] option').all_inner_texts()
            assert any("모델 새것" in item for item in options)
            ctx.close()
        finally:
            browser.close()


def test_refresh_reload_and_leave_warn_before_discarding_draft():
    fixture = Fixture()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 위로 옮기기").click()
            page.evaluate("""() => {
              window.__confirms = [];
              window.confirm = (msg) => { window.__confirms.push(msg); return false; };
            }""")
            before = fixture.order_get_count
            page.locator("#modelOrderReloadBtn").click()
            page.wait_for_timeout(100)
            assert fixture.order_get_count == before
            assert "저장하지 않은" in page.evaluate("window.__confirms[0] || ''")
            assert _order_codes(page, "free") == [MODEL_B, MODEL_A]
            prevented = page.evaluate("""() => {
              const event = new Event('beforeunload', { cancelable: true });
              window.dispatchEvent(event);
              return event.defaultPrevented;
            }""")
            assert prevented is True
            page.evaluate("window.confirm = () => true")
            page.locator("#modelOrderReloadBtn").click()
            page.wait_for_timeout(250)
            assert _order_codes(page, "free") == [MODEL_A, MODEL_B]
            prevented = page.evaluate("""() => {
              const event = new Event('beforeunload', { cancelable: true });
              window.dispatchEvent(event);
              return event.defaultPrevented;
            }""")
            assert prevented is False
            ctx.close()
        finally:
            browser.close()


def test_legacy_clear_with_draft_asks_before_discarding():
    fixture = Fixture()
    fixture.legacy_routes = [{"product": "chat", "tier": "PLUS", "primary_model_id": MODEL_A,
                              "fallback_model_id": None, "enabled": True}]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 위로 옮기기").click()
            page.evaluate("""() => {
              window.__confirms = [];
              window.confirm = (msg) => { window.__confirms.push(msg); return false; };
            }""")
            _card(page, "plus").get_by_role("button", name="옛 설정 해제").click()
            page.wait_for_timeout(100)
            assert fixture.legacy_calls == []
            assert _order_codes(page, "free") == [MODEL_B, MODEL_A]
            assert "저장하지 않은" in page.evaluate("window.__confirms[0] || ''")
            page.evaluate("window.confirm = () => true")
            _card(page, "plus").get_by_role("button", name="옛 설정 해제").click()
            page.wait_for_timeout(300)
            assert fixture.legacy_calls
            assert _order_codes(page, "free") == [MODEL_A, MODEL_B]
            ctx.close()
        finally:
            browser.close()


def test_save_reason_text_and_mobile_layout_sticky_controls():
    fixture = Fixture()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture, width=390)
            assert "바꾼 내용이 없습니다" in page.locator("#modelOrderSaveReason").inner_text()
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 위로 옮기기").click()
            item = _item(page, "free", MODEL_B)
            metrics = item.locator("button").evaluate_all("""(els) => els.map((el) => {
              const r = el.getBoundingClientRect();
              return {height: r.height, top: Math.round(r.top)};
            })""")
            assert len(metrics) == 4
            assert all(m["height"] >= 44 for m in metrics), metrics
            rows = {}
            for m in metrics:
                rows[m["top"]] = rows.get(m["top"], 0) + 1
            assert sorted(rows.values()) in ([4], [2, 2]), rows
            page.evaluate("window.scrollTo(0, 0)")
            box = page.locator("#modelOrderSaveBtn").bounding_box()
            assert box and box["y"] >= 0 and box["y"] + box["height"] <= 1000
            assert page.evaluate(
                "getComputedStyle(document.getElementById('modelOrderActions')).position") == "fixed"
            page.locator("#modelOrderSaveBtn").click()
            page.locator("#modelOrderConfirm").wait_for(state="visible")
            assert page.evaluate(
                "getComputedStyle(document.getElementById('modelOrderActions')).position") != "fixed"
            boxes = page.evaluate("""() => {
              const a = document.getElementById('modelOrderActions').getBoundingClientRect();
              const c = document.getElementById('modelOrderConfirm').getBoundingClientRect();
              return {actionsBottom: a.bottom, confirmTop: c.top, confirmLeft: c.left,
                      confirmRight: c.right, innerWidth: window.innerWidth};
            }""")
            assert 0 <= boxes["confirmTop"] < 1000
            assert boxes["actionsBottom"] <= boxes["confirmTop"]
            assert boxes["confirmLeft"] >= 0 and boxes["confirmRight"] <= boxes["innerWidth"]
            page.locator("#modelOrderConfirmCancel").click()
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 잠시 끄기").click()
            _item(page, "free", MODEL_A).get_by_role("button", name="모델 알파 잠시 끄기").click()
            assert "켜진 모델이 없는 등급이 있습니다" in page.locator("#modelOrderSaveReason").inner_text()
            ctx.close()
        finally:
            browser.close()


def test_confirm_lists_show_rank_labels_without_decimal_numbers():
    fixture = Fixture()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 위로 옮기기").click()
            _item(page, "free", MODEL_A).get_by_role("button", name="모델 알파 잠시 끄기").click()
            page.locator("#modelOrderSaveBtn").click()
            confirm = page.locator("#modelOrderConfirm")
            confirm.wait_for(state="visible")
            assert confirm.locator(".model-order-rank-list").count() > 0
            assert confirm.locator(".model-order-diff-col ol").count() == 0
            styles = confirm.locator(".model-order-rank-list").evaluate_all(
                "(els) => els.map((el) => getComputedStyle(el).listStyleType)")
            assert styles and all(style == "none" for style in styles)
            items = confirm.locator(".model-order-rank-list li").all_inner_texts()
            assert items
            for text in items:
                assert re.match(r"^(?:[1-4]순위|꺼짐) ", text), text
                assert not re.match(r"^\d+\.", text), text
            ctx.close()
        finally:
            browser.close()


def test_confirm_and_history_show_name_and_provider_with_id_small_only_for_duplicates():
    fixture = Fixture()
    dup = PROVIDER + "/model-alpha-second"
    fixture.models.append(_model_row({
        "id": dup, "display_name": "모델 알파", "provider_name": "메이커 엑스",
        "provider_id": PROVIDER, "capabilities": ["chat"], "enabled": True,
    }))
    fixture.stored["free"] = {
        "order": [MODEL_A, dup, MODEL_B], "disabled": [], "image_order": [MODEL_C],
    }
    fixture.history = [{
        "at": "2026-12-21T00:30:00+00:00", "version": 1,
        "grades": {
            "free": {"order": [MODEL_A, dup, MODEL_B], "disabled": [], "image_order": [MODEL_C]},
        },
    }]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 잠시 끄기").click()
            page.locator("#modelOrderSaveBtn").click()
            confirm = page.locator("#modelOrderConfirm")
            confirm.wait_for(state="visible")
            free_block = confirm.locator('.model-order-diff-grade:has(h4:text-is("Free"))')
            lis = free_block.locator(".model-order-diff-col").first.locator(".model-order-rank-list li")
            alpha_items = [lis.nth(i) for i in range(lis.count())
                           if "모델 알파" in lis.nth(i).inner_text()]
            assert len(alpha_items) == 2
            ids = [item.locator("small.model-order-model-id").inner_text() for item in alpha_items]
            assert ids == [MODEL_A, dup]
            for item in alpha_items:
                assert "메이커 엑스" in item.inner_text()
                assert " · " not in item.inner_text()
                size = item.evaluate("""(li) => {
                  const name = li.querySelector('.model-order-model-name');
                  const id = li.querySelector('small.model-order-model-id');
                  return [parseFloat(getComputedStyle(name).fontSize),
                          parseFloat(getComputedStyle(id).fontSize)];
                }""")
                assert size[1] < size[0], size
            beta_item = next(lis.nth(i) for i in range(lis.count())
                             if "모델 베타" in lis.nth(i).inner_text())
            assert beta_item.locator("small.model-order-model-id").count() == 0
            assert "메이커 엑스" in beta_item.inner_text()
            assert MODEL_B not in beta_item.inner_text()
            page.locator("#modelOrderConfirmCancel").click()
            page.locator("#modelOrderHistory summary").click()
            history_line = page.locator("#modelOrderHistoryBody .model-order-history-line").first
            assert history_line.locator("small.model-order-model-id").all_inner_texts() == [MODEL_A, dup]
            assert "모델 베타 (메이커 엑스)" in history_line.inner_text()
            assert MODEL_B not in history_line.inner_text()
            ctx.close()
        finally:
            browser.close()


def test_history_groups_identical_grades_and_marks_changes_against_next_order():
    fixture = Fixture()
    same = {"order": [MODEL_A, MODEL_B], "disabled": [], "image_order": []}
    for grade in GRADES:
        fixture.stored[grade] = copy.deepcopy(same)
    fixture.history = [{
        "at": "2026-12-21T00:30:00+00:00", "version": 1,
        "grades": {grade: copy.deepcopy(same) for grade in GRADES},
    }]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            page.locator("#modelOrderHistory summary").click()
            item = page.locator("#modelOrderHistoryBody .model-order-history-item")
            lines = item.locator(".model-order-history-line")
            assert lines.count() == 1
            text = lines.first.inner_text()
            assert "Free·Plus·Pro·Max·관리자" in text
            assert text.count("모델 알파") == 1 and text.count("모델 베타") == 1
            assert "바뀜" not in text
            ctx.close()
        finally:
            browser.close()
    fixture2 = Fixture()
    grouped = {"order": [MODEL_A, MODEL_B], "disabled": [], "image_order": []}
    admin = {"order": [MODEL_B, MODEL_A], "disabled": [], "image_order": []}
    for grade in GRADES:
        fixture2.stored[grade] = copy.deepcopy(admin if grade == "admin" else grouped)
    fixture2.history = [{
        "at": "2026-12-21T00:30:00+00:00", "version": 1,
        "grades": {**{grade: copy.deepcopy(grouped) for grade in GRADES[:-1]},
                   "admin": copy.deepcopy(admin)},
    }]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture2)
            page.locator("#modelOrderHistory summary").click()
            item = page.locator("#modelOrderHistoryBody .model-order-history-item")
            lines = item.locator(".model-order-history-line")
            assert lines.count() == 2
            assert "Free·Plus·Pro·Max" in lines.nth(0).inner_text()
            assert "관리자" in lines.nth(1).inner_text()
            assert "Free·Plus·Pro·Max·관리자" not in lines.nth(0).inner_text()
            ctx.close()
        finally:
            browser.close()
    fixture3 = Fixture()
    older = {"order": [MODEL_B, MODEL_A], "disabled": [], "image_order": []}
    newer = {"order": [MODEL_A, MODEL_B], "disabled": [], "image_order": []}
    current = {"order": [MODEL_B, MODEL_A], "disabled": [], "image_order": []}
    for grade in GRADES:
        fixture3.stored[grade] = copy.deepcopy(current if grade == "free" else newer)
    fixture3.history = [
        {"at": "2026-12-20T00:30:00+00:00", "version": 1,
         "grades": {**{g: copy.deepcopy(newer) for g in GRADES[1:]},
                    "free": copy.deepcopy(older)}},
        {"at": "2026-12-21T00:30:00+00:00", "version": 2,
         "grades": {g: copy.deepcopy(newer) for g in GRADES}},
    ]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture3)
            page.locator("#modelOrderHistory summary").click()
            items = page.locator("#modelOrderHistoryBody .model-order-history-item")
            newest = items.nth(0)
            newest_line = newest.locator(".model-order-history-line")
            assert newest_line.count() == 1
            assert "is-changed" in (newest_line.first.get_attribute("class") or "")
            assert "바뀜: Free" in newest_line.first.inner_text()
            older_item = items.nth(1)
            older_lines = older_item.locator(".model-order-history-line")
            assert older_lines.count() == 2
            free_line = older_lines.nth(0)
            assert "Free" in free_line.inner_text() and "모델 베타" in free_line.inner_text()
            assert "is-changed" in (free_line.get_attribute("class") or "")
            assert "바뀜" in free_line.inner_text()
            unchanged_line = older_lines.nth(1)
            assert "Plus·Pro·Max·관리자" in unchanged_line.inner_text()
            assert "is-changed" not in (unchanged_line.get_attribute("class") or "")
            assert "바뀜" not in unchanged_line.inner_text()
            ctx.close()
        finally:
            browser.close()


def test_disabled_model_text_contrast_and_enabled_controls_in_light_and_dark():
    script = r"""(card) => {
      function parseColor(value) {
        const match = String(value || '').match(/rgba?\(([^)]+)\)/);
        if (!match) return null;
        const parts = match[1].split(/[,\s\/]+/).filter(Boolean).map(Number);
        if (parts.length < 3) return null;
        return { r: parts[0], g: parts[1], b: parts[2], a: parts.length > 3 ? parts[3] : 1 };
      }
      function over(top, bottom) {
        const a = top.a + bottom.a * (1 - top.a);
        if (a <= 0) return { r: 0, g: 0, b: 0, a: 0 };
        return {
          r: (top.r * top.a + bottom.r * bottom.a * (1 - top.a)) / a,
          g: (top.g * top.a + bottom.g * bottom.a * (1 - top.a)) / a,
          b: (top.b * top.a + bottom.b * bottom.a * (1 - top.a)) / a,
          a,
        };
      }
      function background(el) {
        const layers = [];
        let node = el;
        while (node) {
          const parsed = parseColor(getComputedStyle(node).backgroundColor);
          if (parsed && parsed.a > 0) layers.push(parsed);
          node = node.parentElement;
        }
        let result = { r: 255, g: 255, b: 255, a: 1 };
        for (const layer of layers.reverse()) result = over(layer, result);
        return result;
      }
      function luminance(color) {
        const channel = (v) => {
          const part = v / 255;
          return part <= 0.04045 ? part / 12.92 : Math.pow((part + 0.055) / 1.055, 2.4);
        };
        return 0.2126 * channel(color.r) + 0.7152 * channel(color.g) + 0.0722 * channel(color.b);
      }
      function contrast(el) {
        const fg = parseColor(getComputedStyle(el).color);
        const bg = background(el);
        const composed = fg.a < 1 ? over(fg, bg) : fg;
        const l1 = luminance(composed);
        const l2 = luminance(bg);
        const lighter = Math.max(l1, l2);
        const darker = Math.min(l1, l2);
        return (lighter + 0.05) / (darker + 0.05);
      }
      const selectors = ['.model-order-rank.is-off', '.model-order-name strong',
        '.model-order-name small', '.model-order-id', 'button'];
      const checks = [];
      for (const selector of selectors) {
        for (const el of card.querySelectorAll(selector)) {
          if (!el.textContent.trim()) continue;
          checks.push({
            text: el.textContent.trim(), selector,
            ratio: contrast(el),
            opacity: getComputedStyle(el).opacity,
            cursor: getComputedStyle(el).cursor,
            disabled: Boolean(el.disabled),
          });
        }
      }
      const ancestors = [];
      let node = card;
      while (node) { ancestors.push(getComputedStyle(node).opacity); node = node.parentElement; }
      return { checks, opacity: getComputedStyle(card).opacity, ancestors };
    }"""
    for theme in ("light", "dark"):
        fixture = Fixture()
        fixture.stored["free"] = {
            "order": [MODEL_A, MODEL_B, MODEL_C], "disabled": [MODEL_B],
            "image_order": [MODEL_C],
        }
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            try:
                ctx, page = _open(browser, fixture, theme=theme)
                card = _card(page, "free").locator(".model-order-item.is-off")
                assert card.count() == 1
                result = card.evaluate(script)
                assert result["opacity"] == "1"
                assert all(value == "1" for value in result["ancestors"]), result["ancestors"]
                for check in result["checks"]:
                    assert check["ratio"] >= 4.5, (theme, check)
                buttons = [c for c in result["checks"] if c["selector"] == "button"]
                assert {b["text"] for b in buttons} >= {"켜기", "빼기"}
                for button in buttons:
                    assert not button["disabled"], button
                    assert button["opacity"] == "1", button
                    assert button["cursor"] == "pointer", button
                _item(page, "free", MODEL_A).get_by_role("button", name="모델 알파 잠시 끄기").click()
                page.locator("#modelOrderSaveBtn").click()
                confirm = page.locator("#modelOrderConfirm")
                confirm.wait_for(state="visible")
                for el in confirm.locator(".model-order-diff-col li.off").all():
                    ratio = el.evaluate(r"""(node) => {
                      const toRgb = (s) => { const m = s.match(/rgba?\(([^)]+)\)/); const p = m[1].split(/[,\s\/]+/).filter(Boolean).map(Number); return {r:p[0],g:p[1],b:p[2],a:p.length>3?p[3]:1}; };
                      const lum = (c) => { const f = (v) => { const x=v/255; return x<=0.04045?x/12.92:Math.pow((x+0.055)/1.055,2.4); }; return 0.2126*f(c.r)+0.7152*f(c.g)+0.0722*f(c.b); };
                      const fg = toRgb(getComputedStyle(node).color);
                      const bg = toRgb(getComputedStyle(node.closest('.model-order-diff-col')).backgroundColor || 'rgb(255,255,255)');
                      const panel = getComputedStyle(node.closest('#modelOrderPanel')).backgroundColor;
                      const base = bg.a > 0 ? bg : toRgb(panel);
                      const l1 = lum(fg), l2 = lum(base);
                      return (Math.max(l1,l2)+0.05)/(Math.min(l1,l2)+0.05);
                    }""")
                    assert ratio >= 4.5, (theme, ratio)
                ctx.close()
            finally:
                browser.close()


def test_unknown_request_failure_shows_retry_sentence_and_keeps_parenthetical_reason():
    fixture = Fixture()
    fixture.fail_save_code = "brand_new_code"
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 위로 옮기기").click()
            _click_and_confirm(page, "#modelOrderSaveBtn")
            text = page.locator("#modelOrderNotice").inner_text()
            assert "요청을 마치지 못했습니다. 잠시 후 다시 시도해 주세요." in text
            assert "(확인이 필요한 이유)" in text
            assert "brand_new_code" not in text
            ctx.close()
            fixture2 = Fixture()
            fixture2.skipped = [{"grade": "free", "model_id": "maker-x/odd", "reason": "future_code"}]
            ctx, page = _open(browser, fixture2)
            notice = page.locator("#modelOrderNotice").inner_text()
            assert "(확인이 필요한 이유)" in notice
            assert "future_code" not in notice
            ctx.close()
        finally:
            browser.close()


def test_confirm_summary_lists_switches_rank_moves_add_remove_and_image_changes():
    fixture = Fixture()
    fixture.stored["free"] = {
        "order": [MODEL_A, MODEL_B, MODEL_C], "disabled": [MODEL_C],
        "image_order": [],
    }
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture)
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 잠시 끄기").click()
            _item(page, "free", MODEL_C).get_by_role("button", name="모델 감마 켜기").click()
            page.locator("#modelOrderSaveBtn").click()
            confirm = page.locator("#modelOrderConfirm")
            confirm.wait_for(state="visible")
            summary = confirm.locator(".model-order-change-summary")
            assert summary.count() == 1
            line = summary.locator(".model-order-change-line").first
            assert "Free:" in line.inner_text()
            assert "모델 베타 끔" in line.inner_text()
            assert "모델 감마 켬" in line.inner_text()
            assert summary.evaluate("el => el.compareDocumentPosition(document.querySelector('.model-order-diff')) & Node.DOCUMENT_POSITION_FOLLOWING") > 0
            ctx.close()
        finally:
            browser.close()
    fixture2 = Fixture()
    fixture2.stored["free"] = {
        "order": [MODEL_A, MODEL_B, MODEL_C], "disabled": [], "image_order": [],
    }
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture2)
            _item(page, "free", MODEL_A).get_by_role("button", name="모델 알파 아래로 옮기기").click()
            _item(page, "free", MODEL_A).get_by_role("button", name="모델 알파 아래로 옮기기").click()
            page.locator("#modelOrderSaveBtn").click()
            confirm = page.locator("#modelOrderConfirm")
            confirm.wait_for(state="visible")
            line = confirm.locator(".model-order-change-line").first.inner_text()
            assert "모델 알파 1순위 → 3순위" in line
            ctx.close()
        finally:
            browser.close()
    fixture3 = Fixture()
    fixture3.stored["plus"] = {
        "order": [MODEL_A, MODEL_B], "disabled": [], "image_order": [MODEL_C, MODEL_D],
    }
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture3)
            images = _card(page, "plus").locator(".model-order-images")
            images.locator("summary").click()
            images.get_by_role("button", name="모델 델타 사진용 순서 위로 옮기기").click()
            select = _card(page, "plus").locator('select[data-role="add-select"]')
            select.select_option(MODEL_C)
            _card(page, "plus").locator('button[data-action="add"]').click()
            _item(page, "plus", MODEL_A).get_by_role("button", name="모델 알파 빼기").click()
            page.locator("#modelOrderSaveBtn").click()
            confirm = page.locator("#modelOrderConfirm")
            confirm.wait_for(state="visible")
            line = confirm.locator(".model-order-change-line").first.inner_text()
            assert "모델 감마 넣기" in line
            assert "모델 알파 빼기" in line
            assert "사진: 모델 델타 2순위 → 1순위" in line
            ctx.close()
        finally:
            browser.close()


def test_mobile_confirm_shows_change_summary_at_top():
    fixture = Fixture()
    fixture.stored["free"] = {
        "order": [MODEL_A, MODEL_B, MODEL_C], "disabled": [], "image_order": [],
    }
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture, width=390)
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 위로 옮기기").click()
            page.locator("#modelOrderSaveBtn").click()
            confirm = page.locator("#modelOrderConfirm")
            confirm.wait_for(state="visible")
            summary = confirm.locator(".model-order-change-summary")
            assert summary.is_visible()
            assert "모델 베타 2순위 → 1순위" in summary.inner_text()
            boxes = page.evaluate("""() => {
              const s = document.querySelector('.model-order-change-summary').getBoundingClientRect();
              const d = document.querySelector('.model-order-diff').getBoundingClientRect();
              const c = document.getElementById('modelOrderConfirm').getBoundingClientRect();
              return {sTop: s.top, sBottom: s.bottom, dTop: d.top, innerWidth: window.innerWidth,
                      cTop: c.top, sLeft: s.left, sRight: s.right};
            }""")
            assert boxes["sTop"] < boxes["dTop"]
            assert boxes["sBottom"] <= boxes["dTop"]
            assert boxes["sLeft"] >= 0 and boxes["sRight"] <= boxes["innerWidth"]
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
            ctx.close()
        finally:
            browser.close()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_mobile_390_fits_without_horizontal_overflow(theme):
    fixture = Fixture()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            ctx, page = _open(browser, fixture, theme=theme, width=390)
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
            assert _card(page, "free").is_visible()
            _item(page, "free", MODEL_B).get_by_role("button", name="모델 베타 위로 옮기기").click()
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
            active = page.evaluate("document.activeElement && document.activeElement.getAttribute('aria-label')")
            assert active and "모델 베타" in active
            ctx.close()
        finally:
            browser.close()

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
            return send(200, {"ok": True, "providers": [{"provider_id": PROVIDER, "display_name": "메이커 엑스",
                                                         "enabled": True, "credential_source": "platform_secret",
                                                         "credential_binding_name": "PADIEM_B14_CREDENTIAL_01",
                                                         "base_origin": "https://maker.example.test"}],
                              "slot_usage": [{"slot_number": 1, "configured": True}],
                              "models": [_model_row(row) for row in MODELS],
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
            assert "잠시 꺼짐" in _item(page, "free", MODEL_A).inner_text()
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
            assert "퇴역해 건너뛴 모델이 있습니다" in text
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

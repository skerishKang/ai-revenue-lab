"""#10261 관리자 모델 순서 화면 headless 브라우저 시험 공용 준비물 (합성 이름만)."""
from __future__ import annotations

import copy
import http.server
import json
import re
import threading
from pathlib import Path
from urllib.parse import urlsplit

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

STATIC = Path(__file__).resolve().parents[2] / "static"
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


def start_server():
    global _SERVER
    if _SERVER is None:
        _SERVER = _Server()
    return _SERVER


def stop_server():
    global _SERVER
    if _SERVER is not None:
        _SERVER.shutdown()
        _SERVER = None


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



"""#9555 PR-2 — model extension tabs: intro head, input size, theme colors.

Behavior checks in a real browser over the shipped static files with the
admin APIs stubbed: switching to a provider / key-slot / model-register /
conversation tab keeps the intro (breadcrumb, title, description,
refresh) on screen; extension text inputs are 15px/44px and the new
slot number field sits inside the slots card; a ?theme= choice is read
by the model pages (glass also loads its sheets) and the named colors
(selected tab, model id, slot name, save buttons, placeholders) keep a
4.5 contrast ratio in every theme.
"""
from __future__ import annotations

import http.server
import json
import re
import threading
from pathlib import Path

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None
STATIC = Path(__file__).resolve().parents[1] / "static"
THEMES = ("light", "dark", "cinematic", "padiem-home", "padiem-glass")
EXT_TABS = ("providers", "slots", "models", "conversation")

SESSION = {"ok": True, "authenticated": True, "role": "SUPER_ADMIN",
           "capabilities": {"admin_hub": True, "central_model_admin": True,
                            "chat_admin": True, "claw_admin": True}}
CATALOG = {
    "ok": True, "mode": "read_only", "write_enabled": False,
    "b14": {"scope": "owner_allowed_live_ready", "complete_registration_inventory": False,
            "models": [{"model_id": "fixture/chat-mini", "name": "Chat Mini"},
                       {"model_id": "fixture/chat-pro", "name": "Chat Pro"}]},
    "products": {"central": {"status": "not_wired"}, "chat": {"status": "not_wired"},
                 "claw": {"status": "not_wired"}, "b14-router": {"status": "not_wired"},
                 "b66": {"status": "connected", "revision": 1, "active": True,
                         "tiers": {"FREE": [], "PLUS": ["fixture/chat-mini"], "PRO": [], "MAX": []},
                         "disabled_models": []}},
}
ROUTES = {
    "ok": True, "workspace": "padiem-global", "revision": 3,
    "routes": [{"product": "chat", "tier": "FREE", "primary_model_id": "fixture/chat-mini",
                "fallback_model_id": None, "enabled": True}],
    "static": {p: {t: {"primary_model_id": None, "fallback_model_id": None}
                   for t in ("FREE", "PLUS", "PRO", "MAX")}
               for p in ("chat", "claw", "b66")},
    "write_enabled": False, "runtime_enforced": True, "events": [],
}
REGISTRY = {
    "ok": True,
    "providers": [
        {"provider_id": "fixture-provider", "display_name": "시험 프로바이더",
         "base_origin": "https://provider.example.test", "credential_source": "platform_secret",
         "credential_binding_name": "PADIEM_B14_CREDENTIAL_01", "enabled": True},
    ],
    "slot_usage": [{"slot_number": 1, "configured": True},
                   {"slot_number": 2, "configured": False}],
    "models": [
        {"id": "fixture-provider/chat-mini", "display_name": "Chat Mini",
         "provider_id": "fixture-provider", "visible_tiers": ["free", "plus"],
         "default_candidate": True, "enabled": True},
    ],
    "retired_models": ["fixture-provider/old-model"],
    "conversation_model_selection": {"free": False, "plus": True,
                                     "pro": True, "max": True, "admin": True},
}
CREDENTIALS = {
    "ok": True, "registry": "ok",
    "slots": [
        {"slot": "슬롯 01", "slot_number": 1, "provider_ids": ["fixture-provider"],
         "state": "configured", "state_detail": "configured", "configured": True,
         "file_modified_at": "2026-12-01T09:00:00+09:00", "file_modified_source": "env_file",
         "last_success_at": "2026-12-10T09:00:00+09:00", "recent_error_codes": []},
    ],
    "ledger": {"state": "bound", "error_window_hours": 168},
}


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


def _stub(page):
    def fulfill(route, body):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

    def handler(route):
        path = route.request.url.split("?")[0].split("#")[0]
        if path.endswith("/api/admin/session"):
            return fulfill(route, SESSION)
        if path.endswith("/api/admin/models/me"):
            return fulfill(route, {"ok": True, "admin": True, "write_enabled": False})
        if path.endswith("/api/admin/models/snapshot"):
            return fulfill(route, CATALOG)
        if path.endswith("/api/admin/models/routes"):
            return fulfill(route, ROUTES)
        if path.endswith("/api/admin/models/audit"):
            return fulfill(route, {"ok": True, "entries": []})
        if "/api/admin/model-admin/registry" in path:
            return fulfill(route, REGISTRY)
        if "/api/admin/model-admin/audit" in path:
            return fulfill(route, {"ok": True, "entries": []})
        if path.endswith("/api/admin/credential-slots"):
            return fulfill(route, CREDENTIALS)
        if "/api/" in path:
            return fulfill(route, {"ok": True})
        return route.continue_()

    page.route(re.compile(r".*/api/.*$"), handler)


MEASURE_JS = r"""
(sel) => {
  const el = document.querySelector(sel);
  if (!el) return null;
  const cs = getComputedStyle(el);
  const parse = (s) => {
    const m = String(s).match(/rgba?\(([^)]+)\)/);
    if (!m) return null;
    const p = m[1].split(',').map((x) => parseFloat(x));
    return {r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1};
  };
  const layers = [];
  let node = el;
  while (node && node !== document.body) {
    const bg = parse(getComputedStyle(node).backgroundColor);
    if (bg && bg.a > 0) layers.push(bg);
    if (bg && bg.a >= 1) break;
    node = node.parentElement;
  }
  if (node === document.body) {
    const bg = parse(getComputedStyle(document.body).backgroundColor);
    if (bg) layers.push(bg);
  }
  let acc = {r: 255, g: 255, b: 255};
  for (let i = layers.length - 1; i >= 0; i--) {
    const c = layers[i];
    acc = {r: c.r * c.a + acc.r * (1 - c.a), g: c.g * c.a + acc.g * (1 - c.a),
           b: c.b * c.a + acc.b * (1 - c.a)};
  }
  const lum = (c) => {
    const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
    return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b);
  };
  const ratio = (fg, bg) => {
    const l1 = lum(fg), l2 = lum(bg);
    return Math.round(((Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05)) * 100) / 100;
  };
  const rect = el.getBoundingClientRect();
  const out = {
    fontSize: cs.fontSize,
    height: Math.round(rect.height * 100) / 100,
    contrast: ratio(parse(cs.color), acc),
  };
  if (el.placeholder !== undefined) {
    const own = parse(cs.backgroundColor);
    const base = own && own.a > 0 ? own : acc;
    out.placeholderContrast = ratio(parse(getComputedStyle(el, '::placeholder').color), base);
  }
  return out;
}
"""


def _open_models(browser, base, theme=None, width=1440):
    ctx = browser.new_context(viewport={"width": width, "height": 900},
                              locale="ko-KR", reduced_motion="reduce")
    page = ctx.new_page()
    _stub(page)
    query = f"?theme={theme}" if theme else ""
    page.goto(f"{base}/admin-models.html{query}", wait_until="domcontentloaded")
    page.locator(".model-item").first.wait_for(state="visible", timeout=15000)
    return ctx, page


def _activate(page, tab):
    page.locator(f'[data-ext-tab="{tab}"]').click()
    page.locator(f'[data-ext-page="{tab}"]').wait_for(state="visible", timeout=15000)
    page.wait_for_timeout(500)


@pytest.mark.parametrize("tab", EXT_TABS)
@pytest.mark.skipif(sync_playwright is None, reason="playwright not installed")
def test_ext_tab_switch_keeps_intro(tab):
    server = _Server()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            ctx, page = _open_models(browser, server.base)
            _activate(page, tab)
            assert page.locator(".intro").is_visible()
            assert page.locator(".intro h1").inner_text() == "모델 관리"
            assert page.locator("#refreshBtn").is_visible()
            assert page.locator(".work-grid").is_hidden()
            assert page.locator(f'[data-ext-tab="{tab}"]').get_attribute("aria-selected") == "true"
            ctx.close()
            browser.close()
    finally:
        server.shutdown()


@pytest.mark.skipif(sync_playwright is None, reason="playwright not installed")
def test_ext_inputs_are_15px_44px_and_slot_adder_inside_card():
    server = _Server()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            ctx, page = _open_models(browser, server.base)
            _activate(page, "providers")
            name = page.evaluate(MEASURE_JS, "#providerNameInput")
            assert name["fontSize"] == "15px" and name["height"] == 44, name
            upstream_tab = page.evaluate(MEASURE_JS, "#registerProviderNameInput")
            assert upstream_tab["fontSize"] == "15px" and upstream_tab["height"] == 44, upstream_tab
            _activate(page, "slots")
            page.locator("#newSlotNumber").wait_for(state="visible", timeout=15000)
            slot_input = page.evaluate(MEASURE_JS, "#newSlotNumber")
            assert slot_input["fontSize"] == "15px" and slot_input["height"] == 44, slot_input
            password = page.evaluate(MEASURE_JS, "[data-slot-number]")
            assert password["fontSize"] == "15px" and password["height"] == 44, password
            section = page.locator("#extPageSlots").bounding_box()
            head = page.locator("#extPageSlots .section-head").bounding_box()
            field = page.locator("#newSlotNumber").bounding_box()
            assert section and head and field
            assert field["x"] >= section["x"] and field["x"] + field["width"] <= section["x"] + section["width"] + 1, field
            assert field["y"] >= head["y"] + head["height"] - 1, (field, head)
            ctx.close()
            browser.close()
    finally:
        server.shutdown()


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.skipif(sync_playwright is None, reason="playwright not installed")
def test_theme_loader_reads_theme_param_and_glass_sheets(theme):
    server = _Server()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            ctx, page = _open_models(browser, server.base, theme)
            assert page.locator("html").get_attribute("data-theme") == theme
            glass_links = page.locator(
                "link[data-padiem-glass-theme], link[data-padiem-glass-portrait]").count()
            assert glass_links == (2 if theme == "padiem-glass" else 0)
            ctx.close()

            ctx = browser.new_context(viewport={"width": 1440, "height": 900},
                                      locale="ko-KR", reduced_motion="reduce")
            page = ctx.new_page()
            _stub(page)
            page.goto(f"{server.base}/credential-slots.html?theme={theme}",
                      wait_until="domcontentloaded")
            page.locator("#slotBody .slot-name").first.wait_for(state="visible", timeout=15000)
            assert page.locator("html").get_attribute("data-theme") == theme
            ink = page.evaluate(
                "getComputedStyle(document.documentElement).getPropertyValue('--ink').trim()")
            text = page.evaluate(
                "getComputedStyle(document.documentElement).getPropertyValue('--text').trim()")
            assert ink == text and ink != "", (theme, ink, text)
            ctx.close()
            browser.close()
    finally:
        server.shutdown()


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.skipif(sync_playwright is None, reason="playwright not installed")
def test_ext_named_colors_keep_contrast(theme):
    server = _Server()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            ctx, page = _open_models(browser, server.base, theme)
            _activate(page, "providers")
            primary = page.evaluate(MEASURE_JS, "#providerApplyBtn")
            assert primary["contrast"] >= 4.5, (theme, "primarySave", primary)
            provider_ph = page.evaluate(MEASURE_JS, "#providerIdInput")
            assert provider_ph["placeholderContrast"] >= 4.5, (theme, "providerPlaceholder", provider_ph)

            _activate(page, "slots")
            selected = page.evaluate(MEASURE_JS, "#tabSlots")
            assert page.locator("#tabSlots").get_attribute("aria-selected") == "true"
            assert selected["contrast"] >= 4.5, (theme, "selectedTab", selected)
            slot_name = page.evaluate(MEASURE_JS, "#extPageSlots .slot-name")
            assert slot_name["contrast"] >= 4.5, (theme, "slotName", slot_name)
            slot_save = page.evaluate(MEASURE_JS, "[data-slot-save]")
            assert slot_save["contrast"] >= 4.5, (theme, "slotSave", slot_save)
            slot_ph = page.evaluate(MEASURE_JS, "[data-slot-number]")
            assert slot_ph["placeholderContrast"] >= 4.5, (theme, "slotPlaceholder", slot_ph)

            _activate(page, "models")
            model_id = page.evaluate(MEASURE_JS, "#modelAdminBody small.dim")
            assert model_id["contrast"] >= 4.5, (theme, "modelId", model_id)
            ctx.close()
            browser.close()
    finally:
        server.shutdown()

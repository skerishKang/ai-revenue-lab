"""#8954-13: glass mobile menu/panel gap and project/login backdrop parity.

Real Chromium, 5 themes x 390/1440, GET-only local signed-in fixture.
No project creation, login submission, deletion, disconnection or sending.
"""
from __future__ import annotations

import json
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from css_rules import parse_rules, declaration
from _support.claw_static import sheet

STATIC = Path(__file__).resolve().parents[1] / "static"
THEMES = ("light", "dark", "cinematic", "padiem-glass", "padiem-home")
AUTH = {"ready": True, "authenticated": True, "history_ready": True,
        "user": {"email": "member@example.invalid", "name": "Member"}}


def test_reuses_existing_css_rules_without_extra_modal_backdrop():
    glass = parse_rules(sheet("padiem-glass-portrait.css"))
    changed = [r for r in glass
               if 'html[data-theme="padiem-glass"] .conversation' in r.selectors
               and declaration(r, "margin-top") == "44px"]
    assert len(changed) == 1 and changed[0].media is not None
    projects = parse_rules(sheet("projects.css"))
    backdrop = [r for r in projects if r.selectors == [".project-dialog::backdrop"]]
    assert len(backdrop) == 1
    assert declaration(backdrop[0], "background") == "var(--dialog-dim, var(--project-dim))"
    assert declaration(backdrop[0], "backdrop-filter") == "blur(10px)"
    assert declaration(backdrop[0], "-webkit-backdrop-filter") == "blur(10px)"
    surface = parse_rules(sheet("padiem-surfaces.css"))
    saved = [r for r in surface if r.selectors == [".saved-output-dialog::backdrop"]]
    assert len(saved) == 1
    assert declaration(saved[0], "background") == "var(--surface-ink-deep)"
    assert declaration(saved[0], "backdrop-filter") == "blur(12px)"
    history = parse_rules(sheet("history.css"))
    glass_blur = [r for r in history
                  if 'html[data-theme="padiem-glass"] .project-dialog::backdrop'
                  in r.selectors]
    assert len(glass_blur) == 1
    assert 'html[data-theme="padiem-glass"] .auth-dialog::backdrop' in glass_blur[0].selectors
    assert declaration(glass_blur[0], "backdrop-filter") == "blur(8px)"


@pytest.fixture(scope="module")
def site():
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(STATIC), **kwargs)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 9434), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/index.html"
    finally:
        server.shutdown()
        worker.join(timeout=5)
        server.server_close()


@pytest.fixture(scope="module")
def browser():
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as pw:
        instance = pw.chromium.launch(headless=True)
        try:
            yield instance
        finally:
            instance.close()


@pytest.mark.parametrize("width", (390, 1440))
@pytest.mark.parametrize("theme", THEMES)
def test_glass_mobile_menu_has_a_full_button_height_above_panel(browser, site, width, theme):
    page = browser.new_page(viewport={"width": width, "height": 844},
                            reduced_motion="reduce")
    try:
        page.goto(f"{site}?theme={theme}", wait_until="domcontentloaded")
        page.screenshot(animations="disabled")
        measured = page.evaluate("""() => {
          const m=document.getElementById('mobileMenu');
          const menu=m.getBoundingClientRect();
          const panel=document.querySelector('.conversation').getBoundingClientRect();
          return {visible:getComputedStyle(m).display!=='none',
            height:menu.height,clearance:panel.top-menu.bottom,
            panelTop:panel.top,menuBottom:menu.bottom};
        }""")
        if width == 390:
            assert measured["visible"] and measured["height"] >= 44, measured
            if theme == "padiem-glass":
                assert measured["clearance"] >= measured["height"], measured
            else:
                assert measured["clearance"] >= 0, measured
        else:
            assert not measured["visible"], measured
    finally:
        page.close()


@pytest.mark.parametrize("width", (390, 1440))
@pytest.mark.parametrize("theme", THEMES)
def test_new_project_backdrop_matches_login_without_mutations(browser, site, width, theme):
    page = browser.new_page(viewport={"width": width, "height": 844},
                            reduced_motion="reduce")
    writes = []
    errors = []
    page.on("request", lambda req: writes.append((req.method, req.url))
            if req.method != "GET" and "/api/" in req.url else None)
    page.on("pageerror", lambda err: errors.append(str(err)))
    def respond(route):
        from urllib.parse import urlsplit
        p = urlsplit(route.request.url).path
        good = route.request.method == "GET" and p == "/api/auth/status"
        route.fulfill(status=200 if good else 404,
                      content_type="application/json",
                      body=json.dumps(AUTH if good else {"ok": False}))
    page.route("**/api/**", respond)
    try:
        page.goto(f"{site}?theme={theme}", wait_until="domcontentloaded")
        page.locator(".sidebar-account[data-account-state='signed_in']").wait_for(timeout=12000)
        result = []
        for modal in ("authDialog", "projectDialog"):
            page.evaluate("(id) => document.getElementById(id).showModal()", modal)
            page.screenshot(animations="disabled")
            rendered = page.evaluate("""id => {
                const e=document.getElementById(id);
                const s=getComputedStyle(e,'::backdrop');
                return {background:s.backgroundColor,blur:s.backdropFilter,open:e.open};
            }""", modal)
            assert rendered["open"], (theme, width, modal, rendered)
            result.append(rendered)
            page.evaluate("(id) => document.getElementById(id).close()", modal)
        assert result[0]["background"] == result[1]["background"], (theme, width, result)
        assert result[0]["blur"] == result[1]["blur"], (theme, width, result)
        assert result[1]["blur"] in ("blur(8px)", "blur(10px)"), (theme, width, result)
        assert result[1]["background"].startswith("rgba("), (theme, width, result)
        assert not writes and not errors, (theme, width, writes, errors)
    finally:
        page.close()

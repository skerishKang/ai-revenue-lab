"""#9554: at 390px the sent toast stays readable after the panel closes.

Runs the shipped council entry and widget in Chromium against the local static
files with the feedback endpoint fulfilled by the test harness. Success closes
the panel and shows the confirmation, sf_… receipt, live-region attributes and
a dismissible toast that does not overlap the reopen button or get covered by
another element. English copy and a 500 failure (panel stays open) are checked
in the same 390px browser pass.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from urllib.parse import urlsplit

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

TESTS = Path(__file__).resolve().parent
APP_ROOT = TESTS.parent
REPO_ROOT = APP_ROOT.parents[1]
STATIC = APP_ROOT / "static"
INDEX = STATIC / "index.html"
CHAT_STATIC = REPO_ROOT / "apps" / "padiem-chat" / "static"
LOCALE_GROUP = CHAT_STATIC / "locale-feedback-news.js"
ORIGIN = "http://council-feedback.invalid"
ENDPOINT_ORIGIN = "https://chat.padiem.net"
ID1 = "sf_" + "a" * 32
ID2 = "sf_" + "b" * 32


def test_390_feedback_toast_survives_panel_close_ko_en_and_failure_keeps_panel():
    if sync_playwright is None:
        pytest.skip("Playwright unavailable")
    state = {"response": "ok"}
    posted: list[dict] = []

    def cors_headers():
        return {
            "Access-Control-Allow-Origin": ORIGIN,
            "Access-Control-Allow-Methods": "POST, OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type",
            "Access-Control-Max-Age": "600",
        }

    def handler(route):
        request = route.request
        url = urlsplit(request.url)
        if url.netloc == "chat.padiem.net":
            if url.path != "/api/site-feedback":
                return route.abort()
            if request.method == "OPTIONS":
                return route.fulfill(status=204, headers=cors_headers(), body="")
            posted.append(json.loads(request.post_data or "{}"))
            if state["response"] == "error":
                headers = {**cors_headers(), "Content-Type": "application/json"}
                return route.fulfill(status=500, headers=headers, body=json.dumps({"ok": False}))
            receipt = ID1 if len(posted) == 1 else ID2
            headers = {**cors_headers(), "Content-Type": "application/json"}
            return route.fulfill(
                status=201, headers=headers,
                body=json.dumps({"ok": True, "feedback": {"id": receipt}}),
            )
        if url.netloc != "council-feedback.invalid":
            return route.abort()
        if url.path in ("/apps/council", "/apps/council/"):
            return route.fulfill(path=str(INDEX))
        if url.path.startswith("/apps/council/static/"):
            target = STATIC / url.path[len("/apps/council/static/"):]
            if target.is_file():
                return route.fulfill(path=str(target))
        if url.path in ("/padiem-tokens.css", "/padiem-themes.css"):
            target = CHAT_STATIC / url.path.lstrip("/")
            if target.is_file():
                return route.fulfill(path=str(target))
        if url.path == "/api/auth/status":
            return route.fulfill(status=200, content_type="application/json",
                                 body=json.dumps({"authenticated": False}))
        if url.path.startswith("/api/"):
            return route.fulfill(status=404, content_type="application/json",
                                 body=json.dumps({"ok": False}))
        return route.fulfill(status=404, body="not found")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 390, "height": 844},
                                    locale="ko-KR", reduced_motion="reduce")
            page.route("**/*", handler)
            page.goto(f"{ORIGIN}/apps/council/", wait_until="domcontentloaded")
            open_button = page.locator(".pf-cfb-open")
            open_button.wait_for(state="visible", timeout=15000)
            panel = page.locator(".pf-cfb-panel[role='dialog']")
            area = page.locator(".pf-cfb-panel textarea[name='body']")
            submit = page.locator(".pf-cfb-panel[role='dialog'] button[type='submit']")
            toast = page.locator(".pf-cfb-toast")

            # --- Korean success: panel closes, toast shows message + receipt ---
            open_button.click()
            panel.wait_for(state="visible")
            area.fill("390 폭 의견입니다")
            submit.click()
            toast.wait_for(state="visible", timeout=5000)
            assert panel.is_hidden()
            assert area.input_value() == ""
            assert open_button.is_visible()
            text = toast.inner_text()
            assert "의견을 보냈습니다. 감사합니다." in text, text
            assert "접수 번호: " + ID1 in text, text
            assert toast.locator(".pf-cfb-toast-close").inner_text() == "닫기"
            live = toast.locator("[role='status'][aria-live='polite']")
            assert live.count() == 1
            assert live.get_attribute("aria-atomic") == "true"
            assert "의견을 보냈습니다. 감사합니다." in live.inner_text()
            assert ID1 in live.inner_text()

            # 390px: fully inside the viewport, clear of the reopen button, nothing covering it.
            t = toast.bounding_box()
            o = open_button.bounding_box()
            assert t and o
            assert t["x"] >= -0.5 and t["x"] + t["width"] <= 390.5, t
            assert t["y"] >= -0.5 and t["y"] + t["height"] <= 844.5, t
            assert t["width"] <= 390, t
            overlap_w = min(t["x"] + t["width"], o["x"] + o["width"]) - max(t["x"], o["x"])
            overlap_h = min(t["y"] + t["height"], o["y"] + o["height"]) - max(t["y"], o["y"])
            assert overlap_w <= 0 or overlap_h <= 0, ("toast overlaps reopen button", t, o)
            covering = page.evaluate("""() => {
              const toast = document.querySelector('.pf-cfb-toast');
              const targets = [toast,
                toast.querySelector('.pf-cfb-toast-message'),
                toast.querySelector('.pf-cfb-toast-receipt'),
                toast.querySelector('.pf-cfb-toast-close')];
              const bad = [];
              for (const el of targets) {
                const r = el.getBoundingClientRect();
                const x = Math.min(window.innerWidth - 1, Math.max(0, r.left + r.width / 2));
                const y = Math.min(window.innerHeight - 1, Math.max(0, r.top + r.height / 2));
                const hit = document.elementFromPoint(x, y);
                if (!hit || !toast.contains(hit)) {
                  bad.push({ cls: el.className, x, y, hit: hit ? hit.className : null });
                }
              }
              const style = getComputedStyle(toast);
              const open = document.querySelector('.pf-cfb-open');
              return { bad, z: Number(style.zIndex), openZ: Number(getComputedStyle(open).zIndex),
                       position: style.position, display: style.display };
            }""")
            assert covering["bad"] == [], covering
            assert covering["position"] == "fixed" and covering["display"] != "none", covering
            assert covering["z"] >= 10000 and covering["z"] > covering["openZ"], covering

            # Close button dismisses the toast.
            toast.locator(".pf-cfb-toast-close").click()
            toast.wait_for(state="hidden", timeout=2000)

            # --- English success through globalThis.__padiemLocale + auto-hide ---
            page.add_script_tag(path=str(LOCALE_GROUP))
            page.evaluate("""() => {
              const en = window.PadiemLocaleGroups["feedback-news"].en;
              document.documentElement.lang = "en";
              globalThis.__padiemLocale = {
                text(key, variables) {
                  let value = en[key] ?? key;
                  if (variables && typeof variables === "object") {
                    for (const [name, replacement] of Object.entries(variables)) {
                      value = value.replaceAll("{" + name + "}", String(replacement));
                    }
                  }
                  return value;
                }
              };
            }""")
            open_button.click()
            panel.wait_for(state="visible")
            area.fill("English feedback from 390px")
            submit.click()
            toast.wait_for(state="visible", timeout=5000)
            assert panel.is_hidden()
            english = toast.inner_text()
            assert "Your feedback has been sent. Thank you." in english, english
            assert "Reference: " + ID2 in english, english
            assert toast.locator(".pf-cfb-toast-close").inner_text() == "Close"
            shown_at = time.monotonic()
            toast.wait_for(state="hidden", timeout=9000)
            elapsed = time.monotonic() - shown_at
            assert elapsed >= 3.0, f"toast disappeared too quickly: {elapsed:.2f}s"

            # --- 500 failure keeps the panel open with its error copy and typed text ---
            state["response"] = "error"
            open_button.click()
            panel.wait_for(state="visible")
            area.fill("실패해도 남아야 합니다")
            submit.click()
            status = page.locator(".pf-cfb-panel[role='dialog'] .pf-cfb-status[role='status']")
            page.wait_for_function(
                "() => document.querySelector(\".pf-cfb-panel[role='dialog'] .pf-cfb-status\").textContent"
                " === '보내지 못했습니다. 잠시 후 다시 시도해 주세요.'",
                timeout=5000,
            )
            assert panel.is_visible()
            assert toast.is_hidden()
            assert area.input_value() == "실패해도 남아야 합니다"
            assert "보내지 못했습니다" in status.inner_text()
            assert len(posted) == 3
        finally:
            browser.close()

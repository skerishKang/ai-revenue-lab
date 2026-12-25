"""The update card says what the PC answered: never "sent" for a request the PC did not run."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

playwright = pytest.importorskip("playwright.sync_api")
STATIC = Path(__file__).resolve().parents[1] / "static"
PAGE = """<!doctype html><html lang="%s"><head><meta charset="utf-8"></head><body>
<div id="pcHelperUpdateBanner" hidden></div><div id="accountSettingsSection"></div>
<script>window.PadiemAuthGate={authenticated:()=>true}</script>
<script src="/pc-helper-update-ui.js"></script></body></html>"""
ROW = {"link_id": "link-a", "label": "PC", "online": True, "auto_update": False, "shared": False,
       "notice": True, "update_required": False, "dismissed": False, "latest_version": "0.4.0"}
NOT_RUN = (502, {"ok": False, "error": {"code": "pc_update_not_run"}})


@pytest.fixture(scope="module")
def browser():
    with playwright.sync_playwright() as pw:
        running = pw.chromium.launch(headless=True)
        try:
            yield running
        finally:
            running.close()


def _open(browser, answer, *, lang="ko", **row):
    page = browser.new_page(viewport={"width": 390, "height": 800})

    def route(route):
        path = route.request.url.split("test.invalid", 1)[1]
        if path == "/":
            route.fulfill(content_type="text/html", body=PAGE % lang)
        elif path == "/api/pc/helper-updates":
            route.fulfill(content_type="application/json", body=json.dumps({"devices": [{**ROW, **row}]}))
        elif path == "/api/pc/helper-updates/link-a":
            route.fulfill(status=answer[0], content_type="application/json", body=json.dumps(answer[1]))
        else:
            route.fulfill(path=str(STATIC / path.lstrip("/")), content_type="application/javascript; charset=utf-8")

    page.route("http://test.invalid/**", route)
    page.goto("http://test.invalid/")
    page.locator("#pcHelperUpdateBanner button").first.wait_for(state="visible")
    return page


@pytest.mark.parametrize("answer,lang,words", [
    ((200, {"ok": True, "state": "applied"}), "ko", "PC가 업데이트 확인을 시작했어요."),
    ((200, {"ok": True, "state": "working"}), "ko", "PC의 답을 기다리고 있어요."),
    (NOT_RUN, "ko", "PC에서 실행하지 못했어요."),
    (NOT_RUN, "en", "The PC didn't run it."),
    ((409, {"ok": False, "error": {"code": "pc_update_offline"}}), "ko", "보내지 못했어요."),
])
def test_the_banner_tells_what_happened(browser, answer, lang, words):
    page = _open(browser, answer, lang=lang)
    try:
        page.locator("#pcHelperUpdateBanner button").first.click()
        page.locator("#pcHelperUpdateBanner p", has_text=words).wait_for(state="visible", timeout=5000)
        assert "요청을 보냈어요" not in page.locator("body").inner_text()
    finally:
        page.close()


def test_a_setting_the_pc_did_not_take_goes_back(browser):
    page = _open(browser, NOT_RUN)
    try:
        box = page.locator(".pc-helper-update-settings input")
        box.click()
        page.locator(".pc-helper-update-settings p", has_text="PC에서 실행하지 못했어요.").wait_for(state="visible")
        assert not page.locator(".pc-helper-update-settings input").is_checked()
    finally:
        page.close()


def test_a_shared_pc_may_be_updated_and_says_why_it_cannot_be_set(browser):
    page = _open(browser, (200, {"ok": True, "state": "applied"}), shared=True)
    try:
        assert page.locator(".pc-helper-update-settings input").is_disabled()
        assert "여러 계정이 함께 쓰는 PC라서" in page.locator(".pc-helper-update-settings").inner_text()
        assert page.locator("#pcHelperUpdateBanner button").first.is_enabled()
    finally:
        page.close()

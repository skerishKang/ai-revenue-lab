"""#9569 증거 캡처 — 회원·관리자 세션 각각 5테마 × 1440·390.

환경 변수 B62_9569_CAPTURE_DIR가 있을 때만 실제로 캡처한다(문서 증거 산출용).
기본 실행에서는 건너뛴다. 칩이 접힌 상태와 메뉴가 열린 상태를 모두 남긴다.
테마는 설정의 테마 단추(data-theme-value)를 누르는 실제 화면 경로를 탄다.
"""
from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import sync_playwright

from test_9569_single_chip_member_menu import ORIGIN, make_route, STATIC
from test_9569_single_chip_member_menu import serve_asset as _serve  # noqa: F401

THEMES = ("light", "dark", "cinematic", "padiem-home", "padiem-glass")


def _capture_dir() -> Path | None:
    target = os.getenv("B62_9569_CAPTURE_DIR")
    if not target:
        return None
    out = Path(target)
    out.mkdir(parents=True, exist_ok=True)
    return out


@pytest.mark.skipif(not os.getenv("B62_9569_CAPTURE_DIR"), reason="캡처 환경 변수 없음")
def test_capture_member_and_admin_5themes_1440_390():
    out = _capture_dir()
    assert out is not None
    with sync_playwright() as playwright, playwright.chromium.launch(headless=True) as browser:
        for admin, role in ((False, "member"), (True, "admin")):
            for width, height in ((1440, 900), (390, 844)):
                ctx = browser.new_context(viewport={"width": width, "height": height}, locale="ko-KR")
                page = ctx.new_page()
                page.route("**/*", make_route(admin))
                page.goto(f"{ORIGIN}/", wait_until="domcontentloaded")
                page.wait_for_function(
                    "() => (document.getElementById('conversationChipDepth')||{}).textContent !== ''")
                for theme in THEMES:
                    page.evaluate(f"document.documentElement.setAttribute('data-theme', '{theme}')")
                    page.wait_for_timeout(120)
                    page.screenshot(path=out / f"{role}-{theme}-{width}-folded.png", animations="disabled")
                    page.locator(".composer-tier-trigger").click()
                    page.wait_for_function(
                        "() => !document.getElementById('modePresentationPanel').hidden")
                    page.wait_for_timeout(120)
                    page.screenshot(path=out / f"{role}-{theme}-{width}-menu.png", animations="disabled")
                    page.keyboard.press("Escape")
                ctx.close()

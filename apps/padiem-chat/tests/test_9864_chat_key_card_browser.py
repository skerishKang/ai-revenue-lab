"""#9864 PR1 — 대화창에 붙인 키의 확인 카드 브라우저 시험.

키를 붙여 보내면 채팅 요청으로 나가지 않고 가린 카드가 뜬다. 취소하면
아무 요청도 나가지 않으며, 등록을 눌러야만 기존 BYOK 등록 호출이 한 번
나간다. 모든 키는 가짜 값이고 API는 하네스가 가로챈다.
"""
from __future__ import annotations

import pytest

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:  # pragma: no cover - lane without playwright
    expect = None
    sync_playwright = None

pytestmark = pytest.mark.skipif(
    sync_playwright is None, reason="playwright not installed")

if sync_playwright is not None:
    from _support.byok_browser_harness import (  # noqa: E402
        FAKE_KEY,
        _assert_no_key_leak,
        _open_harness,
        browser,  # noqa: F401 — pytest fixture re-export
        static_server,  # noqa: F401 — pytest fixture re-export
    )
else:  # pragma: no cover - collects and skips without playwright
    FAKE_KEY = "test-5121-synthetic-key-0123456789abcdef"

    @pytest.fixture(scope="module")
    def browser():
        pytest.skip("playwright not installed")

    @pytest.fixture(scope="module")
    def static_server():
        pytest.skip("playwright not installed")


MASKED = f"{FAKE_KEY[:4]}…{FAKE_KEY[-4:]}"


def _paste_and_submit(page, text: str) -> None:
    page.locator("#messageInput").fill(text)
    page.locator("#sendButton").click()


def test_pasted_key_card_cancel_then_register(browser, static_server) -> None:
    page, state, context = _open_harness(
        browser, static_server, viewport={"width": 1440, "height": 900})
    try:
        _paste_and_submit(page, f"이 키 등록해 줘 {FAKE_KEY}")
        card = page.locator("#messageList .assistant-message")
        expect(card).to_contain_text("키 등록 확인")
        expect(card).to_contain_text(MASKED)
        expect(card).to_contain_text("나만(BYOK)")
        assert page.locator("#messageInput").input_value() == ""
        assert state["byok_counts"]["register"] == 0
        chat_urls = [u for u in state["request_urls"]
                     if u.rstrip("/").endswith(("/api/chat", "/api/chat/stream"))]
        assert chat_urls == [], chat_urls
        _assert_no_key_leak(page, FAKE_KEY)

        # 취소: 어떤 등록·채팅 호출도 나가지 않는다.
        card.get_by_role("button", name="취소").click()
        expect(card).to_contain_text("취소했습니다. 저장된 것은 없습니다.")
        assert state["byok_counts"]["register"] == 0
        assert state["byok_register_bodies"] == []

        # 다시 붙여넣고 등록: self 범위로 정확히 한 번만 나간다.
        _paste_and_submit(page, f"이 키 등록해 줘 {FAKE_KEY}")
        card = page.locator("#messageList .assistant-message").last
        expect(card).to_contain_text(MASKED)
        card.get_by_role("button", name="등록").click()
        expect(card).to_contain_text("등록됐습니다")
        assert state["byok_counts"]["register"] == 1
        assert state["byok_register_bodies"] == [{"key": FAKE_KEY, "scope": "self"}]
        _assert_no_key_leak(page, FAKE_KEY)
    finally:
        context.close()


def test_admin_card_offers_shared_and_tier_scopes(browser, static_server) -> None:
    page, state, context = _open_harness(
        browser, static_server, viewport={"width": 1440, "height": 900})
    try:
        state["key_scope_options"] = ["self", "shared", "tier"]

        # 공용 선택: 등급 칸 없이 scope=shared 로 한 번만 나간다.
        _paste_and_submit(page, f"이 키 등록해 줘 {FAKE_KEY}")
        card = page.locator("#messageList .assistant-message").last
        expect(card).to_contain_text(MASKED)
        scope_select = card.locator("select").first
        expect(scope_select).to_be_visible()
        scope_select.select_option("shared")
        card.get_by_role("button", name="등록").click()
        expect(card).to_contain_text("등록됐습니다")
        assert state["byok_register_bodies"] == [{"key": FAKE_KEY, "scope": "shared"}]

        # 등급별 선택: 등급 칸이 열리고 고른 등급이 함께 나간다.
        _paste_and_submit(page, f"이 키 등록해 줘 {FAKE_KEY}")
        card = page.locator("#messageList .assistant-message").last
        selects = card.locator("select")
        selects.first.select_option("tier")
        expect(selects.nth(1)).to_be_visible()
        selects.nth(1).select_option("pro")
        card.get_by_role("button", name="등록").click()
        expect(card).to_contain_text("등록됐습니다")
        assert state["byok_register_bodies"][-1] == {
            "key": FAKE_KEY, "scope": "tier", "tier": "pro"}
        _assert_no_key_leak(page, FAKE_KEY)
    finally:
        context.close()

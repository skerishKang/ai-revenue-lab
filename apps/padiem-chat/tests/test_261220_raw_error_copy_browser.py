"""Design round (2026-12-20): browser network failures show Korean copy, not raw English."""
from __future__ import annotations

import pytest

pytest.importorskip("playwright.sync_api")

from _support.design_round_harness import (
    close_page, open_browser, open_page,
)

RAW = ("Failed to fetch", "NetworkError", "Load failed", "fetch failed",
       "net::ERR_", "XMLHttpRequest", "timed out")


@pytest.fixture(scope="module")
def browser():
    pw = open_browser()
    browser = pw.chromium.launch(headless=True)
    try:
        yield browser
    finally:
        browser.close()
        pw.stop()


def _assert_no_raw(text: str):
    for needle in RAW:
        assert needle.lower() not in text.lower(), (needle, text)


def test_offline_answer_error_uses_korean_copy(browser):
    page = open_page(browser, "light", abort_prefixes=("/api/chat/stream",))
    try:
        page.wait_for_function(
            "() => window.PadiemAuthSession?.get?.().authenticated === true", timeout=5000)
        page.locator("#messageInput").fill("오프라인 시험 질문")
        page.locator("#sendButton").click()
        box = page.locator(".error-box")
        box.wait_for(state="visible", timeout=8000)
        assert box.locator("strong").inner_text() == "답변을 불러오지 못했습니다."
        message = box.locator("p").first.inner_text()
        assert message == "잠시 후 다시 시도해 주세요."
        _assert_no_raw(box.inner_text())
        assert box.locator(".retry-button").is_visible()
    finally:
        close_page(page)


def test_error_message_helper_filters_network_variants(browser):
    page = open_page(browser, "light")
    try:
        result = page.evaluate(
            """() => {
              const api = window.__padiemLocale;
              const network = [
                "Failed to fetch",
                "TypeError: Failed to fetch",
                "NetworkError when attempting to fetch resource.",
                "Load failed",
                "network request failed",
                "fetch failed",
                "XMLHttpRequest error.",
                "net::ERR_INTERNET_DISCONNECTED",
                "The network connection was lost.",
                "The Internet connection appears to be offline.",
                "A server with the specified hostname could not be found.",
                "Could not connect to the server.",
                "The request timed out.",
              ];
              const plain = ["로그인이 필요합니다.", "잠시 후 다시 시도해 주세요."];
              return {
                network: network.map(m => ({
                  message: m,
                  recognized: api.isNetworkErrorMessage(m),
                  filtered: api.errorMessage(new Error(m), "한국어 안내"),
                  stringFiltered: api.errorMessage(m, "한국어 안내"),
                })),
                plain: plain.map(m => ({
                  message: m,
                  recognized: api.isNetworkErrorMessage(m),
                  kept: api.errorMessage(new Error(m), "한국어 안내"),
                })),
                empty: api.errorMessage(new Error(""), "빈 오류 대체"),
                defaultFallback: api.errorMessage(new Error("Failed to fetch")),
              };
            }"""
        )
        for row in result["network"]:
            assert row["recognized"] is True, row
            assert row["filtered"] == "한국어 안내", row
            assert row["stringFiltered"] == "한국어 안내", row
        for row in result["plain"]:
            assert row["recognized"] is False, row
            assert row["kept"] == row["message"], row
        assert result["empty"] == "빈 오류 대체"
        assert result["defaultFallback"] == "잠시 후 다시 시도해 주세요."
    finally:
        close_page(page)


def test_offline_trash_restore_uses_korean_copy(browser):
    page = open_page(browser, "light", abort_prefixes=("/api/conversations/trash-1/restore",))
    try:
        page.wait_for_function(
            "() => window.PadiemAuthSession?.get?.().authenticated === true", timeout=5000)
        page.locator("#historyTrashToggleButton").click()
        restore = page.locator(".history-trash-restore").first
        restore.wait_for(state="visible", timeout=5000)
        restore.click()
        status = page.locator("#historyActionStatus")
        status.wait_for(state="visible", timeout=5000)
        assert status.inner_text() == "대화를 되돌리지 못했습니다."
        _assert_no_raw(status.inner_text())
    finally:
        close_page(page)


def test_offline_password_reset_request_uses_korean_copy(browser):
    page = open_page(browser, "light", guest=True,
                     abort_prefixes=("/api/auth/password/reset/request",))
    try:
        page.evaluate("() => document.getElementById('guestLoginEntryButton')?.click()")
        page.locator("#passwordResetOpen").click(timeout=5000)
        page.locator("#passwordResetEmail").fill("qa@padiem.local")
        page.locator("#passwordResetRequestSubmit").click()
        error = page.locator("#passwordResetRequestError")
        error.wait_for(state="visible", timeout=5000)
        assert error.inner_text() == "서버가 잠시 답하지 못했습니다. 같은 화면에서 다시 시도해 주세요."
        _assert_no_raw(error.inner_text())
    finally:
        close_page(page)

"""#9346 2단계 — BYOK 한 화면 흐름 브라우저 시험.

공급자 고르기 → 키 붙여넣기 → '키 확인' 한 번(검증 API, 저장 없음) → 같은
화면에서 모델 고르기 → 저장. 실패하면 쉬운 문구가 같은 자리에 뜬다. 모든
API는 Playwright로 가로채고 키는 가짜 값만 쓴다(test_5121 하네스 재사용).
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
    from test_5121_byok_ui_browser import (  # noqa: E402
        FAKE_KEY,
        MANUAL_PROVIDER,
        MODEL,
        PROVIDER,
        REGISTERED_STATUS,
        _assert_no_key_leak,
        _open_custom,
        _open_harness,
        _open_picker,
        browser,  # noqa: F401 — pytest fixture re-export
        static_server,  # noqa: F401 — pytest fixture re-export
    )
else:  # pragma: no cover - collects and skips without playwright
    FAKE_KEY = "test-5121-synthetic-key-0123456789abcdef"
    MANUAL_PROVIDER = "qa-manual"
    MODEL = "qa-model-beam"
    PROVIDER = "opencode-go"
    REGISTERED_STATUS = "등록됨 · 사용 가능"

    @pytest.fixture(scope="module")
    def browser():
        pytest.skip("playwright not installed")

    @pytest.fixture(scope="module")
    def static_server():
        pytest.skip("playwright not installed")


VERIFIED_TEXT = "키가 확인됐어요. 쓸 모델을 골라 주세요."


@pytest.mark.parametrize("viewport", [
    {"width": 1440, "height": 900},
    {"width": 390, "height": 844},
])
def test_one_screen_verify_choose_model_save_and_clear_key(
    browser, static_server, viewport
) -> None:
    page, state, context = _open_harness(browser, static_server, viewport=viewport)
    try:
        _open_picker(page)
        _open_custom(page)
        page.locator("#modeCustomProvider").select_option(PROVIDER)
        key = page.locator("#modeAutoByokKey")
        key.fill(FAKE_KEY)
        page.locator("#modeAutoByokVerify").click()
        expect(page.locator(".mode-custom-message")).to_have_text(VERIFIED_TEXT)
        # The verified model list from the one verify call fills the select.
        model_select = page.locator("#modeCustomModelSelect")
        expect(model_select).to_be_visible()
        assert model_select.locator("option").nth(1).get_attribute("value") == MODEL
        model_select.select_option(MODEL)
        page.locator("#modeAutoByokRegister").click()
        expect(page.locator(".mode-custom-status")).to_have_text(REGISTERED_STATUS)
        assert key.input_value() == "", "paste field must be cleared after save"
        expect(key).to_be_hidden()
        assert state["verify_bodies"] == [{"provider": PROVIDER, "api_key": FAKE_KEY}]
        assert len(state["put_bodies"]) == 1
        _assert_no_key_leak(page, FAKE_KEY)
    finally:
        context.close()


def test_enter_in_key_field_verifies_once(browser, static_server) -> None:
    page, state, context = _open_harness(
        browser, static_server, viewport={"width": 1440, "height": 900})
    try:
        _open_picker(page)
        _open_custom(page)
        page.locator("#modeCustomProvider").select_option(PROVIDER)
        page.locator("#modeAutoByokKey").fill(FAKE_KEY)
        page.locator("#modeAutoByokKey").press("Enter")
        expect(page.locator(".mode-custom-message")).to_have_text(VERIFIED_TEXT)
        assert len(state["verify_bodies"]) == 1
        assert state["put_bodies"] == []
    finally:
        context.close()


@pytest.mark.parametrize("fail, expected", [
    ((502, {"ok": False, "error": {"code": "custom_provider_auth_failed",
                                  "message": "거부"}}),
     "키가 틀렸거나 권한이 없어요. 키를 다시 확인해 주세요."),
    ((502, {"ok": False, "error": {"code": "custom_provider_unavailable",
                                    "message": "불가"}}),
     "공급자에 연결하지 못했어요. 잠시 뒤 다시 확인해 주세요."),
    ((429, {"ok": False, "error": {"code": "custom_provider_rate_limited",
                                    "message": "한도"}}),
     "요청이 너무 많았어요. 잠시 뒤 다시 확인해 주세요."),
])
def test_verify_failures_use_plain_words_and_never_save(
    browser, static_server, fail, expected
) -> None:
    page, state, context = _open_harness(
        browser, static_server, viewport={"width": 1440, "height": 900})
    try:
        _open_picker(page)
        _open_custom(page)
        state["verify_fail"] = fail
        page.locator("#modeCustomProvider").select_option(PROVIDER)
        page.locator("#modeAutoByokKey").fill(FAKE_KEY)
        page.locator("#modeAutoByokVerify").click()
        expect(page.locator(".mode-custom-message")).to_have_text(expected)
        expect(page.locator(".mode-custom-message")).to_have_attribute(
            "data-state", "error")
        expect(page.locator("#modeCustomModelSelect")).to_be_hidden()
        expect(page.locator("#modeAutoByokRegister")).to_be_disabled()
        assert state["put_bodies"] == []
        assert page.locator("#modeAutoByokKey").input_value() == FAKE_KEY
    finally:
        context.close()


def test_changing_key_after_verify_requires_a_fresh_verify(
    browser, static_server
) -> None:
    page, state, context = _open_harness(
        browser, static_server, viewport={"width": 1440, "height": 900})
    try:
        _open_picker(page)
        _open_custom(page)
        page.locator("#modeCustomProvider").select_option(PROVIDER)
        page.locator("#modeAutoByokKey").fill(FAKE_KEY)
        page.locator("#modeAutoByokVerify").click()
        expect(page.locator(".mode-custom-message")).to_have_text(VERIFIED_TEXT)
        expect(page.locator("#modeAutoByokRegister")).to_be_enabled()

        # A different pasted key invalidates the verified candidate.
        page.locator("#modeAutoByokKey").fill("test-5121-synthetic-key-fedcba9876543210")
        expect(page.locator("#modeAutoByokRegister")).to_be_disabled()
        expect(page.locator("#modeCustomModelSelect")).to_be_hidden()

        page.locator("#modeAutoByokVerify").click()
        expect(page.locator(".mode-custom-message")).to_have_text(VERIFIED_TEXT)
        expect(page.locator("#modeAutoByokRegister")).to_be_enabled()
        assert len(state["verify_bodies"]) == 2
        assert state["put_bodies"] == []
    finally:
        context.close()

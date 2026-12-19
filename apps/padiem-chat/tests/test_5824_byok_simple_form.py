"""#5824 + #9346 — '내 API 키' 등록 흐름 계약.

- 처음 열면 키 입력 한 칸과 '등록' 버튼 하나가 보이고 고급 영역은 접힌다.
- 붙여넣기 감지 또는 수동 공급사 선택 뒤 모델을 고른다.
- 등록은 검증 API를 한 번 부르고 성공할 때만 저장한다. 실패는 같은 자리에
  표시하며 저장하지 않는다.
- 성공하면 '등록됨 · 사용 가능'
  한 줄과 '삭제'만 남는다. 키 원문은 저장 뒤 입력칸에서 지워진다;
- 공급사·모델 칸은 빈 칸 + 일반 설명으로 시작한다. 어떤 공급사·모델
  이름도 기본값이 아니다;

헤드리스 화면 확인: 1440×900과 390×844에서 가로 넘침 0, 콘솔 오류 0.

locale.js 문구 키(ko·en)는 별도 문자열 시험으로 단정한다. 브라우저 시험은
test_5121_byok_ui_browser.py의 하네스(실제 product-capabilities.js 실행, 모든
API 호출은 Playwright로 가로챔 — 실제 백엔드·공급사 호출 없음)을 재사용한다.
"""

from __future__ import annotations

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import expect  # noqa: E402

from _support.byok_browser_harness import (  # noqa: E402
    FAKE_KEY,
    MANUAL_MODELS,
    MANUAL_PROVIDER,
    MODEL,
    PROVIDER,
    REGISTERED_STATUS,
    _open_custom,
    _open_harness,
    _open_picker,
    browser,  # noqa: F401 — pytest fixture re-export
    static_server,  # noqa: F401 — pytest fixture re-export
)

# #8060: shipped reads live in _support; the copy ownership contracts stay.
from _support import byok_simple_form_source as sheets

BYOK_LOCALE_KEYS = (
    "byok-verify",
    "byok-verifying",
    "byok-verified",
    "byok-save",
    "byok-saving",
    "byok-provider-required",
    "byok-detect-found",
    "byok-detect-failed",
    "byok-verify-required",
    "byok-verify-key-wrong",
    "byok-verify-network",
    "byok-verify-rate-limited",
    "byok-verify-unsupported",
    "byok-registered",
    "byok-select-placeholder",
    "byok-advanced-summary",
)


def test_locale_declares_the_byok_keys_in_ko_and_en() -> None:
    locale = sheets.locale_source()
    _, after = locale.split("ko: {", 1)
    ko = after.split("en: {", 1)[0]
    en = after.split("en: {", 1)[1]
    for block in (ko, en):
        for key in BYOK_LOCALE_KEYS:
            assert f'"{key}"' in block, key


def test_module_has_no_second_key_form_and_no_autodetect_button() -> None:
    """The old duplicates are gone from the module source, not just hidden."""
    source = sheets.capabilities_js()
    assert "modeCustomApiKey" not in source
    assert "modeAutoByokResult" not in source
    assert "autoDetectButton" not in source
    assert "autoCard" not in source
    # CTO 정정: detect is called only to fill the provider field; the old
    # auto-register endpoint stays out of this UI and detect never saves.
    assert '"/api/byok/detect"' in source
    assert '"/api/byok/register"' not in source
    assert "detectProviderFromKey" in source
    assert "modeAutoByokVerify" not in source
    # The advanced section owns no key field of its own.
    advanced_children = source.split("customAdvanced.append(\n", 1)[1].split(");", 1)[0]
    for forbidden in ("autoKeyInput", "autoRegisterButton", "customVerifyButton",
                      "customKeyHintEl"):
        assert forbidden not in advanced_children, forbidden
    for required in ("customProviderSelect", "customModelSelect", "customModelInput"):
        assert required in advanced_children


def test_screen_strings_never_invent_provider_or_model_names() -> None:
    """Copy lines rendered by the module itself carry no supplier/model id."""
    source = sheets.capabilities_js()
    copy_block = source.split("const CUSTOM_COPY = Object.freeze({", 1)[1].split(
        "const CUSTOM_LOCALE_KEYS", 1
    )[0]
    assert PROVIDER not in copy_block
    assert MODEL not in copy_block
    assert "beam-free" not in copy_block
    # No default endpoint is ever rendered into the address field.
    assert "default_endpoint" not in copy_block


@pytest.mark.parametrize("viewport", [
    {"width": 1440, "height": 900},
    {"width": 390, "height": 844},
])
def test_headless_first_open_no_overflow_no_console_errors(browser, static_server, viewport) -> None:
    page, state, context = _open_harness(browser, static_server, viewport=viewport)
    console_errors: list[str] = []
    page.on(
        "console",
        lambda message: console_errors.append(message.text)
        if message.type == "error" else None,
    )
    page.on("pageerror", lambda error: console_errors.append(str(error)))
    try:
        _open_picker(page)
        _open_custom(page)

        # First open: one key input and one register button, advanced collapsed,
        # and no provider/model id anywhere on the screen.
        credential = page.locator(".mode-custom-credential")
        inputs = credential.locator("input:visible")
        assert inputs.count() == 1
        assert inputs.first.get_attribute("id") == "modeAutoByokKey"
        expect(page.locator("#modeCustomProvider")).to_be_hidden()
        expect(page.locator("#modeCustomModelSelect")).to_be_hidden()
        expect(page.locator("#modeCustomModelInput")).to_be_hidden()
        buttons = credential.locator("button:visible")
        assert buttons.count() == 1
        assert page.locator("#modeAutoByokRegister").inner_text().strip() == "등록"
        expect(page.locator("#modeAutoByokRegister")).to_be_enabled()
        expect(page.locator(".mode-custom-status")).to_be_hidden()
        expect(page.locator(".mode-custom-message")).to_be_hidden()
        assert page.locator("#modeCustomAdvanced").evaluate("el => el.open") is False
        screen_text = page.locator("body").inner_text()
        assert PROVIDER not in screen_text
        assert MODEL not in screen_text

        # 가로 넘침 0: the document never scrolls sideways and no visible
        # element pokes out of the viewport.
        metrics = page.evaluate(
            """() => ({
              scrollWidth: document.documentElement.scrollWidth,
              clientWidth: document.documentElement.clientWidth,
            })"""
        )
        assert metrics["scrollWidth"] <= metrics["clientWidth"]
        offenders = page.evaluate(
            """() => {
              const limit = window.innerWidth;
              const out = [];
              document.querySelectorAll('body *').forEach((el) => {
                if (!(el instanceof HTMLElement) && !(el instanceof SVGElement)) return;
                const style = getComputedStyle(el);
                if (style.display === 'none' || style.visibility === 'hidden') return;
                const rect = el.getBoundingClientRect();
                if (rect.width === 0 && rect.height === 0) return;
                if (rect.right > limit + 0.5 || rect.left < -0.5) {
                  out.push(el.tagName + '.' + String(el.className).slice(0, 40));
                }
              });
              return out;
            }"""
        )
        assert offenders == [], offenders

        assert console_errors == [], console_errors
        assert state["credential_gets"] >= 1
        assert all(url.startswith(static_server) for url in state["request_urls"])
    finally:
        context.close()


def test_verify_failure_shows_plain_message_and_saves_nothing(browser, static_server) -> None:
    page, state, context = _open_harness(
        browser, static_server, viewport={"width": 1440, "height": 900}
    )
    try:
        _open_picker(page)
        _open_custom(page)

        # Failure path: one plain message, no save, and the key is kept for retry.
        state["verify_fail"] = (502, {
            "ok": False,
            "error": {"code": "custom_provider_auth_failed",
                      "message": "공급사가 API 키를 거부했습니다."},
        })
        page.locator("#modeCustomAdvanced summary").click()
        page.locator("#modeCustomProvider").select_option(MANUAL_PROVIDER)
        page.locator("#modeCustomModelInput").fill(MANUAL_MODELS[0])
        page.locator("#modeAutoByokKey").fill(FAKE_KEY)
        page.locator("#modeAutoByokRegister").click()
        expect(page.locator(".mode-custom-message")).to_have_text(
            "키가 틀렸거나 권한이 없어요. 키를 다시 확인해 주세요.")
        expect(page.locator(".mode-custom-message")).to_have_attribute(
            "data-state", "error"
        )
        assert page.locator("#modeCustomAdvanced").evaluate("el => el.open") is True
        assert state["verify_bodies"] == [{"provider": MANUAL_PROVIDER, "api_key": FAKE_KEY}]
        assert state["put_bodies"] == []
        assert state["byok_counts"] == {"detect": 0, "register": 0}
        # The key stays in the field so the member can fix and retry; the
        # chosen model remains available for retry.
        assert page.locator("#modeAutoByokKey").input_value() == FAKE_KEY
        assert page.locator("#modeCustomProvider").input_value() == MANUAL_PROVIDER
        expect(page.locator("#modeCustomModelInput")).to_be_visible()
        expect(page.locator("#modeAutoByokRegister")).to_be_enabled()
        screen_text = page.locator("body").inner_text()
        assert PROVIDER not in screen_text
        assert MODEL not in screen_text
        assert MANUAL_MODELS[0] not in screen_text
    finally:
        context.close()


def test_success_state_is_one_status_line_plus_delete(browser, static_server) -> None:
    page, state, context = _open_harness(
        browser, static_server, viewport={"width": 390, "height": 844}
    )
    try:
        _open_picker(page)
        _open_custom(page)
        page.locator("#modeCustomAdvanced summary").click()
        page.locator("#modeCustomProvider").select_option(PROVIDER)
        page.locator("#modeAutoByokKey").fill(FAKE_KEY)
        page.locator("#modeCustomModelSelect").select_option(MODEL)
        page.locator("#modeAutoByokRegister").click()
        expect(page.locator(".mode-custom-status")).to_have_text(REGISTERED_STATUS)
        # One status line, one delete button, no key input, no verify/save
        # button, no second message repeating the status.
        credential = page.locator(".mode-custom-credential")
        expect(credential.locator("#modeAutoByokKey")).to_be_hidden()
        expect(credential.locator("#modeAutoByokRegister")).to_be_hidden()
        expect(credential.locator(".mode-custom-delete")).to_be_visible()
        expect(page.locator(".mode-custom-message")).to_be_hidden()
        visible_texts = page.locator(".mode-custom-credential :visible").all_inner_texts()
        assert sum(REGISTERED_STATUS in line for line in visible_texts) == 1
        assert not any(FAKE_KEY in line for line in visible_texts)
        # The detection-failure copy never appears on the success path.
        assert not any("고급 영역에서 직접 선택" in line for line in visible_texts)
        assert MANUAL_PROVIDER not in " ".join(visible_texts)
        assert state["credential_gets"] >= 1
    finally:
        context.close()

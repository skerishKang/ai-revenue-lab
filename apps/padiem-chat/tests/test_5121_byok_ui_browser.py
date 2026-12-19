"""#5121 PADIEM Custom customer UI in a real Chromium at PC and mobile sizes.

The real product-capabilities.js and mode-presentation.css run in Chromium. All
API calls are intercepted by Playwright: no PADIEM backend, B14, Engine or
provider is contacted, and no paid provider call is made.

#5824 rewrote the lane into one simple form: a single key input with a single
등록 button, the advanced section collapsed until the user opens it or the
detection fails, a one-line status plus 삭제 once registered, and no
provider/model name as a default, placeholder or pre-selection anywhere.
"""

from __future__ import annotations

import json
from urllib.parse import urlsplit

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import expect  # noqa: E402

from _support.byok_browser_harness import (  # noqa: E402
    CUSTOM_ENDPOINT,
    DEFAULT_ENDPOINT,
    DISPLAY_NAME,
    FAKE_KEY,
    MANUAL_MODELS,
    MANUAL_PROVIDER,
    MODEL,
    PROVIDER,
    REGISTERED_STATUS,
    _assert_first_open_shape,
    _assert_no_key_leak,
    _assert_panel_inside_viewport,
    _open_custom,
    _open_harness,
    _open_picker,
    browser,
    static_server,
)


def test_first_open_shows_one_input_one_button_and_no_errors(browser, static_server) -> None:
    page, state, context = _open_harness(browser, static_server, viewport={"width": 1280, "height": 900})
    try:
        _open_picker(page)
        _assert_panel_inside_viewport(page, 1280, 900)
        expect(page.locator("[data-mode-title]")).to_have_text("모델 · 생각 깊이")
        expect(page.locator("#modeCustomTitle")).to_have_text("내 API 키")
        expect(page.locator(".mode-custom-heading")).not_to_contain_text("(Padiem Custom)")
        assert page.locator(
            ".mode-custom-heading .status-spark, .mode-custom-heading svg,"
            " .mode-custom-heading img, .mode-custom-heading [aria-hidden='true']"
        ).count() == 0
        panel_text = page.locator(".mode-presentation-panel").inner_text()
        assert "업데이트 내역" not in panel_text
        assert "연결 테스트" not in panel_text

        custom_option = page.locator('[data-mode-value="custom"]')
        assert custom_option.is_enabled()
        assert DISPLAY_NAME in custom_option.inner_text()
        # #6828: the grade row never names the supplier or an internal model id.
        assert PROVIDER not in custom_option.inner_text()
        assert MODEL not in custom_option.inner_text()
        assert "Padiem Free" in page.locator('[data-mode-value="free"]').inner_text()

        _open_custom(page)
        _assert_first_open_shape(page)
        assert state["credential_gets"] >= 1
        # Every request stayed on the local harness: no provider endpoint at all.
        assert all(url.startswith(static_server) for url in state["request_urls"])
    finally:
        context.close()


def test_desktop_register_replace_delete_and_selection(browser, static_server) -> None:
    page, state, context = _open_harness(browser, static_server, viewport={"width": 1280, "height": 900})
    try:
        _open_picker(page)
        _open_custom(page)
        _assert_first_open_shape(page)

        # #9346 2단계: provider on the main screen, key, one 키 확인, then the
        # model choice appears on the same screen, then 저장.
        page.locator("#modeCustomAdvanced summary").click()
        provider_select = page.locator("#modeCustomProvider")
        expect(provider_select).to_be_visible()
        assert provider_select.locator("option").nth(0).get_attribute("value") == ""
        assert provider_select.locator("option").nth(0).inner_text() == "선택하세요"
        provider_select.select_option(PROVIDER)
        expect(page.locator("#modeCustomModelSelect")).to_be_visible()
        key_input = page.locator("#modeAutoByokKey")
        key_input.fill(FAKE_KEY)
        assert key_input.input_value() == FAKE_KEY  # kept until the save
        model_select = page.locator("#modeCustomModelSelect")
        expect(model_select).to_be_visible()
        assert model_select.input_value() == ""  # no model pre-picked
        model_select.select_option(MODEL)
        page.locator("#modeAutoByokRegister").click()

        expect(page.locator(".mode-custom-status")).to_have_text(REGISTERED_STATUS)
        # success is the one-line status plus 삭제 — no second message
        # repeating it, no key input left behind.
        expect(page.locator(".mode-custom-message")).to_be_hidden()
        expect(key_input).to_be_hidden()
        assert key_input.input_value() == ""
        _assert_no_key_leak(page, FAKE_KEY)
        delete_button = page.locator(".mode-custom-delete")
        expect(delete_button).to_be_visible()
        expect(page.locator("#modeAutoByokRegister")).to_be_hidden()
        assert page.locator("#modeAutoByokVerify").count() == 0

        assert state["verify_bodies"] == [{"provider": PROVIDER, "api_key": FAKE_KEY}]
        assert len(state["put_bodies"]) == 1
        assert json.loads(state["put_bodies"][0]) == {"provider": PROVIDER, "api_key": FAKE_KEY}

        # The saved custom provider/model is the selection the Chat request uses.
        custom_option = page.locator('[data-mode-value="custom"]')
        custom_option.click()
        expect(page.locator(".mode-presentation-panel")).to_be_hidden()
        # #9569: 칩은 "등급 · 생각 깊이 ▾" 모양이라 등급 이름은 첫 스팬에 있다.
        assert page.locator(".model-pill span").first.inner_text().strip() == "Padiem Custom"
        assert page.locator(".model-pill").get_attribute("data-model-selection") == "custom"
        selection = page.evaluate("() => window.PadiemCustomSelection.get()")
        assert selection == {"provider": PROVIDER, "model": MODEL, "reasoning_effort": None}

        # Delete moves the key to the 30-day trash instead of erasing it.
        # The provider query parameter is used and no request body.
        page.locator(".model-pill").click()
        delete_button.click()
        expect(page.locator(".mode-custom-message")).to_have_text(
            "API 키를 휴지통으로 이동했습니다. 30일 뒤 자동으로 삭제됩니다."
        )
        assert len(state["delete_urls"]) == 1
        deleted = urlsplit(state["delete_urls"][0])
        assert deleted.path == "/api/chat/custom/credential"
        assert deleted.query == f"provider={PROVIDER}"
        # Back to the simple first-open shape while the key sits in trash.
        expect(page.locator(".mode-custom-status")).to_be_hidden()
        expect(page.locator("#modeAutoByokKey")).to_be_visible()
        expect(page.locator("#modeAutoByokRegister")).to_be_visible()
        # The section's own 삭제 button only; the trash carries its 영구 삭제.
        expect(page.get_by_role("button", name="삭제", exact=True)).to_be_hidden()
        _assert_no_key_leak(page, FAKE_KEY)

        # The trashed key is listed in the trash with restore and permanent
        # delete, masked to its last four characters only.
        trash = page.locator(".mode-custom-trash")
        expect(trash).to_be_visible()
        expect(trash).to_contain_text("휴지통")
        expect(trash).to_contain_text(f"…{FAKE_KEY[-4:]}")
        restore_button = trash.get_by_role("button", name="복원")
        expect(restore_button).to_be_visible()
        expect(trash.get_by_role("button", name="영구 삭제")).to_be_visible()

        # Restoring brings the same key back onto the live list.
        restore_button.click()
        expect(page.locator(".mode-custom-message")).to_have_text("키를 복원했습니다.")
        assert len(state["restore_urls"]) == 1
        restored = urlsplit(state["restore_urls"][0])
        assert restored.path == "/api/chat/custom/credential/restore"
        assert restored.query == f"provider={PROVIDER}"
        expect(page.locator(".mode-custom-status")).to_have_text(REGISTERED_STATUS)
        expect(page.locator("#modeAutoByokKey")).to_be_hidden()
        expect(page.get_by_role("button", name="삭제", exact=True)).to_be_visible()
        expect(trash).to_be_hidden()
        _assert_no_key_leak(page, FAKE_KEY)

        assert all(url.startswith(static_server) for url in state["request_urls"])
        assert all(FAKE_KEY not in url for url in state["request_urls"])
    finally:
        context.close()


def test_multi_provider_manual_model_endpoint_model_list_and_connection_test(
    browser, static_server
) -> None:
    page, state, context = _open_harness(
        browser, static_server, viewport={"width": 1280, "height": 900}
    )
    try:
        _open_picker(page)
        _open_custom(page)
        page.locator("#modeCustomAdvanced summary").click()
        provider_select = page.locator("#modeCustomProvider")
        expect(provider_select).to_be_visible()
        expect(provider_select.locator("option")).to_have_count(3)
        assert provider_select.locator("option").nth(0).get_attribute("value") == ""
        assert provider_select.locator("option").nth(1).get_attribute("value") == PROVIDER
        assert provider_select.locator("option").nth(2).get_attribute("value") == MANUAL_PROVIDER

        provider_select.select_option(MANUAL_PROVIDER)
        # Before a successful verify the model control stays hidden; the
        # endpoint lives in the advanced section and suggests no address.
        expect(page.locator("#modeCustomModelInput")).to_be_visible()
        expect(page.locator("#modeCustomModelSelect")).to_be_hidden()
        expect(page.locator("#modeCustomEndpoint")).to_be_visible()
        assert page.locator("#modeCustomEndpoint").get_attribute("placeholder") == (
            "https://<your-endpoint>/v1"
        )
        assert page.locator("#modeCustomEndpoint").input_value() == ""

        # Lane choice without a verified key opens the flow at the key field
        # (provider already chosen) and makes no selection.
        page.locator('[data-mode-value="custom"]').click()
        expect(page.locator("#modeCustomModelInput")).to_be_focused()
        assert page.evaluate("() => window.PadiemCustomSelection.get()") is None

        page.locator("#modeCustomEndpoint").fill(CUSTOM_ENDPOINT)
        page.locator("#modeAutoByokKey").fill(FAKE_KEY)
        model_input = page.locator("#modeCustomModelInput")
        expect(model_input).to_be_visible()
        model_input.fill(MANUAL_MODELS[0])
        page.locator("#modeAutoByokRegister").click()
        expect(page.locator(".mode-custom-status")).to_have_text(REGISTERED_STATUS)
        assert state["verify_bodies"] == [{
            "provider": MANUAL_PROVIDER, "api_key": FAKE_KEY, "endpoint": CUSTOM_ENDPOINT}]
        expect(page.locator(".mode-custom-message")).to_be_hidden()

        saved = json.loads(state["put_bodies"][-1])
        assert saved == {
            "provider": MANUAL_PROVIDER,
            "api_key": FAKE_KEY,
            "endpoint": CUSTOM_ENDPOINT,
        }
        _assert_no_key_leak(page, FAKE_KEY)

        # The model list and the connection test are real server calls made
        # only after a key exists. No provider origin is contacted by the page.
        load_models = page.locator(".mode-custom-model-load")
        expect(load_models).to_be_visible()
        load_models.click()
        expect(page.locator(".mode-custom-message")).to_have_text(
            "사용할 수 있는 모델을 불러왔습니다."
        )
        assert state["model_gets"] == [MANUAL_PROVIDER]
        datalist = page.locator("#modeCustomModelOptions option")
        expect(datalist).to_have_count(len(MANUAL_MODELS))
        assert page.locator("#modeCustomModelInput").get_attribute("list") == (
            "modeCustomModelOptions"
        )

        test_button = page.locator(".mode-custom-test")
        expect(test_button).to_be_visible()
        test_button.click()
        expect(page.locator(".mode-custom-message")).to_have_text(
            "키가 잘 연결되었습니다."
        )
        assert state["test_gets"] == [MANUAL_PROVIDER]

        page.locator('[data-mode-value="custom"]').click()
        expect(page.locator(".mode-presentation-panel")).to_be_hidden()
        selection = page.evaluate("() => window.PadiemCustomSelection.get()")
        assert selection == {"provider": MANUAL_PROVIDER, "model": MANUAL_MODELS[0], "reasoning_effort": None}
        assert page.locator(".model-pill").get_attribute("data-model-selection") == "custom"

        assert all(url.startswith(static_server) for url in state["request_urls"])
        assert all(FAKE_KEY not in url for url in state["request_urls"])
    finally:
        context.close()


def test_verify_then_choose_model_then_save_without_exposing_the_key(
    browser, static_server
) -> None:
    """#9346 2단계: provider → paste → 키 확인(verify 1회) → model choice on the
    same screen → 저장(PUT). The advanced section stays collapsed throughout."""
    page, state, context = _open_harness(browser, static_server, viewport={"width": 1280, "height": 900})
    console = []
    page.on("console", lambda message: console.append(message.text))
    try:
        _open_picker(page)
        _open_custom(page)
        assert page.locator("#modeCustomAdvanced").evaluate("el => el.open") is False
        page.locator("#modeCustomAdvanced summary").click()
        page.locator("#modeCustomProvider").select_option(MANUAL_PROVIDER)
        key = page.locator("#modeAutoByokKey")
        key.fill(FAKE_KEY)
        expect(page.locator("#modeCustomModelInput")).to_be_visible()
        page.locator("#modeCustomModelInput").fill(MANUAL_MODELS[0])
        page.locator("#modeAutoByokRegister").click()
        expect(page.locator(".mode-custom-status")).to_have_text(REGISTERED_STATUS)
        expect(page.locator(".mode-custom-message")).to_be_hidden()
        assert key.input_value() == ""
        expect(key).to_be_hidden()
        assert page.locator("#modeCustomAdvanced").evaluate("el => el.open") is True
        assert page.evaluate("window.PadiemCustomSelection.get()") == {
            "provider": MANUAL_PROVIDER, "model": MANUAL_MODELS[0], "reasoning_effort": None,
        }
        assert state["verify_bodies"] == [{"provider": MANUAL_PROVIDER, "api_key": FAKE_KEY}]
        assert len(state["put_bodies"]) == 1
        assert state["byok_counts"] == {"detect": 0, "register": 0}
        assert not any(FAKE_KEY in line for line in console)
        _assert_no_key_leak(page, FAKE_KEY)
        assert all(url.startswith(static_server) for url in state["request_urls"])
    finally:
        context.close()


def test_mobile_custom_key_form_fits_and_stays_touch_sized(browser, static_server) -> None:
    page, state, context = _open_harness(browser, static_server, viewport={"width": 390, "height": 844})
    try:
        _open_picker(page)
        _assert_panel_inside_viewport(page, 390, 844)
        _open_custom(page)
        _assert_first_open_shape(page)

        key_input = page.locator("#modeAutoByokKey")
        box = page.locator(".mode-presentation-panel").bounding_box()
        assert box is not None
        assert box["width"] <= 390
        register_box = page.locator("#modeAutoByokRegister").bounding_box()
        assert register_box is not None and register_box["height"] >= 44
        assert key_input.bounding_box()["height"] >= 44

        page.locator("#modeCustomAdvanced summary").click()
        page.locator("#modeCustomProvider").select_option(PROVIDER)
        key_input.fill(FAKE_KEY)
        page.locator("#modeCustomModelSelect").select_option(MODEL)
        page.locator("#modeAutoByokRegister").click()
        expect(page.locator(".mode-custom-status")).to_have_text(REGISTERED_STATUS)
        assert key_input.input_value() == ""
        _assert_no_key_leak(page, FAKE_KEY)
        _assert_panel_inside_viewport(page, 390, 844)
    finally:
        context.close()


def test_mobile_picker_scrolls_internally_to_reach_the_key_actions(
    browser, static_server
) -> None:
    page, state, context = _open_harness(
        browser, static_server, viewport={"width": 390, "height": 560}
    )
    try:
        _open_picker(page)
        _open_custom(page)

        metrics = page.evaluate(
            """() => {
              const panel = document.querySelector('.mode-presentation-panel');
              const style = getComputedStyle(panel);
              return {
                scrollHeight: panel.scrollHeight,
                clientHeight: panel.clientHeight,
                overflowY: style.overflowY,
                overscroll: style.overscrollBehavior,
                pageY: window.scrollY,
              };
            }"""
        )
        assert metrics["overflowY"] == "auto"
        assert metrics["overscroll"] == "contain"
        assert metrics["scrollHeight"] > metrics["clientHeight"]
        assert metrics["pageY"] == 0

        page.evaluate(
            "() => { const panel = document.querySelector('.mode-presentation-panel'); panel.scrollTop = panel.scrollHeight; }"
        )
        assert page.evaluate(
            "() => document.querySelector('.mode-presentation-panel').scrollTop"
        ) > 0
        assert page.evaluate("() => window.scrollY") == 0

        register = page.locator("#modeAutoByokRegister")
        register.scroll_into_view_if_needed()
        expect(register).to_be_visible()
        panel_box = page.locator(".mode-presentation-panel").bounding_box()
        register_box = register.bounding_box()
        assert panel_box is not None and register_box is not None
        assert register_box["y"] >= panel_box["y"] - 0.5
        assert register_box["y"] + register_box["height"] <= panel_box["y"] + panel_box["height"] + 0.5
        _assert_panel_inside_viewport(page, 390, 560)
        _assert_no_key_leak(page, FAKE_KEY)
    finally:
        context.close()


def test_dark_mode_keeps_the_picker_and_key_form_readable(browser, static_server) -> None:
    page, state, context = _open_harness(browser, static_server, viewport={"width": 1280, "height": 900})
    try:
        page.evaluate(
            """() => {
              document.documentElement.dataset.theme = 'dark';
              document.documentElement.style.setProperty('--text', '#eef2f7');
              document.documentElement.style.setProperty('--muted', '#a9b4c0');
            }"""
        )
        _open_picker(page)
        background = page.evaluate(
            "() => getComputedStyle(document.querySelector('.mode-presentation-panel')).backgroundColor"
        )
        assert "14, 18, 26" in background
        expect(page.locator("#modeCustomTitle")).to_be_visible()
        _open_custom(page)
        _assert_first_open_shape(page)
    finally:
        context.close()


def test_expired_session_shows_the_login_state_without_opening_the_key_form(
    browser, static_server
) -> None:
    page, state, context = _open_harness(
        browser, static_server, viewport={"width": 1280, "height": 900}, auth_mode="expired"
    )
    try:
        _open_picker(page)
        custom_option = page.locator('[data-mode-value="custom"]')
        expect(custom_option).to_be_disabled()
        assert "세션 만료" in custom_option.inner_text()
        guest_note = page.locator(".mode-custom-guest-note")
        expect(guest_note).to_be_visible()
        expect(guest_note).to_contain_text("로그인이 만료되었습니다")
        expect(page.locator(".mode-custom-credential")).to_be_hidden()
        assert state["credential_gets"] == 0
    finally:
        context.close()

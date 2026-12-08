from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

from playwright.async_api import Page, Route, async_playwright


BASE_URL = os.environ.get("B62_QA_BASE_URL", "http://127.0.0.1:8765")
OUT_DIR = Path(os.environ.get("B62_QA_OUT_DIR", ".tmp/b62-browser-qa"))
OUT_DIR.mkdir(parents=True, exist_ok=True)

# #4743 derives tier availability from the server-verified member grade, so an
# anonymous page exposes only `free` by design (member_grade_access.py: missing
# membership evidence never grants a paid tier). This suite certifies the tier
# picker for a signed-in member — the case its assertions describe — exactly as
# the other B62 browser QA suites stub /api/auth/status. Before this stub the
# suite ran as a guest and asserted `plus` was selectable, so it failed on every
# run after #4743 even though the page was behaving as designed.
MEMBER_GRADE = os.environ.get("B62_MODE_QA_MEMBER_GRADE", "plus")
TIER_VALUES = ("free", "plus", "pro", "max")
# PADIEM Custom is a customer-key lane, not a fifth tier. The fixture uses
# synthetic provider ids so the presentation QA stays provider-neutral.
CUSTOM_PROVIDER_FIXTURE = {
    "ok": True,
    "credentials": [],
    "providers": [
        {
            "provider": "qa-custom-provider",
            "model": "qa-custom-provider/qa-model",
            "display_name": "Padiem Custom (QA)",
            "models": ["qa-custom-provider/qa-model"],
            "default_endpoint": "https://qa-provider.example.test/v1",
            "supports_custom_endpoint": True,
            "supports_model_listing": False,
            "supports_connection_test": False,
            "manual_model": False,
        }
    ],
}


async def _stub_member_session(page: Page) -> list[str]:
    async def auth_status(route: Route) -> None:
        await route.fulfill(
            status=200,
            content_type="application/json; charset=utf-8",
            body=json.dumps(
                {
                    "ready": True,
                    "authenticated": True,
                    "history_ready": True,
                    "project_files_ready": False,
                    "session_state": "signed_in",
                    "member_grade": MEMBER_GRADE,
                    "user": {
                        "id": "usr_mode_presentation_fixture",
                        "email": "mode-presentation@example.test",
                        "name": "Mode Presentation QA",
                        "picture": "",
                    },
                },
                ensure_ascii=False,
            ),
        )

    async def model_selection(route: Route) -> None:
        await route.fulfill(
            status=200,
            content_type="application/json; charset=utf-8",
            body=json.dumps(
                {
                    "ok": True,
                    "selection": {"tier": MEMBER_GRADE},
                    "restorable_tier": MEMBER_GRADE,
                },
                ensure_ascii=False,
            ),
        )

    custom_methods: list[str] = []

    async def custom_credential(route: Route) -> None:
        custom_methods.append(route.request.method)
        await route.fulfill(
            status=200,
            content_type="application/json; charset=utf-8",
            body=json.dumps(CUSTOM_PROVIDER_FIXTURE, ensure_ascii=False),
        )

    await page.route("**/api/auth/status", auth_status)
    await page.route("**/api/account/model-selection", model_selection)
    await page.route("**/api/chat/custom/credential", custom_credential)
    return custom_methods


THEMES = (
    ("light", "?theme=light"),
    ("dark", "?theme=dark"),
    ("cinematic", "?theme=cinematic"),
    ("padiem-home", "?theme=padiem-home"),
    ("padiem-glass", "?theme=padiem-glass&glass=female"),
)


async def _no_horizontal_overflow(page: Page, name: str) -> None:
    scroll_width = await page.evaluate("document.documentElement.scrollWidth")
    inner_width = await page.evaluate("window.innerWidth")
    if scroll_width > inner_width + 1:
        raise AssertionError(f"horizontal overflow at {name}: {scroll_width}>{inner_width}")


async def _wait_custom_state(page: Page, *, name: str, expected: str) -> None:
    # Auth refresh and panel open can both request the credential status, so the
    # card briefly re-enters the loading state. Wait for the rendered state to
    # stay settled instead of sampling a single transient paint.
    deadline = asyncio.get_running_loop().time() + 8
    stable_since: float | None = None
    while asyncio.get_running_loop().time() < deadline:
        current = await page.evaluate(
            "() => document.querySelector('[data-mode-value=\"custom\"] .mode-option-state')"
            "?.textContent?.trim() || ''"
        )
        now = asyncio.get_running_loop().time()
        if current == expected:
            if stable_since is None:
                stable_since = now
            elif now - stable_since >= 0.3:
                return
        else:
            stable_since = None
        await asyncio.sleep(0.05)
    raise AssertionError(f"PADIEM Custom state did not settle to {expected!r} at {name}")


async def _exercise(page: Page, *, name: str, custom_methods: list[str]) -> dict[str, Any]:
    pill = page.locator(".model-pill")
    await pill.wait_for(state="visible")
    expected_grade_label = "Padiem Plus" if MEMBER_GRADE == "plus" else "Padiem Free"
    await page.wait_for_function(
        "expected => document.querySelector('.model-pill span:first-child')?.textContent === expected",
        arg=expected_grade_label,
    )

    if await pill.get_attribute("role") != "button":
        raise AssertionError(f"tier pill is not keyboard-operable at {name}")
    if await pill.get_attribute("aria-haspopup") != "dialog":
        raise AssertionError(f"tier pill does not advertise dialog at {name}")

    await pill.focus()
    await page.keyboard.press("Enter")
    panel = page.locator("#modePresentationPanel")
    await panel.wait_for(state="visible")

    # #9569: 등급 목록은 클릭 대상이 아니다 — 내 등급 표시만 있고 목록은 숨는다.
    tier_list = panel.locator(".mode-option-list")
    if await tier_list.get_attribute("hidden") is None and not await tier_list.is_hidden():
        raise AssertionError(f"tier list must stay hidden in the member menu at {name}")
    if expected_grade_label not in (await panel.locator("[data-my-grade]").inner_text()):
        raise AssertionError(f"my-grade banner missing at {name}")

    custom_section = page.locator("#byokSettingsSection section.mode-custom-section")
    if await custom_section.count() != 1:
        raise AssertionError(f"PADIEM Custom must be one independent section at {name}")
    custom_option = custom_section.locator('[data-mode-value="custom"]')
    if await custom_option.count() != 1:
        raise AssertionError(f"PADIEM Custom must expose exactly one option at {name}")
    if await panel.locator('.mode-option-list [data-mode-value="custom"]').count() != 0:
        raise AssertionError(f"PADIEM Custom must not join the PADIEM tier list at {name}")
    option_values = await panel.locator("[data-mode-value]").evaluate_all(
        "els => els.map(el => el.dataset.modeValue)"
    )
    if sorted(option_values) != sorted(TIER_VALUES):
        raise AssertionError(f"unexpected model-card rows at {name}: {option_values!r}")
    # 등급 행은 DOM에만 있고 화면·클릭 대상이 아니다(#9569).
    if await panel.locator('[data-mode-value="plus"]:visible').count() != 0:
        raise AssertionError(f"tier rows must not be visible controls at {name}")

    selected = panel.locator(f'[data-mode-value="{MEMBER_GRADE}"]')
    if await selected.get_attribute("aria-pressed") != "true":
        raise AssertionError(f"{MEMBER_GRADE} must be the default selected tier at {name}")
    for locked in ("pro", "max"):
        # 등급 행은 숨겨진 DOM 상태만 확인한다(화면 글자가 아님).
        state_text = (await panel.evaluate(
            f"() => document.querySelector('[data-mode-value=\"{locked}\"] .mode-option-state')?.textContent?.trim() || ''"
        )).strip()
        if "업그레이드" not in state_text:
            raise AssertionError(f"{locked} must keep its upgrade state at {name}: {state_text!r}")

    truth = (await panel.locator("[data-mode-truth]").inner_text()).strip()
    if "더 높은 등급의 모델을 사용하려면 업그레이드가 필요합니다." not in truth:
        raise AssertionError(f"server-authority truth copy missing at {name}: {truth!r}")

    byok_link = panel.locator("#modeByokSettingsLink")
    if await byok_link.count() != 1 or not await byok_link.is_visible():
        raise AssertionError(f"BYOK settings link missing at {name}")
    await byok_link.click()
    await page.locator("#byokSettingsSection").wait_for(state="visible")
    if not await page.locator("#settingsDialog").is_visible():
        raise AssertionError(f"BYOK settings link must open settings at {name}")

    await _wait_custom_state(page, name=name, expected="키 필요")
    custom_title = (await custom_option.locator("strong").inner_text()).strip()
    if "Padiem Custom" not in custom_title:
        raise AssertionError(f"PADIEM Custom label missing at {name}: {custom_title!r}")
    custom_state = (await custom_option.locator(".mode-option-state").inner_text()).strip()
    if custom_state != "키 필요":
        raise AssertionError(f"PADIEM Custom key-required state missing at {name}: {custom_state!r}")
    if await custom_option.is_disabled():
        raise AssertionError(f"PADIEM Custom must be selectable for a signed-in member at {name}")
    custom_form = custom_section.locator(".mode-custom-credential")
    if not await custom_form.is_visible():
        raise AssertionError(f"PADIEM Custom key form hidden at {name}")
    # #5824: key-only registration is primary; manual provider/model inputs
    # remain fully functional inside the initially closed advanced section,
    # and the first open shows exactly one key input and one 등록 action with
    # no status or error line before any user action.
    advanced = custom_form.locator("#modeCustomAdvanced")
    if await advanced.evaluate("el => el.open"):
        raise AssertionError(f"BYOK advanced entry must start collapsed at {name}")
    key_input = custom_form.locator("#modeAutoByokKey")
    if not await key_input.is_visible():
        raise AssertionError(f"BYOK paste-key input hidden at {name}")
    visible_inputs = custom_form.locator("input:visible")
    if await visible_inputs.count() != 1:
        raise AssertionError(f"BYOK form must show exactly one key input at {name}")
    if await key_input.get_attribute("type") != "password":
        raise AssertionError(f"BYOK key input must be masked at {name}")
    if await key_input.input_value() != "":
        raise AssertionError(f"BYOK key input must stay empty at {name}")
    visible_buttons = custom_form.locator("button:visible")
    if await visible_buttons.count() != 1:
        raise AssertionError(f"BYOK form must show exactly one action at {name}")
    if (await visible_buttons.first.inner_text()).strip() != "등록":
        raise AssertionError(f"BYOK register button missing at {name}")
    if not await custom_form.locator(".mode-custom-status").is_hidden():
        raise AssertionError(f"BYOK status line must stay hidden before any action at {name}")
    if not await custom_form.locator(".mode-custom-message").is_hidden():
        raise AssertionError(f"BYOK message line must stay hidden before any action at {name}")
    await advanced.locator("summary").click()
    if not await advanced.evaluate("el => el.open"):
        raise AssertionError(f"BYOK advanced entry did not open at {name}")
    provider_select = custom_form.locator("#modeCustomProvider")
    if await provider_select.count() != 1 or await provider_select.locator("option").count() != 2:
        raise AssertionError(f"PADIEM Custom provider select mismatch at {name}")
    first_option_value = await provider_select.locator("option").first.get_attribute("value")
    if first_option_value != "":
        raise AssertionError(f"PADIEM Custom provider default must be the empty placeholder at {name}")
    if (await provider_select.input_value()) != "":
        raise AssertionError(f"PADIEM Custom provider must not be pre-selected at {name}")
    # #5824: the model select follows an explicit provider choice; with the
    # placeholder showing, it stays hidden.
    model_select = custom_form.locator("#modeCustomModelSelect")
    if await model_select.is_visible():
        raise AssertionError(f"PADIEM Custom model select must stay hidden without a provider at {name}")
    await provider_select.select_option("qa-custom-provider")
    if not await model_select.is_visible():
        raise AssertionError(f"PADIEM Custom registry model select hidden at {name}")
    if (await model_select.input_value()) != "":
        raise AssertionError(f"PADIEM Custom model must not be pre-picked at {name}")
    if await custom_form.locator(".mode-custom-test").is_visible():
        raise AssertionError(f"PADIEM Custom connection test must stay hidden at {name}")
    endpoint = custom_form.locator("#modeCustomEndpoint")
    if not await endpoint.is_visible():
        raise AssertionError(f"PADIEM Custom endpoint input hidden at {name}")
    if await endpoint.get_attribute("placeholder") != "https://<your-endpoint>/v1":
        raise AssertionError(f"PADIEM Custom endpoint placeholder must stay generic at {name}")
    if (await endpoint.input_value()) != "":
        raise AssertionError(f"PADIEM Custom endpoint must start empty at {name}")
    if await custom_form.locator(".mode-custom-delete").is_visible():
        raise AssertionError(f"PADIEM Custom delete must stay hidden without a key at {name}")

    selected = panel.locator(f'[data-mode-value="{MEMBER_GRADE}"]')
    if await selected.get_attribute("aria-pressed") != "true":
        raise AssertionError(f"{MEMBER_GRADE} must be the default selected tier at {name}")
    pill_box = await pill.bounding_box()
    if not pill_box or pill_box["height"] < 40:
        raise AssertionError(f"tier pill target too small at {name}: {pill_box}")

    await custom_option.click()
    if not await page.locator("#settingsDialog").is_visible():
        raise AssertionError(f"key-required PADIEM Custom must keep settings open at {name}")
    # #5824: without a registered key the lane is not taken yet — the simple
    # key form takes over and the pill keeps the previous lane.
    await page.wait_for_function("() => document.activeElement?.id === 'modeAutoByokKey'")
    pill_text = (await page.locator(".model-pill span:first-child").inner_text()).strip()
    if pill_text == "Padiem Custom":
        raise AssertionError(f"unregistered PADIEM Custom must not take the lane at {name}")

    await page.keyboard.press("Escape")
    if not await panel.is_hidden():
        raise AssertionError(f"Escape must close panel at {name}")

    await pill.focus()
    await page.keyboard.press("Enter")
    await panel.wait_for(state="visible")
    selected = panel.locator(f'[data-mode-value="{MEMBER_GRADE}"]')
    if await selected.get_attribute("aria-pressed") != "true":
        raise AssertionError(f"{MEMBER_GRADE} selection must remain active at {name}")

    await page.keyboard.press("Escape")
    if not await panel.is_hidden():
        raise AssertionError(f"Escape did not close tier panel at {name}")
    focused = await page.evaluate("document.activeElement === document.querySelector('.model-pill')")
    if not focused:
        raise AssertionError(f"focus did not return to tier control at {name}")

    await _no_horizontal_overflow(page, name)
    if not custom_methods or any(method != "GET" for method in custom_methods):
        raise AssertionError(f"PADIEM Custom QA saw non-read credential traffic at {name}: {custom_methods!r}")
    return {
        "default_tier": MEMBER_GRADE,
        "selected_tier": MEMBER_GRADE,
        "tier_rows": list(TIER_VALUES),
        "tier_rows_visible": False,
        "custom_section": "separate",
        "custom_state": "key_required",
        "custom_credential_methods": sorted(set(custom_methods)),
        "server_authority_copy": True,
        "escape_focus_return": True,
        "horizontal_overflow": False,
        "status": "PASS",
    }

async def main() -> None:
    report: dict[str, Any] = {"base_url": BASE_URL, "views": {}}
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            for theme, query in THEMES:
                for viewport_name, viewport in (
                    ("desktop", {"width": 1440, "height": 1000}),
                    ("mobile", {"width": 390, "height": 844}),
                ):
                    page = await browser.new_page(viewport=viewport)
                    try:
                        name = f"{theme}-{viewport_name}"
                        custom_methods = await _stub_member_session(page)
                        await page.goto(f"{BASE_URL}/{query}", wait_until="domcontentloaded", timeout=30_000)
                        await page.locator("#messageInput").wait_for(state="visible")
                        report["views"][name] = await _exercise(
                            page, name=name, custom_methods=custom_methods
                        )
                        if name in {"light-desktop", "padiem-glass-mobile"}:
                            await page.locator(".model-pill").click()
                            await page.locator("#modePresentationPanel").wait_for(state="visible")
                            await page.screenshot(path=str(OUT_DIR / f"mode-{name}.png"), full_page=True)
                    finally:
                        await page.close()
        finally:
            await browser.close()

    english = await _english_probe()
    report["english"] = english
    report["status"] = "PASS"
    (OUT_DIR / "mode-presentation-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))


async def _english_probe() -> dict[str, Any]:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            page = await browser.new_page(viewport={"width": 900, "height": 720})
            await _stub_member_session(page)
            await page.goto(f"{BASE_URL}/?theme=light&lang=en", wait_until="domcontentloaded", timeout=30_000)
            await page.locator("#messageInput").wait_for(state="visible")
            expected_grade_label = "Padiem Plus" if MEMBER_GRADE == "plus" else "Padiem Free"
            await page.wait_for_function(
                "expected => document.querySelector('.model-pill span:first-child')?.textContent === expected",
                arg=expected_grade_label,
            )
            await page.locator(".model-pill").click()
            panel = page.locator("#modePresentationPanel")
            await panel.wait_for(state="visible")
            tiers = panel.locator(".mode-option-list [data-mode-value]")
            if await tiers.count() != 4:
                raise AssertionError("English tier rows must stay in the DOM")
            if await panel.locator('[data-mode-value="pro"]:visible').count() != 0:
                raise AssertionError("English tier rows must not be visible controls")
            if expected_grade_label not in (await panel.locator("[data-my-grade]").inner_text()):
                raise AssertionError("English my-grade banner missing")
            pro_state = (await panel.evaluate(
                "() => document.querySelector('[data-mode-value=\"pro\"] .mode-option-state')?.textContent?.trim() || ''"
            )).strip()
            if "Upgrade" not in pro_state:
                raise AssertionError(f"English tier panel must show Upgrade for Pro: {pro_state!r}")
            truth = (await panel.locator("[data-mode-truth]").inner_text()).strip()
            if "Upgrade is required to use higher-tier models." not in truth:
                raise AssertionError(f"English tier truth copy missing: {truth!r}")
            custom_section = page.locator("#byokSettingsSection section.mode-custom-section")
            custom_option = custom_section.locator('[data-mode-value="custom"]')
            if await custom_section.count() != 1 or await custom_option.count() != 1:
                raise AssertionError("English settings must keep PADIEM Custom in one separate section")
            byok_link = panel.locator("#modeByokSettingsLink")
            if await byok_link.count() != 1:
                raise AssertionError("English BYOK settings link missing")
            await byok_link.click()
            await page.locator("#byokSettingsSection").wait_for(state="visible")
            await _wait_custom_state(page, name="english", expected="Key required")
            custom_state = (await custom_option.locator(".mode-option-state").inner_text()).strip()
            if custom_state != "Key required":
                raise AssertionError(f"English PADIEM Custom state missing: {custom_state!r}")
            custom_heading = (await page.locator("#modeCustomTitle").inner_text()).strip()
            if custom_heading != "My API key":
                raise AssertionError(f"English PADIEM Custom heading missing: {custom_heading!r}")
            return {"locale": "en", "default_tier": "free", "status": "PASS"}
        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(main())

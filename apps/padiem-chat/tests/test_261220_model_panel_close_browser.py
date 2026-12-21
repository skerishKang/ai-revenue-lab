"""Design round (2026-12-20): the grade/model chip panel closes by Esc and outside click."""
from __future__ import annotations

import pytest

pytest.importorskip("playwright.sync_api")

from _support.design_round_harness import (
    THEMES, close_page, open_browser, open_page,
)


@pytest.fixture(scope="module")
def browser():
    pw = open_browser()
    browser = pw.chromium.launch(headless=True)
    try:
        yield browser
    finally:
        browser.close()
        pw.stop()


@pytest.mark.parametrize("theme", THEMES)
def test_chip_panel_closes_with_escape_and_outside_click(browser, theme):
    page = open_page(browser, theme)
    try:
        page.wait_for_function(
            "() => window.PadiemAuthSession?.get?.().authenticated === true", timeout=5000)
        pill = page.locator(".model-pill")
        panel = page.locator("#modePresentationPanel")
        pill.wait_for(state="visible", timeout=5000)
        assert panel.is_hidden(), theme

        pill.click()
        panel.wait_for(state="visible", timeout=5000)
        assert panel.is_hidden() is False, theme
        assert pill.get_attribute("aria-expanded") == "true", theme
        page.keyboard.press("Escape")
        panel.wait_for(state="hidden", timeout=5000)
        assert pill.get_attribute("aria-expanded") == "false", theme

        pill.click()
        panel.wait_for(state="visible", timeout=5000)
        panel.locator(".mode-presentation-header").click()
        assert panel.is_visible(), (theme, "inside click must keep the panel open")
        page.mouse.click(500, 100)
        panel.wait_for(state="hidden", timeout=5000)
        assert pill.get_attribute("aria-expanded") == "false", theme

        pill.click()
        panel.wait_for(state="visible", timeout=5000)
        pill.click()
        panel.wait_for(state="hidden", timeout=5000)
    finally:
        close_page(page)

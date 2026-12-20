"""Design round (2026-12-20): at 390px the mobile ☰ button must not cover a visible notice."""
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
def test_visible_notice_keeps_the_phone_header_from_covering_it(browser, theme):
    page = open_page(browser, theme, width=390, height=844,
                     feedback={"unread_fixed_count": 1})
    try:
        notice = page.locator("#feedbackNotice")
        notice.wait_for(state="visible", timeout=8000)
        page.evaluate("document.fonts.ready")
        page.wait_for_timeout(150)

        def boxes():
            return page.evaluate(
                """() => {
                  const q = sel => { const r = document.querySelector(sel).getBoundingClientRect();
                    return {left: r.left, top: r.top, right: r.right, bottom: r.bottom}; };
                  return {notice: q("#feedbackNotice"), menu: q("#mobileMenu"),
                          topbar: q(".topbar"), scroller: document.querySelector(".conversation").scrollTop,
                          collapsed: document.querySelector(".app-shell").hasAttribute("data-header-collapsed")};
                }"""
            )

        initial = boxes()
        assert initial["notice"]["top"] >= initial["menu"]["bottom"], (theme, initial)
        assert not initial["collapsed"], (theme, initial)

        page.evaluate(
            "() => { const s = document.querySelector('.conversation'); "
            "s.scrollTop = 50; s.dispatchEvent(new Event('scroll', {bubbles: false})); }"
        )
        page.wait_for_timeout(180)
        scrolled = boxes()
        assert not scrolled["collapsed"], (theme, scrolled)
        assert scrolled["notice"]["top"] >= scrolled["menu"]["bottom"], (theme, scrolled)
        assert scrolled["scroller"] > 24, (theme, scrolled)

    finally:
        close_page(page)


def test_phone_header_still_collapses_without_a_visible_notice(browser):
    page = open_page(browser, "light", width=390, height=600)
    try:
        page.wait_for_function(
            "() => window.PadiemAuthSession?.get?.().authenticated === true", timeout=5000)
        page.wait_for_timeout(150)
        page.evaluate(
            "() => { const s = document.querySelector('.conversation'); "
            "s.scrollTop = 50; s.dispatchEvent(new Event('scroll', {bubbles: false})); }"
        )
        page.wait_for_timeout(180)
        state = page.evaluate(
            """() => ({scroller: document.querySelector('.conversation').scrollTop,
                       noticeHidden: document.getElementById('feedbackNotice').hidden,
                       collapsed: document.querySelector('.app-shell').hasAttribute('data-header-collapsed')})"""
        )
        assert state["noticeHidden"] is True, state
        assert state["scroller"] > 24, state
        assert state["collapsed"] is True, state
    finally:
        close_page(page)

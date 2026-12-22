"""Design round (2026-12-20): measured contrast and non-overlap across five themes."""
from __future__ import annotations

import io
import math
import re

import pytest

pytest.importorskip("playwright.sync_api")
from PIL import Image

from _support.design_round_harness import (
    THEMES, close_page, open_browser, open_page,
)

TEXT_AA = 4.5
EDGE_AA = 3.0
HIDE_TEXT = (
    "*,*::before,*::after{color:transparent!important;-webkit-text-fill-color:transparent!important;"
    "text-shadow:none!important;caret-color:transparent!important;transition:none!important}"
    "input::placeholder,textarea::placeholder{color:transparent!important;opacity:0!important}"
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


def _lum(rgb):
    def channel(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * channel(rgb[0]) + 0.7152 * channel(rgb[1]) + 0.0722 * channel(rgb[2])


def _rgba(value):
    if value.startswith("color(srgb"):
        nums = [float(x) for x in re.findall(r"[\d.]+", value)]
        return (nums[0] * 255, nums[1] * 255, nums[2] * 255, nums[3] if len(nums) > 3 else 1.0)
    nums = [float(x) for x in re.findall(r"[\d.]+", value)]
    return (nums[0], nums[1], nums[2], nums[3] if len(nums) > 3 else 1.0)


def _contrast(ink, bg):
    alpha = ink[3]
    effective = tuple(ink[i] * alpha + bg[i] * (1 - alpha) for i in range(3))
    hi, lo = sorted((_lum(effective), _lum(bg)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _screenshot_without_text(page):
    style = page.add_style_tag(content=HIDE_TEXT)
    page.wait_for_timeout(120)
    image = Image.open(io.BytesIO(page.screenshot(animations="disabled"))).convert("RGB")
    style.evaluate("el => el.remove()")
    return image


def _text_contrast(page, selector):
    # Query the live DOM inside one evaluation. The saved-answers list repaints
    # when its tab opens, so a locator handle resolved just before that repaint
    # can be detached and report no text box even though the row is on screen.
    info = page.evaluate(
        """selector => {
          const el = document.querySelector(selector);
          if (!el) return null;
          const cs = getComputedStyle(el);
          const range = document.createRange();
          range.selectNodeContents(el);
          const rects = Array.from(range.getClientRects()).filter(r => r.width > 0 && r.height > 0);
          if (!rects.length) return null;
          const box = [
            Math.min(...rects.map(r => r.left)), Math.min(...rects.map(r => r.top)),
            Math.max(...rects.map(r => r.right)), Math.max(...rects.map(r => r.bottom)),
          ];
          return {color: cs.color, opacity: parseFloat(cs.opacity || "1"), box};
        }""",
        selector,
    )
    assert info, "no rendered text box"
    image = _screenshot_without_text(page)
    left, top, right, bottom = info["box"]
    crop = image.crop((max(0, int(left)), max(0, int(top)),
                       min(image.width, math.ceil(right)), min(image.height, math.ceil(bottom))))
    pixels = set(crop.getdata())
    assert pixels
    ink = _rgba(info["color"])
    ink = ink[:3] + (ink[3] * max(0.0, min(1.0, info["opacity"])),)
    return min(_contrast(ink, px + (1.0,)) for px in pixels)


def _placeholder_contrast(page):
    info = page.locator("#conversationSearchInput").evaluate(
        """el => {
          const ph = getComputedStyle(el, "::placeholder");
          const r = el.getBoundingClientRect();
          return {color: ph.color, opacity: parseFloat(ph.opacity || "1"),
                  box: [r.left + 14, r.top + 4, r.right - 4, r.bottom - 4]};
        }"""
    )
    image = _screenshot_without_text(page)
    left, top, right, bottom = info["box"]
    crop = image.crop((int(left), int(top), int(right), int(bottom)))
    pixels = set(crop.getdata())
    assert pixels
    ink = _rgba(info["color"])
    ink = ink[:3] + (ink[3] * max(0.0, min(1.0, info["opacity"])),)
    return min(_contrast(ink, px + (1.0,)) for px in pixels)


def _edge_contrast(page, locator, *, offset=10):
    page.evaluate("() => { const a = document.activeElement; if (a && a.blur) a.blur(); }")
    page.wait_for_timeout(120)
    info = locator.evaluate(
        """el => {
          const cs = getComputedStyle(el);
          const r = el.getBoundingClientRect();
          return {border: cs.borderTopColor, rect: [r.left, r.top, r.width, r.height]};
        }"""
    )
    image = _screenshot_without_text(page)
    left, top, width, height = info["rect"]
    x = max(0, int(left) - offset)
    y = int(top + height / 2)
    outside = image.getpixel((x, y))
    border = _rgba(info["border"])
    return _contrast(border, outside + (1.0,))


def _open_member(browser, theme):
    page = open_page(browser, theme)
    page.wait_for_function(
        "() => window.PadiemAuthSession?.get?.().authenticated === true", timeout=5000)
    page.wait_for_selector("#historyList .history-row", timeout=5000)
    return page


def _measure_search_and_library(page):
    normal = page.locator(".history-row").first.evaluate(
        """el => {
          const q = e => { const r = e.getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; };
          return {row: q(el), title: q(el.querySelector(".history-item")),
                  actions: q(el.querySelector(".history-actions"))};
        }"""
    )
    assert normal["row"][3] <= 60, normal
    assert normal["title"][2] + normal["actions"][2] <= normal["row"][2] + 2, normal

    page.locator("#historyTrashToggleButton").click()
    trash = page.locator(".history-trash-row").first
    trash.wait_for(state="visible", timeout=5000)
    row = trash.evaluate(
        """el => {
          const q = e => { const r = e.getBoundingClientRect();
            return {left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width}; };
          const buttons = [...el.querySelectorAll("button")];
          return {row: q(el), title: q(el.querySelector(".history-item")),
                  restore: q(buttons[0]), permanent: q(buttons[1])};
        }"""
    )
    assert row["title"]["width"] >= row["row"]["width"] - 8, row
    assert row["restore"]["top"] >= row["title"]["bottom"] - 1, row
    assert row["permanent"]["top"] >= row["title"]["bottom"] - 1, row
    assert row["restore"]["right"] <= row["row"]["right"] + 1, row
    assert row["permanent"]["right"] <= row["row"]["right"] + 1, row
    page.locator("#historyTrashToggleButton").click()
    page.wait_for_timeout(150)

    page.locator("#sidebarSearchButton").click()
    page.locator("#conversationSearchInput").wait_for(state="visible", timeout=5000)
    placeholder = _placeholder_contrast(page)

    page.locator("#filesNavButton").click()
    page.wait_for_timeout(350)
    page.locator("#libraryOutputsTab").click()
    # Opening the tab starts its own /api/outputs reload while the boot-time
    # read may also be settling. Wait for that network work and its painted
    # text box before measuring, rather than reading a row mid-repaint.
    page.wait_for_load_state("networkidle")
    saved = page.locator("#librarySavedList .library-item").first
    saved.wait_for(state="visible", timeout=5000)
    page.wait_for_function(
        """() => {
          const row = document.querySelector('#librarySavedList .library-item');
          if (!row) return false;
          const range = document.createRange();
          range.selectNodeContents(row);
          return Array.from(range.getClientRects())
            .some(rect => rect.width > 0 && rect.height > 0);
        }""",
        timeout=5000,
    )
    library = _text_contrast(page, "#librarySavedList .library-item")
    return placeholder, library


def _measure_danger(page):
    page.locator("#accountProfileButton").click()
    page.locator("#settingsButton").click()
    page.wait_for_selector("#settingsDialog[open]", timeout=5000)
    page.locator("#settingsAdvancedOpen").click()
    page.locator('.advanced-menu-link[data-advanced-menu="account"]').click(timeout=5000)
    danger = page.locator("#accountDeleteOpen")
    danger.wait_for(state="visible", timeout=5000)
    results = []
    for disabled in (False, True):
        page.evaluate(
            "(d) => { for (const id of ['accountDeleteOpen', 'accountSharedDeleteOpen']) "
            "document.getElementById(id).disabled = d; }",
            disabled,
        )
        page.wait_for_timeout(120)
        text = _text_contrast(page, "#accountDeleteOpen")
        edge = _edge_contrast(page, danger, offset=8)
        opacity = float(danger.evaluate("el => getComputedStyle(el).opacity"))
        results.append((text, edge, opacity))
    return results


def _measure_email_border(browser, theme):
    page = open_page(browser, theme, guest=True)
    try:
        page.evaluate("() => document.getElementById('guestLoginEntryButton')?.click()")
        page.locator("#passwordResetOpen").click(timeout=5000)
        email = page.locator("#passwordResetEmail")
        email.wait_for(state="visible", timeout=5000)
        return _edge_contrast(page, email, offset=12)
    finally:
        close_page(page)


@pytest.mark.parametrize("theme", THEMES)
def test_contrast_and_trash_layout_per_theme(browser, theme):
    page = _open_member(browser, theme)
    try:
        placeholder, library = _measure_search_and_library(page)
        danger_on, danger_off = _measure_danger(page)
    finally:
        close_page(page)

    email_edge = _measure_email_border(browser, theme)
    values = (
        ("search placeholder", placeholder),
        ("library saved row", library),
        ("account delete text", danger_on[0]),
        ("account delete edge", danger_on[1]),
        ("account delete disabled text", danger_off[0]),
        ("account delete disabled edge", danger_off[1]),
        ("password reset email edge", email_edge),
    )
    assert placeholder >= TEXT_AA, (theme, "search placeholder", placeholder)
    assert library >= TEXT_AA, (theme, "library saved row", library)
    assert danger_on[0] >= TEXT_AA, (theme, "danger text", danger_on[0])
    assert danger_on[1] >= EDGE_AA, (theme, "danger edge", danger_on[1])
    assert danger_off[0] >= TEXT_AA, (theme, "danger disabled text", danger_off[0])
    assert danger_off[1] >= EDGE_AA, (theme, "danger disabled edge", danger_off[1])
    assert danger_on[2] == 1.0 and danger_off[2] == 1.0, (theme, danger_on[2], danger_off[2])
    assert email_edge >= EDGE_AA, (theme, "email edge", email_edge)
    print(theme, [(name, round(val, 2)) for name, val in values])

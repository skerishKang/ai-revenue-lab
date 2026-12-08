"""#9407-3: the Glass work card keeps its action buttons readable and the portrait stays painted.

Action-row contract (#9407 last): every result button keeps its label on one
line at every width, in Korean and English, across all five themes. Buttons
size to their labels and wrap whole to the next row when the row fills; the
page never scrolls sideways and no button drops below the 44px touch height.
"""
from __future__ import annotations

import json

import pytest

from _support.glass_browser_9407 import AUTH, calendar_browser, calendar_site


@pytest.mark.parametrize("width", (1100, 1190, 1440, 1920))
def test_glass_quote_work_card_fits_actions_beside_visible_portrait(
        calendar_browser, calendar_site, width):
    """Glass quote card width equals the shared tool-frame width (2026-12-07 17:41 decision)."""
    page = calendar_browser.new_page(viewport={"width": width, "height": 900})
    page.route("**/api/auth/status", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(AUTH)))
    try:
        page.goto(calendar_site + "?theme=padiem-glass", wait_until="domcontentloaded")
        page.evaluate("document.getElementById('utilNavButton').click()")
        page.locator("#utilView").wait_for(state="visible")
        # 2026-12-07 17:41 representative decision (#9407 last): the quote
        # screen keeps the shared tool-frame width; it does not widen to
        # 580px at 1100px. Measure the frame on the first screen first.
        frame_width = page.evaluate(
            "() => document.getElementById('utilView').getBoundingClientRect().width")
        page.locator("#utilAppRoot .util-card").filter(has_text="견적서").click()
        page.locator("#utilView .util-result-actions button").first.wait_for(timeout=15000)
        measurements = page.evaluate("""() => {
          const card = document.querySelector('#utilView').getBoundingClientRect();
          const art = getComputedStyle(document.querySelector('.main-panel'), '::before');
          const shell = document.querySelector('.glass-shell-portrait');
          const s = getComputedStyle(shell);
          const shellBox = shell.getBoundingClientRect();
          const actions = [...document.querySelectorAll('.util-result-actions button')];
          const lines = label => {
            const button = actions.find(e=>e.textContent.includes(label));
            if(!button) return null;
            const range=document.createRange();
            range.selectNodeContents(button);
            return range.getClientRects().length;
          };
          return {cardLeft:card.left,cardRight:card.right,cardWidth:card.width,
                  pageScroll:document.documentElement.scrollWidth-document.documentElement.clientWidth,
                  artOpacity:parseFloat(art.opacity),artWidth:parseFloat(art.width),
                  artLeft:innerWidth-parseFloat(art.right)-parseFloat(art.width),
                  shellOpacity:parseFloat(s.opacity),shellWidth:shellBox.width,
                  actionCount:actions.length,refineLines:lines('대화로 다듬기'),clawLines:lines('클로에서 이어서 작업하기')};
        }""")
        # The quote card takes the shared frame width at this viewport —
        # the same width the first screen measured moments ago.
        assert abs(measurements["cardWidth"] - frame_width) <= 1, (measurements, frame_width)
        assert measurements["cardRight"] <= width - 12, measurements
        assert measurements["pageScroll"] <= 1, measurements
        # The portrait stays painted: it is neither hidden nor shrunk away, and
        # the card covers at most a small edge of its box.
        assert measurements["artOpacity"] >= 0.15, measurements
        assert measurements["artWidth"] >= 250, measurements
        assert measurements["shellOpacity"] > 0 and measurements["shellWidth"] > 0, measurements
        covered = measurements["cardRight"] - measurements["artLeft"]
        # #9407 follow-up: at 1100px the shared-frame card covers up to 40%
        # of the painted portrait. All earlier widths retain the 30% ceiling.
        maximum_portrait_cover = 0.4 if width == 1100 else 0.3
        assert covered <= maximum_portrait_cover * measurements["artWidth"], measurements
        assert measurements["refineLines"] is not None, measurements
        # #9407 last: labels never wrap inside a button. Buttons size to
        # their label and move whole to the next row when the row fills.
        assert measurements["refineLines"] == 1, measurements
        assert measurements["clawLines"] is not None, measurements
        assert measurements["clawLines"] == 1, measurements
    finally:
        page.close()


ACTION_MEASURE_JS = """() => {
  const btns = [...document.querySelectorAll('.util-result-actions button')];
  return btns.map(b => {
    const r = b.getBoundingClientRect();
    const range = document.createRange();
    range.selectNodeContents(b);
    const rects = [...range.getClientRects()];
    return {label: b.textContent.trim(), height: r.height,
            labelLines: rects.length, y: r.y};
  });
}"""


@pytest.mark.parametrize("theme", ("padiem-glass", "light", "dark", "padiem-home", "cinematic"))
@pytest.mark.parametrize("width", (1100, 1190, 1440, 390))
@pytest.mark.parametrize("lang", ("ko", "en"))
def test_quote_action_labels_stay_on_one_line(
        calendar_browser, calendar_site, theme, width, lang):
    """Every result button: label on one line, height >= 44px, no sideways scroll."""
    page = calendar_browser.new_page(viewport={"width": width, "height": 900})
    page.route("**/api/auth/status", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(AUTH)))
    try:
        page.goto(calendar_site + f"?theme={theme}", wait_until="domcontentloaded")
        if lang == "en":
            page.evaluate("""() => {
              const el = [...document.querySelectorAll('[data-locale-value]')]
                .find(e => e.getAttribute('data-locale-value') === 'en');
              if (el) el.click();
            }""")
            page.wait_for_function("document.documentElement.lang === 'en'")
        page.evaluate("document.getElementById('utilNavButton').click()")
        page.locator("#utilView").wait_for(state="visible")
        card_label = "견적서" if lang == "ko" else "Quote draft"
        page.locator("#utilAppRoot .util-card").filter(has_text=card_label).click()
        page.locator("#utilView .util-result-actions button").first.wait_for(timeout=15000)
        page.wait_for_timeout(400)
        result = page.evaluate(ACTION_MEASURE_JS)
        scroll = page.evaluate(
            "document.documentElement.scrollWidth-document.documentElement.clientWidth")
        labels = [b["label"] for b in result]
        if lang == "ko":
            assert "대화로 다듬기" in labels and "클로에서 이어서 작업하기" in labels, result
        else:
            assert "Refine in chat" in labels and "Run in Claw" in labels, result
        assert all(b["labelLines"] == 1 for b in result), result
        assert all(b["height"] >= 44 for b in result), result
        assert scroll <= 1, (scroll, result)
    finally:
        page.close()


@pytest.mark.parametrize("width", (1100, 1190, 1440, 1920))
def test_non_glass_quote_layout_keeps_its_own_card_geometry(
        calendar_browser, calendar_site, width):
    """The 1100px exception is Glass-only; the light theme stays functional."""
    page = calendar_browser.new_page(viewport={"width": width, "height": 900})
    page.route("**/api/auth/status", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(AUTH)))
    try:
        page.goto(calendar_site + "?theme=light", wait_until="domcontentloaded")
        page.evaluate("document.getElementById('utilNavButton').click()")
        page.locator("#utilView").wait_for(state="visible")
        page.locator("#utilAppRoot .util-card").filter(has_text="견적서").click()
        page.locator("#utilView .util-result-actions button").first.wait_for(timeout=15000)
        actual = page.evaluate("""() => {
          const card = document.getElementById('utilView').getBoundingClientRect();
          const actions = [...document.querySelectorAll('.util-result-actions button')];
          const lines = label => {
            const button = actions.find(e => e.textContent.includes(label));
            if (!button) return null;
            const range = document.createRange();
            range.selectNodeContents(button);
            return range.getClientRects().length;
          };
          return {
            theme: document.documentElement.getAttribute('data-theme'),
            width: card.width, right: card.right,
            refineLines: lines('대화로 다듬기'),
            clawLines: lines('클로에서 이어서 작업하기'),
            scroll: document.documentElement.scrollWidth -
              document.documentElement.clientWidth,
            minWidth: getComputedStyle(document.getElementById('utilView')).minWidth
          };
        }""")
        assert actual["theme"] == "light", actual
        assert actual["width"] > 0, actual
        assert actual["right"] <= width + 1, actual
        assert actual["minWidth"] == "auto", actual
        # #9407 last: labels never wrap inside a button.
        assert actual["refineLines"] == 1, actual
        assert actual["clawLines"] == 1, actual
        assert actual["scroll"] <= 1, actual
    finally:
        page.close()

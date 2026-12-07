"""#9407-3: the Glass work card keeps its action buttons readable and the portrait stays painted."""
from __future__ import annotations

import json

import pytest

from _support.glass_browser_9407 import AUTH, calendar_browser, calendar_site


@pytest.mark.parametrize("width,minimum", ((1100, 580), (1190, 570), (1440, 620), (1920, 900)))
def test_glass_quote_work_card_fits_actions_beside_visible_portrait(
        calendar_browser, calendar_site, width, minimum):
    page = calendar_browser.new_page(viewport={"width": width, "height": 900})
    page.route("**/api/auth/status", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(AUTH)))
    try:
        page.goto(calendar_site + "?theme=padiem-glass", wait_until="domcontentloaded")
        page.evaluate("document.getElementById('utilNavButton').click()")
        page.locator("#utilView").wait_for(state="visible")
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
        assert measurements["cardWidth"] >= minimum, measurements
        assert measurements["cardRight"] <= width - 12, measurements
        assert measurements["pageScroll"] <= 1, measurements
        # The portrait stays painted: it is neither hidden nor shrunk away, and
        # the card covers at most a small edge of its box.
        assert measurements["artOpacity"] >= 0.15, measurements
        assert measurements["artWidth"] >= 250, measurements
        assert measurements["shellOpacity"] > 0 and measurements["shellWidth"] > 0, measurements
        covered = measurements["cardRight"] - measurements["artLeft"]
        # #9407 follow-up: at 1100px the 580px action card intentionally
        # covers up to 40% of the painted portrait, rather than wrapping the
        # refine/continue buttons. All earlier widths retain the 30% ceiling.
        maximum_portrait_cover = 0.4 if width == 1100 else 0.3
        assert covered <= maximum_portrait_cover * measurements["artWidth"], measurements
        assert measurements["refineLines"] is not None, measurements
        # #9407 last: all four result actions share one row at desktop widths;
        # at 1100px the narrow card still wraps the long labels inside their
        # buttons rather than moving the buttons themselves to a second row.
        assert measurements["refineLines"] <= 2, measurements
        assert measurements["clawLines"] is not None, measurements
        assert measurements["clawLines"] <= 3, measurements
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
        # #9407 last: one shared row for the four actions; only the long
        # labels may wrap inside their own buttons at narrower widths.
        assert actual["refineLines"] <= 2, actual
        assert actual["clawLines"] <= 3, actual
        assert actual["scroll"] <= 1, actual
    finally:
        page.close()

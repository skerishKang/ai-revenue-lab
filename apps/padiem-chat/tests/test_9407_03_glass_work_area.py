"""#9407-3: Glass work card gets the remaining space before the portrait."""
from __future__ import annotations

import json
import pytest

from test_9026_calendar_visual_browser import AUTH, calendar_browser, calendar_site


@pytest.mark.parametrize("width,minimum", ((1190, 800), (1440, 900), (1920, 900)))
def test_glass_quote_work_card_precedes_portrait(calendar_browser, calendar_site, width, minimum):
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
                  artOpacity:parseFloat(art.opacity),artLeft:innerWidth-parseFloat(art.right)-parseFloat(art.width),
                  shellOpacity:parseFloat(s.opacity),shellLeft:shellBox.left,shellWidth:shellBox.width,
                  actionCount:actions.length,refineLines:lines('대화로 다듬기'),clawLines:lines('클로에서 이어서 작업하기')};
        }""")
        assert measurements["cardWidth"] >= minimum, measurements
        assert measurements["cardRight"] <= width - 12, measurements
        assert measurements["pageScroll"] <= 1, measurements
        if measurements["artOpacity"] > 0:
            assert measurements["artLeft"] >= measurements["cardRight"], measurements
        if measurements["shellOpacity"] > 0 and measurements["shellWidth"] > 0:
            assert measurements["shellLeft"] >= measurements["cardRight"], measurements
        assert measurements["refineLines"] is not None, measurements
        assert measurements["refineLines"] <= 1, measurements
        assert measurements["clawLines"] is not None, measurements
        assert measurements["clawLines"] <= 2, measurements
    finally:
        page.close()

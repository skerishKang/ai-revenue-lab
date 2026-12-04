"""#9407-8: readable connection-state headlines for the Claw cards."""
from __future__ import annotations

import json

import pytest

from _support.glass_browser_9407 import AUTH, calendar_browser, calendar_site

IDS = ("clawPcCardStatus", "clawDriveCardStatus", "clawGithubCardStatus")


@pytest.mark.parametrize("width", (1440, 1920))
def test_claw_connection_headline_is_readable_and_keeps_real_state_and_controls(
        calendar_browser, calendar_site, width):
    page = calendar_browser.new_page(viewport={"width": width, "height": 900})
    page.route("**/api/auth/status", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(AUTH)))
    try:
        page.goto(calendar_site + "?theme=padiem-glass", wait_until="domcontentloaded")
        page.wait_for_selector("#clawNavButton", state="attached", timeout=15000)
        page.evaluate("document.getElementById('clawNavButton').click()")
        for identifier in IDS:
            page.locator("#" + identifier).wait_for(state="visible", timeout=15000)
        facts = page.evaluate("""(ids) => ({
          counts: Object.fromEntries(ids.map(id => [id, document.querySelectorAll('#' + id).length])),
          toggles: document.querySelectorAll('.claw-connection-toggle').length,
          labels: document.querySelectorAll('.claw-connection-label').length,
          headlines: ids.map(id => {
            const node = document.getElementById(id);
            const style = getComputedStyle(node);
            const box = node.getBoundingClientRect();
            return {id, text: node.textContent.trim(), fontSize: parseFloat(style.fontSize),
                    lineHeight: parseFloat(style.lineHeight), maxWidth: parseFloat(style.maxWidth),
                    position: style.position, textAlign: style.textAlign,
                    width: box.width, height: box.height};
          }),
        })""", list(IDS))
        # The three headlines stay single, real-state elements next to their controls.
        assert facts["counts"] == {identifier: 1 for identifier in IDS}, facts
        assert facts["toggles"] >= 3 and facts["labels"] >= 3, facts
        for headline in facts["headlines"]:
            assert headline["text"], headline
            assert headline["fontSize"] >= 12, headline
            assert headline["lineHeight"] >= headline["fontSize"] * 1.3 - 0.01, headline
            assert headline["maxWidth"] >= 100, headline
            assert headline["position"] == "absolute", headline
            assert headline["textAlign"] == "right", headline
            assert headline["width"] > 0 and headline["height"] > 0, headline
    finally:
        page.close()

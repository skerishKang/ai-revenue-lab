"""#9407-4: portrait image and shell use one physical scale and origin."""
from __future__ import annotations
import json
import pytest
from test_9026_calendar_visual_browser import AUTH, calendar_browser, calendar_site

def _art_metrics(page):
    return page.evaluate("""() => {
      const panel=document.querySelector('.main-panel');
      const portrait=document.querySelector('.glass-shell-portrait');
      const a=getComputedStyle(panel,'::before');
      const b=getComputedStyle(portrait);
      return {state:document.querySelector('.app-shell').dataset.state,
              artSize:a.backgroundSize,shellSize:b.backgroundSize,
              artX:innerWidth-parseFloat(a.right)-parseFloat(a.width),
              shellX:portrait.getBoundingClientRect().x,
              artTop:parseFloat(a.top),shellTop:parseFloat(b.top),
              artWidth:parseFloat(a.width),shellWidth:parseFloat(b.width)};
    }""")

@pytest.mark.parametrize("width", (1190,1440,1920))
def test_portrait_painted_size_origin_stays_same_on_home_and_util(
        calendar_browser, calendar_site, width):
    page=calendar_browser.new_page(viewport={"width":width,"height":900})
    page.route("**/api/auth/status",lambda route:route.fulfill(
        status=200,content_type="application/json",body=json.dumps(AUTH)))
    try:
        page.goto(calendar_site+"?theme=padiem-glass",wait_until="domcontentloaded")
        home=_art_metrics(page)
        page.evaluate("document.getElementById('utilNavButton').click()")
        page.locator("#utilView").wait_for(state="visible",timeout=15000)
        util=_art_metrics(page)
        for label,geometry in (("home",home),("util",util)):
            assert geometry["artSize"] == geometry["shellSize"], (label,geometry)
            assert abs(geometry["artX"]-geometry["shellX"]) <= 1,(label,geometry)
            assert abs(geometry["artTop"]-geometry["shellTop"]) <= 1,(label,geometry)
            assert abs(geometry["artWidth"]-geometry["shellWidth"]) <= 1,(label,geometry)
        for key in ("artSize","shellSize","artX","shellX","artTop","shellTop"):
            assert home[key] == util[key],(key,home,util)
    finally:
        page.close()

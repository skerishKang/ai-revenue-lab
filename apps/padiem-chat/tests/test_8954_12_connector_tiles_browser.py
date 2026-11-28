"""#8954-12: connector tiles follow theme surfaces, align, and detail copy fits.

No destructive action is clicked. Only navigation is simulated with GET-only APIs.
"""
from __future__ import annotations
import json
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import pytest
from _support.claw_static import sheet
from css_rules import parse_rules, declaration

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

STATIC=Path(__file__).resolve().parents[1]/"static"
THEMES=("light","dark","cinematic","padiem-glass","padiem-home")
AUTH={"ready":True,"authenticated":True,"history_ready":True,
      "user":{"email":"member@example.invalid","name":"Member","picture":""}}


def test_only_preexisting_card_rules_change_and_display_copy_is_untouched():
    pages=parse_rules(sheet("connector-pages.css"))
    standalone=parse_rules(sheet("standalone-views.css"))
    tiles=[r for r in pages if r.selectors==["#connectorsGrid .capability-card.connector-tile"]]
    assert len(tiles)==1
    assert declaration(tiles[0],"display")=="grid"
    assert declaration(tiles[0],"grid-template-columns")=="auto minmax(0, 1fr)"
    assert declaration(tiles[0],"color")=="var(--text)"
    details=[r for r in pages if r.selectors==[".connector-detail-head"]]
    assert len(details)==1
    assert declaration(details[0],"display")=="grid"
    assert declaration(details[0],"grid-template-columns")=="36px minmax(0, 1fr)"
    main=[r for r in standalone if r.selectors==["#connectorsViewBody .capability-card"]]
    assert len(main)==1
    assert declaration(main[0],"background")=="var(--card-bg)"
    assert declaration(main[0],"border-color")=="var(--line)"
    # No new client-side copy/state authority.
    assert 'connectorDetailTitle' in sheet("connector-pages.js")


@pytest.fixture(scope="module")
def site():
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self,*args,**kw):super().__init__(*args,directory=str(STATIC),**kw)
        def log_message(self,*args):pass
    server=ThreadingHTTPServer(("127.0.0.1",9434),Handler)
    worker=threading.Thread(target=server.serve_forever,daemon=True)
    worker.start()
    try:yield f"http://127.0.0.1:{server.server_port}/index.html"
    finally:server.shutdown();worker.join(timeout=5);server.server_close()


@pytest.fixture(scope="module")
def browser():
    if sync_playwright is None:pytest.skip("Playwright unavailable")
    with sync_playwright() as pw:
        instance=pw.chromium.launch(headless=True)
        try:yield instance
        finally:instance.close()


@pytest.mark.parametrize("width",(390,1440))
@pytest.mark.parametrize("theme",THEMES)
def test_card_grid_theme_surface_neutral_edges_and_aligned_titles(browser,site,width,theme):
    page=browser.new_page(viewport={"width":width,"height":844},
                          reduced_motion="reduce")
    writes=[]
    def reply(route):
        from urllib.parse import urlsplit
        path=urlsplit(route.request.url).path
        if route.request.method!="GET":writes.append(path)
        ok=route.request.method=="GET" and path=="/api/auth/status"
        route.fulfill(status=200 if ok else 404,
                      content_type="application/json",
                      body=json.dumps(AUTH if ok else {"ok":False}))
    page.route("**/api/**",reply)
    try:
        page.goto(f"{site}?theme={theme}",wait_until="domcontentloaded",timeout=30000)
        page.locator(".sidebar-account[data-account-state='signed_in']").wait_for(timeout=12000)
        page.evaluate("document.getElementById('connectorsNavButton').click()")
        page.locator("#connectorsView").wait_for(state="visible",timeout=12000)
        page.wait_for_function("() => document.querySelectorAll('#connectorsGrid .connector-tile').length>=7")
        details=page.evaluate("""() => {
            const tiles=[...document.querySelectorAll('#connectorsGrid .connector-tile')];
            const probe=document.createElement('span');
            probe.style.cssText='background:var(--card-bg);border:1px solid var(--line);color:var(--text);';
            document.body.append(probe);
            const expected={bg:getComputedStyle(probe).backgroundColor,
                border:getComputedStyle(probe).borderTopColor,ink:getComputedStyle(probe).color};
            probe.remove();
            const arr=tiles.map(tile=>{
                const style=getComputedStyle(tile),title=tile.querySelector('strong'),
                    status=tile.querySelector('.connector-tile-status');
                const r=el=>{const x=el.getBoundingClientRect();
                    return {left:x.left,top:x.top,right:x.right,bottom:x.bottom,width:x.width,height:x.height};};
                return {display:style.display,bg:style.backgroundColor,border:style.borderTopColor,
                    ink:style.color,titleInk:getComputedStyle(title).color,
                    stateInk:getComputedStyle(status).color,
                    titleCol:getComputedStyle(title).gridColumnStart,
                    stateCol:getComputedStyle(status).gridColumnStart,
                    tile:r(tile),title:r(title),status:r(status),
                    name:title.textContent.trim()};
            });
            return {expected,tiles:arr};
        }""")
        assert len(details["tiles"])==7
        for tile in details["tiles"]:
            assert tile["display"]=="grid",(theme,width,tile)
            assert tile["bg"]==details["expected"]["bg"],(theme,width,tile,details["expected"])
            assert tile["border"]==details["expected"]["border"],(theme,width,tile,details["expected"])
            assert tile["ink"]==tile["titleInk"]==tile["stateInk"]==details["expected"]["ink"],(theme,width,tile)
            assert tile["titleCol"]=="2",(theme,width,tile)
            assert tile["status"]["top"]>=tile["title"]["top"]+tile["title"]["height"],(theme,width,tile)
            assert tile["title"]["left"]>tile["tile"]["left"]+20,(theme,width,tile)
        assert not writes,writes
        if width==1440 and theme=="padiem-glass":
            page.locator("#connectorsGrid .connector-tile").first.click(position={"x":36,"y":25})
            page.locator("#connectorDetail").wait_for(state="visible",timeout=6000)
            status=page.evaluate("""() => {
                const c=document.querySelector('.connector-detail-copy');
                const p=document.getElementById('connectorDetailStatus');
                return {copyWidth:c.getBoundingClientRect().width,
                    statusWidth:p.getBoundingClientRect().width,
                    statusHeight:p.getBoundingClientRect().height,
                    lineHeight:parseFloat(getComputedStyle(p).lineHeight)};
            }""")
            assert status["copyWidth"]>=400,status
            assert status["statusWidth"]>=400,status
            assert status["statusHeight"]<=status["lineHeight"]+1,status
            assert not writes,writes
    finally:page.close()

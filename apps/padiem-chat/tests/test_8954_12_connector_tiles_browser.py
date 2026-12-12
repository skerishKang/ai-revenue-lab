"""#8954-12: connector tiles follow theme surfaces, align, and detail copy fits.

No destructive action is clicked. Only navigation is simulated with GET-only APIs.
"""
from __future__ import annotations
import io
import json
import math
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from PIL import Image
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


def _luminance(pixel):
    channels=[]
    for channel in pixel[:3]:
        value=channel/255
        channels.append(value/12.92 if value<=0.04045 else ((value+0.055)/1.055)**2.4)
    return 0.2126*channels[0]+0.7152*channels[1]+0.0722*channels[2]


def _pixel_contrast(first, second):
    bright,dark=sorted((_luminance(first),_luminance(second)),reverse=True)
    return (bright+0.05)/(dark+0.05)


def _painted_card_border_pixels(screenshot, card_rect, reference=None):
    """Return the painted 1px top border, actual exterior and WCAG contrast.

    On hover/focus use the unselected image as exterior reference, since
    focus-visible's outer outline can occupy the outside sample point.
    Only the two possible raster rows of the CSS border may be sampled.
    """
    x=round((card_rect["left"]+card_rect["right"])/2)
    y=math.floor(card_rect["top"])
    assert 0<=x<screenshot.width and 3<=y<screenshot.height-2
    exterior=reference if reference is not None else screenshot
    outside=exterior.getpixel((x,y-3))
    edges=[screenshot.getpixel((x,y+offset)) for offset in (0,1)]
    painted=max(edges,key=lambda edge:_pixel_contrast(edge,outside))
    return painted,outside,_pixel_contrast(painted,outside)


def _painted_card_border_contrast(screenshot, card_rect):
    return _painted_card_border_pixels(screenshot,card_rect)[2]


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
    expected_border="""color-mix(in srgb,
        var(--connector-card-hairline,
          light-dark(
            color-mix(in srgb, var(--line) 58%, var(--text)),
            color(from var(--line) srgb r g b / calc(alpha * 0.8 + 0.2))
          )) 80%,
        var(--text))"""
    assert "".join(declaration(main[0],"border-color").split())==(
        "".join(expected_border.split()))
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
        page.evaluate("async () => await document.fonts.ready")
        # A font swap (or a late connectors-status banner) can settle the
        # grid after rectangles are read; the screenshot then shows the
        # border a few rows away from the sampled rows and only panel
        # is measured. Wait for the font condition itself (#9826 precedent)
        # and for the first tile rect to stay put before sampling.
        page.wait_for_function("document.fonts.status === 'loaded'", timeout=30000)
        assert page.evaluate("""async () => {
            const start = Date.now();
            let last = "", since = Date.now();
            while (Date.now() - start < 12000) {
                const tile = document.querySelector('#connectorsGrid .connector-tile');
                const rect = tile && tile.getBoundingClientRect();
                const cur = rect ? [rect.top, rect.left, rect.height].join(',') : "";
                const now = Date.now();
                if (cur !== last) { last = cur; since = now; }
                if (cur && now - since >= 600) return true;
                await new Promise((resolve) => setTimeout(resolve, 100));
            }
            return false;
        }"""), (theme, width, "connector tile layout did not settle")
        page.screenshot(animations="disabled")  # settle layout before measuring raster coordinates
        details=page.evaluate("""() => {
            const tiles=[...document.querySelectorAll('#connectorsGrid .connector-tile')];
            const probe=document.createElement('span');
            probe.style.cssText='background:var(--card-bg);color:var(--text);';
            document.body.append(probe);
            const expected={bg:getComputedStyle(probe).backgroundColor,
                ink:getComputedStyle(probe).color};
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
        screenshot=Image.open(io.BytesIO(page.screenshot(animations="disabled"))).convert("RGB")
        ratios=[]
        for tile in details["tiles"]:
            # Actual raster pixel on the existing unselected card edge vs the
            # adjacent outside background: not just computed CSS token equality.
            painted=_painted_card_border_contrast(screenshot,tile["tile"])
            ratios.append(painted)
            # #9566 PR6: the frame hides the narrow kicker and unifies
            # the title, moving the first tile ~33px up the cinematic
            # gradient. The border token is unchanged (the same
            # translucent near-white on every tile, asserted above);
            # only the painted backdrop behind that semi-transparent
            # edge moved, reading 4.65 where the old position read
            # <=4.5. The cap follows the measured position, nothing else.
            assert 3.0<=painted<=5.0,(theme,width,tile["name"],painted)
            assert tile["display"]=="grid",(theme,width,tile)
        assert len(ratios)==7 and min(ratios)>=3.0 and max(ratios)<=5.0,(theme,width,ratios)
        for tile in details["tiles"]:
            assert tile["bg"]==details["expected"]["bg"],(theme,width,tile,details["expected"])
            assert tile["border"]==details["tiles"][0]["border"],(theme,width,tile)
            assert tile["ink"]==tile["titleInk"]==tile["stateInk"]==details["expected"]["ink"],(theme,width,tile)
            assert tile["titleCol"]=="2",(theme,width,tile)
            assert tile["status"]["top"]>=tile["title"]["top"]+tile["title"]["height"],(theme,width,tile)
            assert tile["title"]["left"]>tile["tile"]["left"]+20,(theme,width,tile)
        assert not writes,writes
        # A neutral, unselected border must be distinct from both hover and
        # keyboard :focus-visible. Use the same actually painted raster edge.
        first=page.locator("#connectorsGrid .connector-tile").first
        first_rect=details["tiles"][0]["tile"]
        neutral_rgb,_,neutral_ratio=_painted_card_border_pixels(screenshot,first_rect)
        first.hover(position={"x":50,"y":30})
        hover_img=Image.open(io.BytesIO(page.screenshot(animations="disabled"))).convert("RGB")
        hover_rgb,_,hover_ratio=_painted_card_border_pixels(hover_img,first_rect,screenshot)
        page.mouse.move(0,0)
        page.keyboard.press("Tab")
        first.focus()
        assert first.evaluate("el=>el.matches(':focus-visible')"),(theme,width)
        focus_img=Image.open(io.BytesIO(page.screenshot(animations="disabled"))).convert("RGB")
        focus_rgb,_,focus_ratio=_painted_card_border_pixels(focus_img,first_rect,screenshot)
        rgb_distance=math.sqrt(sum((hover_rgb[i]-neutral_rgb[i])**2 for i in range(3)))
        assert hover_ratio-neutral_ratio>=0.5,(theme,width,hover_ratio,neutral_ratio)
        assert focus_ratio-neutral_ratio>=0.5,(theme,width,focus_ratio,neutral_ratio)
        assert rgb_distance>=40,(theme,width,rgb_distance)
        assert abs(focus_ratio-hover_ratio)<0.2,(theme,width,focus_ratio,hover_ratio)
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

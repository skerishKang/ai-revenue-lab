"""#8954-10: selected theme/language chips are unmistakable in five themes."""
from __future__ import annotations
import json
import os
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from _support.claw_static import sheet
from css_rules import parse_rules

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

STATIC=Path(__file__).resolve().parents[1]/"static"
THEMES=("light","dark","cinematic","padiem-glass","padiem-home")
AUTH={"ready":True,"authenticated":True,"history_ready":True,
      "user":{"email":"member@example.invalid","name":"Member","picture":""}}
SELECTOR='#settingsDialog .settings-choice[aria-pressed="true"]'


def test_existing_choice_rule_uses_accent_edge_without_new_rule():
    rules=parse_rules(sheet("padiem-settings.css"))
    selected=[r for r in rules if SELECTOR in r.selectors]
    assert len(selected)==1
    assert selected[0].declarations["background"]=="var(--accent-soft)"
    assert selected[0].declarations["border-color"]=="var(--accent-strong)"
    assert selected[0].declarations["box-shadow"]=="inset 0 0 0 1px var(--accent-strong)"
    assert selected[0].declarations["color"]=="var(--accent-strong)"
    assert selected[0].declarations["font-weight"]=="750"
    assert "!important" not in " ".join(selected[0].declarations.values())
    html=sheet("index.html")
    assert 'data-locale-value="ko" aria-pressed="true">KR</button>' in html
    assert 'data-locale-value="en" aria-pressed="false">EN</button>' in html


@pytest.fixture(scope="module")
def site():
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self,*a,**kw):super().__init__(*a,directory=str(STATIC),**kw)
        def log_message(self,*a):pass
    port=int(os.getenv("CGI_8954_PORT","0"))
    server=ThreadingHTTPServer(("127.0.0.1",port),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/index.html"
    finally:
        server.shutdown();thread.join(timeout=5);server.server_close()


@pytest.fixture(scope="module")
def browser():
    if sync_playwright is None:
        pytest.skip("Playwright not installed")
    with sync_playwright() as pw:
        instance=pw.chromium.launch(headless=True)
        try: yield instance
        finally: instance.close()


@pytest.mark.parametrize("width",(390,1440))
@pytest.mark.parametrize("theme",THEMES)
def test_selected_chips_have_strong_border_and_preserve_kr_en(browser,site,width,theme):
    page=browser.new_page(viewport={"width":width,"height":844},
                          reduced_motion="reduce")
    page.route("**/api/auth/status",lambda route:route.fulfill(
        status=200,content_type="application/json",body=json.dumps(AUTH)))
    try:
        page.goto(f"{site}?theme={theme}",wait_until="domcontentloaded")
        page.locator(".sidebar-account[data-account-state='signed_in']").wait_for(timeout=10000)
        if width==390:page.locator("#mobileMenu").click(timeout=6000)
        page.locator("#accountProfileButton").click(timeout=6000)
        page.locator("#settingsButton").click(timeout=6000)
        page.locator("#settingsDialog").wait_for(state="visible")
        result=page.evaluate("""() => {
          const root=document.getElementById('settingsDialog');
          const t=[...root.querySelectorAll('.theme-option')];
          const l=[...root.querySelectorAll('.language-option')];
          const chosen=list=>list.filter(e=>e.getAttribute('aria-pressed')==='true');
          const ts=chosen(t),ls=chosen(l);
          const probe=document.createElement('span');
          probe.style.borderColor='var(--accent-strong)';
          document.body.append(probe);
          const expected=getComputedStyle(probe).borderTopColor;probe.remove();
          const view=e=>{const s=getComputedStyle(e);
            return {edge:s.borderTopColor,width:s.borderTopWidth,bg:s.backgroundColor,shadow:s.boxShadow};};
          return {theme:ts[0]?.dataset.themeValue,lang:ls[0]?.dataset.localeValue,
            themeCount:ts.length,langCount:ls.length,
            copy:l.map(e=>e.textContent.trim()),
            t:ts[0]?view(ts[0]):null,l:ls[0]?view(ls[0]):null,
            tOther:view(t.find(e=>e!==ts[0])),
            lOther:view(l.find(e=>e!==ls[0])),expected};
        }""")
        assert result["theme"]==theme and result["lang"]=="ko",(theme,width,result)
        assert result["themeCount"]==result["langCount"]==1,(theme,width,result)
        assert result["copy"]==["KR","EN"],(theme,width,result)
        for key,other in (("t","tOther"),("l","lOther")):
            assert result[key]["edge"]==result["expected"],(theme,width,key,result)
            assert result[key]["width"]=="1px",(theme,width,key,result)
            assert "inset" in result[key]["shadow"],(theme,width,key,result)
            assert result[other]["width"]=="1px",(theme,width,other,result)
            assert result[other]["shadow"]=="none",(theme,width,other,result)
        if width==1440 and theme=="light":
            page.locator('#settingsDialog .language-option[data-locale-value="en"]').click()
            assert page.locator('#settingsDialog .language-option[aria-pressed="true"]').text_content().strip()=="EN"
            page.locator('#settingsDialog .language-option[data-locale-value="ko"]').click()
            assert page.locator('#settingsDialog .language-option[aria-pressed="true"]').text_content().strip()=="KR"
            page.locator('#settingsDialog .theme-option[data-theme-value="dark"]').click()
            assert page.locator('#settingsDialog .theme-option[aria-pressed="true"]').get_attribute("data-theme-value")=="dark"
    finally:page.close()

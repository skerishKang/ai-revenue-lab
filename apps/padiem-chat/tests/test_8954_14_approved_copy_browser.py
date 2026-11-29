"""#8954-14: approved copy only, 5-theme x mobile/desktop browser regression.

GET-only local auth fixture; never submit, connect, disconnect, send or delete.
"""
from __future__ import annotations
import json
import threading
from http.server import SimpleHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from _support.claw_static import sheet

STATIC=Path(__file__).resolve().parents[1]/"static"
THEMES=("light","dark","cinematic","padiem-glass","padiem-home")
APPROVED="로그인하면 쓸 수 있어요"
SIGNED={"ready":True,"authenticated":True,"history_ready":True,
        "user":{"email":"member@example.invalid","name":"Member"}}
GUEST={"ready":True,"authenticated":False,"history_ready":True}


def test_only_approved_presentation_copy_is_declared():
    assert 'data-project-instructions-optional data-locale-key="optional">(선택)</span>' in sheet("index.html")
    assert 'lang === "ko" ? "(" + text("optional", lang) + ")"' in sheet("locale.js")
    assert 'install: "자동 업데이트 포함(여기에서 끌 수 있어요)"' in sheet("pc-helper-update-ui.js")
    assert sheet("pc-connect-flow.js").count('starterGuest: "로그인하면 쓸 수 있어요"')==1
    assert sheet("claw-composer-connection-status.js").count('guest: "로그인하면 쓸 수 있어요"')==1
    assert 'padiem:auth-state' in sheet("claw-composer-connection-status.js")
    assert 'window.PadiemAuthGate?.authenticated?.() === false' in sheet("pc-connect-flow.js")
    assert 'if (window.PadiemAuthGate?.authenticated() === false)' in sheet("pc-connect-flow.js")


@pytest.fixture(scope="module")
def site():
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self,*args,**kwargs):
            super().__init__(*args,directory=str(STATIC),**kwargs)
        def log_message(self,*args):pass
    server=ThreadingHTTPServer(("127.0.0.1",9434),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:yield f"http://127.0.0.1:{server.server_port}/index.html"
    finally:server.shutdown();thread.join(timeout=5);server.server_close()


@pytest.fixture(scope="module")
def browser():
    p=pytest.importorskip("playwright.sync_api")
    with p.sync_playwright() as pw:
        b=pw.chromium.launch(headless=True)
        try:yield b
        finally:b.close()


def _page(browser,site,width,theme,guest):
    page=browser.new_page(viewport={"width":width,"height":844},reduced_motion="reduce")
    requests=[]
    def on_request(r):
        if "/api/" in r.url: requests.append((r.method,urlsplit(r.url).path))
    page.on("request",on_request)
    def reply(route):
        path=urlsplit(route.request.url).path
        ok=route.request.method=="GET"
        body=(GUEST if guest else SIGNED) if path=="/api/auth/status" else (
          {"ok":True,"links":[],"codes":[]} if path=="/api/pc/pairings" else
          {"ok":True,"devices":[],"rows":[]} if path=="/api/pc/helper-updates" else {"ok":False})
        route.fulfill(status=200 if ok and path in ("/api/auth/status","/api/pc/pairings","/api/pc/helper-updates") else 404,
                      content_type="application/json",body=json.dumps(body))
    page.route("**/api/**",reply)
    page.goto(f"{site}?theme={theme}",wait_until="domcontentloaded")
    page.wait_for_function("guest=>window.PadiemAuthGate?.authenticated?.()===!guest",arg=guest,timeout=12000)
    return page,requests


@pytest.mark.parametrize("width",(390,1440))
@pytest.mark.parametrize("theme",THEMES)
def test_approved_copy_and_no_guest_pc_reads(browser,site,width,theme):
    guest,reads=_page(browser,site,width,theme,True)
    try:
        guest.wait_for_function("""()=>document.querySelector(
            '#pcConnectStarter [data-pc-connect-state]')?.textContent?.trim()==='로그인하면 쓸 수 있어요'
            && document.querySelector('#composerPcStatus .composer-pc-status-label')?.textContent?.trim()
                 ==='로그인하면 쓸 수 있어요'""",timeout=12000)
        assert guest.locator('#pcConnectStarter [data-pc-connect-state]').is_visible()
        assert guest.locator('#composerPcStatus .composer-pc-status-label').is_visible()
        assert guest.locator('#composerPcStatus').get_attribute('data-state')!='connected'
        guest.evaluate("window.dispatchEvent(new Event('padiem:auth-state'))")
        assert guest.locator('#composerPcStatus .composer-pc-status-label').text_content().strip()==APPROVED
        assert not any('/api/pc/pairings' in path for _,path in reads),(theme,width,reads)
        assert all(method=='GET' for method,_ in reads),reads
    finally:guest.close()

    signed,requests=_page(browser,site,width,theme,False)
    try:
        signed.evaluate("document.getElementById('projectDialog').showModal()")
        label=signed.locator('label[for="projectInstructionsInput"]').text_content()
        assert ' '.join(label.split())=='프로젝트 지침 (선택)',(theme,width,label)
        placeholder=signed.locator('#projectInstructionsInput').get_attribute('placeholder')
        assert placeholder is not None and '\n' in placeholder,(theme,width,placeholder)
        assert '\\n' not in placeholder,(theme,width,placeholder)
        signed.evaluate("document.getElementById('projectDialog').close()")
        signed.evaluate("document.getElementById('settingsButton').click()")
        signed.locator('.pc-helper-update-settings p').wait_for(state='visible',timeout=8000)
        assert signed.locator('.pc-helper-update-settings p').text_content().strip()==(
            "자동 업데이트 포함(여기에서 끌 수 있어요)")
        assert all(method=='GET' for method,_ in requests),requests
    finally:signed.close()

"""#8882: History first-use visibility and general-only API receipts.
GET-only mock. No run execution, approval, disconnection, delete, or send.
"""
from __future__ import annotations
import json
import threading
from http.server import SimpleHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
import pytest

STATIC=Path(__file__).resolve().parents[1]/"static"
THEMES=("light","dark","cinematic","padiem-glass","padiem-home")
AUTH={"ready":True,"authenticated":True,"history_ready":True,
      "user":{"email":"fixture@example.invalid","name":"Fixture"}}
RUNS=[{"run_id":f"fixture-general-{i}","status":"completed",
       "action":"general","channel":"chat","title":f"History {i}",
       "result_summary":f"Response {i}","created_at":"2026-11-20T12:00:00Z"}
       for i in range(6)]


@pytest.fixture(scope="module")
def site():
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self,*args,**kwargs):
            super().__init__(*args,directory=str(STATIC),**kwargs)
        def log_message(self,*args):pass
    server=ThreadingHTTPServer(("127.0.0.1",9434),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/index.html"
    finally:
        server.shutdown();thread.join(timeout=5);server.server_close()


@pytest.fixture(scope="module")
def browser():
    pw=pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as p:
        instance=p.chromium.launch(headless=True)
        try:yield instance
        finally:instance.close()


@pytest.mark.parametrize("width",(390,1440))
@pytest.mark.parametrize("theme",THEMES)
def test_six_general_runs_are_visible_and_filter_remains_reversible(browser,site,width,theme):
    page=browser.new_page(viewport={"width":width,"height":844},
                          device_scale_factor=1,reduced_motion="reduce")
    api_calls=[]
    errors=[]
    page.on("pageerror",lambda err:errors.append(str(err)))
    def respond(route):
        path=urlsplit(route.request.url).path
        method=route.request.method
        if "/api/" in path:api_calls.append((method,path))
        data=(AUTH if path=="/api/auth/status" else
              {"ok":True,"runs":RUNS} if path=="/api/claw/runs" else
              {"ok":False,"error":{"code":"fixture-unconfigured"}})
        route.fulfill(status=200 if method=="GET" and path in
                      ("/api/auth/status","/api/claw/runs") else 404,
                      content_type="application/json",body=json.dumps(data))
    page.route("**/api/**",respond)
    try:
        page.goto(f"{site}?theme={theme}",wait_until="domcontentloaded")
        page.locator(".sidebar-account[data-account-state='signed_in']").wait_for(timeout=15000)
        # #9658 (#9665): recent run history lives in the Library now, not in
        # a Claw start-screen disclosure. The section is #clawRunHistory and
        # it shows only while the library surface is open.
        page.evaluate("document.getElementById('filesNavButton').click()")
        page.wait_for_function("()=>document.querySelector('.app-shell')?.dataset.state==='library'",
                               timeout=15000)
        page.wait_for_function("""() => {
          const d=document.getElementById('clawRunHistory');
          return !!d && !d.hidden && getComputedStyle(d).display!=='none'
              && !!document.getElementById('clawRunHistoryList')?.children?.length;
        }""",timeout=15000)
        assert page.locator("#clawRunHistory").is_visible()
        assert page.locator("#clawRunHistoryList .claw-run-card").count()==6
        assert page.locator("#clawRunHistoryEmpty").is_hidden()
        assert page.locator("#clawRunHistoryFilter").get_attribute("aria-pressed")=="true"
        assert page.locator("#clawRunHistoryFilter").get_attribute("data-run-filter")=="all"
        # An explicit tools-only selection can still be made and reversed.
        page.locator("#clawRunHistoryFilter").click()
        page.wait_for_function("""() => {
          const f=document.getElementById('clawRunHistoryFilter');
          return f.dataset.runFilter==='tools' &&
             document.getElementById('clawRunHistoryEmpty').hidden===false;
        }""",timeout=10000)
        assert page.locator("#clawRunHistoryList .claw-run-card").count()==0
        page.locator("#clawRunHistoryFilter").click()
        page.wait_for_function("""() => document.getElementById('clawRunHistoryFilter')
             ?.dataset.runFilter==='all'
             && document.querySelectorAll('#clawRunHistoryList .claw-run-card').length===6""",
             timeout=10000)
        assert page.locator("#clawRunHistoryEmpty").is_hidden()
        assert not errors,(theme,width,errors)
        assert any(path=="/api/claw/runs" for _,path in api_calls),api_calls
        assert all(method=="GET" for method,_ in api_calls),api_calls
    finally:
        page.close()

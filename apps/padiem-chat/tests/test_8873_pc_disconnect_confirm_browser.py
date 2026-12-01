"""#8873: PC card disconnect only opens PadiemConfirmDialog.

No browser-native confirm fallback, no destructive API calls, no approval clicks.
GET-only fake login and one fictional PC. Never test against production.
"""
from __future__ import annotations
import json
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
import pytest
from _support.claw_static import sheet

STATIC=Path(__file__).resolve().parents[1]/"static"
THEMES=("light","dark","cinematic","padiem-glass","padiem-home")
AUTH={"ready":True,"authenticated":True,"history_ready":True,
      "user":{"email":"fixture@example.invalid","name":"Fixture"}}
LINK={"link_id":"fixture_only","mesh_node_id":"fake_device","label":"QA PC","state":"active","online":True}


def test_disconnect_requires_app_confirmation_and_fails_closed():
    source=sheet("pc-pairing-card.js")
    start=source.index('dropLink.addEventListener("click", async () => {')
    end=source.index("    return row;",start)
    body=source[start:end]
    assert "PadiemConfirmDialog" in body
    assert 'if (!dialog || typeof dialog.confirm !== "function") return;' in body
    assert body.index('await dialog.confirm({')<body.index('if (!confirmed) return;')
    assert body.index('if (!confirmed) return;')<body.index('await actions.revokeLink(link);')
    assert 'title: t.revoke' in body and 'message: t.disconnectConfirm' in body
    assert 'confirmLabel: t.revoke' in body and 'cancelLabel: t.cancel' in body
    assert "window.confirm(" not in body and "nativeConfirm" not in body


@pytest.fixture(scope="module")
def site():
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self,*args,**kw):
            super().__init__(*args,directory=str(STATIC),**kw)
        def log_message(self,*args):pass
    server=ThreadingHTTPServer(("127.0.0.1",9434),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    try:yield f"http://127.0.0.1:{server.server_port}/index.html"
    finally:server.shutdown();thread.join(timeout=5);server.server_close()


@pytest.fixture(scope="module")
def browser():
    playwright=pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as pw:
        b=pw.chromium.launch(headless=True)
        try:yield b
        finally:b.close()


@pytest.mark.parametrize("width",(390,1440))
@pytest.mark.parametrize("theme",THEMES)
def test_confirm_opens_without_native_dialog_or_delete(browser,site,width,theme):
    page=browser.new_page(viewport={"width":width,"height":844},reduced_motion="reduce")
    native=[]
    api=[]
    errors=[]
    page.on("dialog",lambda dialog:(native.append(dialog.type),dialog.dismiss()))
    page.on("pageerror",lambda err:errors.append(str(err)))
    def respond(route):
        path=urlsplit(route.request.url).path
        method=route.request.method
        if "/api/" in path:api.append((method,path))
        data=(AUTH if path=="/api/auth/status" else
              {"ok":True,"links":[LINK],"codes":[]} if path=="/api/pc/pairings"
              else {"ok":False})
        route.fulfill(status=200 if method=="GET" and path in
                      ("/api/auth/status","/api/pc/pairings") else 405,
                      content_type="application/json",body=json.dumps(data))
    page.route("**/api/**",respond)
    try:
        page.goto(f"{site}?theme={theme}",wait_until="domcontentloaded")
        page.locator(".sidebar-account[data-account-state='signed_in']").wait_for(timeout=12000)
        page.evaluate("document.getElementById('connectorsNavButton').click()")
        page.locator('#pcPairingSection .pc-pairing-menu-revoke').first.wait_for(state="attached",timeout=12000)
        # Only the fake-test button's click handler: never confirm the operation.
        page.evaluate("""() => document.querySelector(
          '#pcPairingSection .pc-pairing-menu-revoke').click()""")
        page.locator("#confirmDialog[open]").wait_for(state="visible",timeout=8000)
        actual=page.evaluate("""() => ({
          title:document.getElementById('confirmDialogTitle').textContent,
          message:document.getElementById('confirmDialogMessage').textContent,
          cancel:document.getElementById('confirmDialogCancel').textContent,
          confirm:document.getElementById('confirmDialogConfirm').textContent
        })""")
        assert actual=={
            "title":"연결 끊기",
            "message":"이 PC와의 연결을 끊을까요? 이 PC의 폴더 범위도 함께 사라집니다.",
            "cancel":"취소",
            "confirm":"연결 끊기",
        },(theme,width,actual)
        assert not native,(theme,width,native)
        assert all(method=="GET" for method,_ in api),api
        assert not errors,errors
        # Fail-closed when application dialog is unavailable; do not call
        # browser-native confirm, and never send DELETE.
        page.evaluate("""() => {
          document.getElementById('confirmDialog').close();
          window.PadiemConfirmDialog=null;
          document.querySelector('#pcPairingSection .pc-pairing-menu-revoke').click();
        }""")
        assert not page.locator("#confirmDialog").evaluate("el=>el.open")
        assert not native
        assert all(method=="GET" for method,_ in api),api
    finally:page.close()

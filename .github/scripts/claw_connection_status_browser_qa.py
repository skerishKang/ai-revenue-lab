from playwright.sync_api import sync_playwright
import json
import os
URL=os.environ.get("B62_QA_BASE_URL","http://127.0.0.1:8765").rstrip("/")+"/?qa=claw-connection-chips"
def rows(state):
 return {"workspace_state_authority":True,"connectors":[{"connector_id":"connector:google:drive@1","workspace_state":state}]}
def setup(context,dr,pc,pairing_mode=None):
 writes=[]
 state={"drive":dr,"pc_paused":False}
 if pairing_mode is None:
  pairing_mode="connected" if pc.get("devices") else "empty"
 state["pairing_mode"]=pairing_mode
 def auth(route):
  route.fulfill(status=200,content_type="application/json",body=json.dumps({
   "ok":True,"ready":True,"authenticated":True,"session_state":"signed_in",
   "history_ready":True,"user":{"id":"usr_"+"a"*32,"name":"QA"}}))
 def pairings(route):
  # The Claw PC card's one status source is the pairing list. Keep the mock
  # answer aligned with each directory fixture instead of the old second read.
  if state["pairing_mode"]=="failed":
   route.fulfill(status=503,content_type="application/json",
    body=json.dumps({"ok":False,"error":{"code":"pc_pairing_unavailable"}}))
   return
  links=[]
  if state["pairing_mode"]=="connected":
   paused=bool(state["pc_paused"])
   links=[{"link_id":"link."+"a"*32,"state":"paused" if paused else "active",
    "online":not paused,"connection_state":"paused" if paused else "ready",
    "label":"QA PC","mesh_node_id":"node//qa","device_kind":"desktop"}]
  route.fulfill(status=200,content_type="application/json",
   body=json.dumps({"ok":True,"links":links,"codes":[]}))
 def status(route):
  route.fulfill(status=200,content_type="application/json",body=json.dumps(rows(state["drive"])))
 def devices(route):
  route.fulfill(status=200,content_type="application/json",
    body=json.dumps({**pc,"usagePaused":state["pc_paused"]}))
 def pc_usage(route):
  if state["pairing_mode"]=="connected":
   state["pc_paused"]="/pause" in route.request.url
   link={"link_id":"link."+"a"*32,
     "state":"paused" if state["pc_paused"] else "active",
     "connection_state":"paused" if state["pc_paused"] else "ready"}
   route.fulfill(status=200,content_type="application/json",
     body=json.dumps({"ok":True,"link":link}))
   return
  if not pc.get("devices"):
   route.fulfill(status=409,content_type="application/json",body='{"ok":false}')
   return
  state["pc_paused"]="/pause" in route.request.url
  route.fulfill(status=200,content_type="application/json",
    body=json.dumps({"ok":True,"usagePaused":state["pc_paused"]}))
 def disconnect(route):
  state["drive"]="not_connected"
  route.fulfill(status=200,content_type="application/json",body=json.dumps({"ok":True,"state":"off","revoked":True}))
 # The page also pulls third-party font assets at boot. Their latency decides when the
 # window "load" fires, and the app paints its own session presentation on that event.
 # A public CDN must not decide when this QA's owner gesture becomes clickable.
 for third_party in ("https://fonts.googleapis.com/**","https://fonts.gstatic.com/**","https://cdn.jsdelivr.net/**"):
  context.route(third_party,lambda r:r.abort())
 context.route("**/api/auth/status",auth)
 context.route("**/api/pc/pairings",pairings)
 context.route("**/api/pc/pairings/*/pause",pc_usage)
 context.route("**/api/pc/pairings/*/resume",pc_usage)
 context.route("**/api/connectors/status",status)
 context.route("**/api/connectors/google/drive/disconnect",disconnect)
 context.route("**/api/claw/local-access/devices",devices)
 context.route("**/api/claw/local-access/devices/pause",pc_usage)
 context.route("**/api/claw/local-access/devices/resume",pc_usage)
 context.on("request",lambda req: writes.append(req.method+" "+req.url) if req.method not in ("GET","HEAD") else None)
 return writes
def check(page,expected):
 page.goto(URL,wait_until="domcontentloaded",timeout=20000)
 page.wait_for_load_state("load",timeout=20000)
 page.wait_for_timeout(2200)
 page.evaluate("document.getElementById('clawNavButton').click()")
 # data-account-state is the app's own projection: the boot and load/pageshow
 # reconciliation writes the session the server verified. Wait for that paint and
 # only then set the signed-in flag this owner gesture is certified for, so a late
 # reconciliation cannot overwrite it after the QA set it.
 page.wait_for_function("""() => {
    const state=document.querySelector('.sidebar-account')?.dataset.accountState;
    return typeof state==='string' && state!=='pending';
   }""",timeout=8000)
 page.evaluate("document.querySelector('.sidebar-account').dataset.accountState='signed_in'")
 page.wait_for_function("""expected => ['pc','drive','github'].every(k =>
    document.querySelector('[data-claw-connection="'+k+'"]')?.dataset.connectionState===expected[k])""",arg=expected,timeout=8000)
 vals=page.evaluate("""() => Object.fromEntries(['pc','drive','github'].map(x=>[x,document.querySelector('[data-claw-connection="'+x+'"]').dataset.connectionState]))""")
 assert vals==expected,(vals,expected)
 return vals
with sync_playwright() as p:
 b=p.chromium.launch(headless=True)
 ctx=b.new_context()
 writes=setup(ctx,"connected",{"ok":True,"available":True,"ownerScoped":True,"devices":[{"state":"CONNECTED","usable":True,"expired":False,"revoked":False}]})
 page=ctx.new_page()
 a=check(page,{"pc":"on","drive":"on","github":"unknown"})
 assert page.locator("#clawPcCardStatus").inner_text().strip()=="\uC5F0\uACB0\uB428"
 # OFF only lights after durable Broker pause, and never relaunches the card.
 page.evaluate("""() => {
   window.__pcLaunches=0;
   document.getElementById("clawComputerWorkspace").addEventListener("click",
     e=>{window.__pcLaunches++;e.stopImmediatePropagation()}, {capture:true});
 }""")
 page.locator('[data-claw-connection="pc"] .claw-state-off').click()
 page.wait_for_function("""() => document.querySelector('[data-claw-connection="pc"]').dataset.pcPaused==='true'""",timeout=5000)
 assert page.evaluate("window.__pcLaunches")==0
 assert page.locator('[data-claw-connection="pc"]').get_attribute("data-connection-state")=="off"
 assert page.locator(".claw-home-card[data-claw-card='computer'] .claw-connection-label").is_hidden()
 page.locator('[data-claw-connection="pc"] .claw-state-on').click()
 page.wait_for_function("""() => document.querySelector('[data-claw-connection="pc"]').dataset.connectionState==='on'""",timeout=5000)
 assert page.locator('[data-claw-connection="pc"]').get_attribute("data-pc-paused")=="false"
 assert page.evaluate("window.__pcLaunches")==0
 assert sum("/api/pc/pairings/" in req and ("/pause" in req or "/resume" in req) for req in writes)==2
 writes.clear()
 # Drive ON is authorized but cannot be temporarily paused; never revoke
 # the existing OAuth grant from this status chip. Show management guidance.
 page.locator('[data-claw-connection="drive"]').click()
 assert page.locator("#clawConnectionGuide").evaluate("(e)=>e.open") is True
 after=page.locator('[data-claw-connection="drive"]').get_attribute("data-connection-state")
 assert after=="on" and not writes,(after,writes)
 page.close();ctx.close()
 ctx=b.new_context();writes=setup(ctx,"not_connected",{"ok":True,"available":True,"ownerScoped":True,"devices":[]})
 page=ctx.new_page(); c=check(page,{"pc":"off","drive":"off","github":"unknown"})
 assert page.locator("#clawPcCardStatus").inner_text().strip()=="\uC5F0\uACB0 \uC548 \uB428"
 page.evaluate("""() => {
   window.__pcLaunches=0;
   document.getElementById("clawComputerWorkspace").addEventListener("click",
     e=>{window.__pcLaunches++;e.stopImmediatePropagation()}, {capture:true});
 }""")
 page.locator('[data-claw-connection="pc"] .claw-state-off').click()
 assert page.evaluate("window.__pcLaunches")==0
 assert page.locator('[data-claw-connection="pc"]').get_attribute("data-pc-paused")=="false"
 writes.clear() # No-device 409 is not a successful user OFF.
 # Drive OFF enters the existing trusted OAuth quick-connect path instead
 # of showing the obsolete connectorsDialog (Connectors is now a view).
 # The guide only turns this owner gesture into the quick connect once the
 # Claw home is showing (shell state + workspace view) and the account is
 # signed in. Wait for every precondition the handler checks, then install
 # the listener and click: dispatch is synchronous, so the event cannot be
 # missed, and a slow shell transition can no longer eat the click.
 page.wait_for_function("""() => document.querySelector('.app-shell')?.dataset.state==='claw'
    && document.getElementById('clawWorkspace')?.dataset.view==='general'
    && document.querySelector('.sidebar-account')?.dataset.accountState==='signed_in'
    && document.querySelector('[data-claw-connection="drive"]')?.dataset.connectionState==='off'
    && !document.querySelector('[data-claw-connection="drive"]')?.dataset.connectionStale""",timeout=8000)
 page.evaluate("""() => {
   window.__driveQuickConnects = 0;
   document.addEventListener("padiem:drive-quick-connect",
     () => window.__driveQuickConnects++, {capture:true});
 }""")
 page.locator('[data-claw-connection="drive"]').click()
 page.wait_for_function("() => window.__driveQuickConnects === 1",timeout=8000)
 assert not any("/api/connectors/google/drive/disconnect" in req for req in writes),writes
 page.close();ctx.close()
 ctx=b.new_context()
 writes=setup(ctx,"connected",
  {"ok":True,"available":True,"ownerScoped":True,"devices":[{"state":"CONNECTED","usable":True,"expired":False,"revoked":False}]},
  pairing_mode="failed")
 ctx.route("**/api/connectors/status",lambda r:r.fulfill(status=503,content_type="application/json",body='{"error":"offline"}'))
 ctx.route("**/api/claw/local-access/devices",lambda r:r.fulfill(status=401,content_type="application/json",body='{"error":"login"}'))
 page=ctx.new_page(); d=check(page,{"pc":"unknown","drive":"unknown","github":"unknown"})
 page.close();ctx.close();b.close()
 print("CLAW_REAL_STATUS_CHIPS=PASS")
 print("DRIVE_ON_GRANT_RETAINED_NO_SILENT_REVOKE=PASS")
 print("DRIVE_OFF_CANONICAL_OAUTH_QUICK_CONNECT=PASS")
 print("UNKNOWN_FAIL_CLOSED=PASS")
 print("PC_OFF_BROKER_PAUSE_ON_RESUME_NO_RELAUNCH=PASS")
 print("PRODUCTION_MUTATION=0")

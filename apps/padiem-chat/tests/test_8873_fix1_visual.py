"""#8873 follow-up: visual affordances only, with mocked GET-only browser routes."""
import json
import os
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest

STATIC = Path(__file__).resolve().parents[1] / "static"
THEMES = ("light", "dark", "cinematic", "padiem-glass", "padiem-home")
AUTH = {"ready": True, "authenticated": True, "history_ready": True,
        "user": {"email": "fixture@example.invalid", "name": "Fixture"}}
STATUS = {"static_support_vs_workspace_state_separated": True,
          "send_write_authorized": False,
          "connectors": [
              {"connector_id": "connector:google:drive@1", "read_availability": "complete",
               "workspace_state": "connected"},
              {"connector_id": "connector:google:gmail@1", "read_availability": "complete",
               "workspace_state": "not_connected"},
              {"connector_id": "connector:google:calendar@1", "read_availability": "complete",
               "workspace_state": "not_connected"},
              {"connector_id": "connector:telegram:bot@1", "read_availability": "deferred",
               "workspace_state": "unverified",
               "workspace_reason": "no_trusted_b62_workspace_state_projection"},
              {"connector_id": "connector:slack:workspace@1", "read_availability": "deferred",
               "workspace_state": "unverified",
               "workspace_reason": "no_trusted_b62_workspace_state_projection"},
          ]}

# WCAG helpers for the painted ring measurement: every card layer is
# translucent in at least one theme, so the ratio is taken against the
# composited fill, never against a raw computed colour.
_PAINT_JS = r"""
  // Painted colours are not always legacy rgb(): glass paints color-mix()
  // values, which Chrome serialises as color(srgb r g b / a) with 0..1 parts.
  const parse = (value) => {
    const fn = String(value).match(/(rgba?|color)\(([^)]*)\)/i);
    if (!fn) return null;
    const body = fn[2].replace(/\//g, ' ');
    const nums = (body.match(/[\d.]+%?/g) || []).map(
      (v) => (v.endsWith('%') ? parseFloat(v) / 100 : parseFloat(v)));
    if (nums.length < 3) return null;
    const alpha = nums.length > 3 ? nums[3] : 1;
    if (fn[1].toLowerCase() === 'color') {
      return [nums[0] * 255, nums[1] * 255, nums[2] * 255, alpha];
    }
    return [nums[0], nums[1], nums[2], alpha];
  };
  const layers = (el) => {
    const stack = [];
    for (let node = el; node && node.nodeType === 1; node = node.parentElement) {
      const layer = parse(getComputedStyle(node).backgroundColor);
      if (layer && layer[3] > 0) stack.push(layer);
    }
    const canvas = parse(getComputedStyle(document.documentElement).backgroundColor);
    if (canvas && canvas[3] > 0) stack.push(canvas);
    return stack;
  };
  const over = (stack) => {
    let base = [255, 255, 255];
    for (let i = stack.length - 1; i >= 0; i -= 1) {
      const layer = stack[i], alpha = layer[3];
      base = [layer[0] * alpha + base[0] * (1 - alpha),
              layer[1] * alpha + base[1] * (1 - alpha),
              layer[2] * alpha + base[2] * (1 - alpha)];
    }
    return base;
  };
  const paint = (ink, surface) => [
    ink[0] * ink[3] + surface[0] * (1 - ink[3]),
    ink[1] * ink[3] + surface[1] * (1 - ink[3]),
    ink[2] * ink[3] + surface[2] * (1 - ink[3])];
  const lum = (c) => {
    const f = (v) => { v /= 255; return v <= 0.04045 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
    return 0.2126 * f(c[0]) + 0.7152 * f(c[1]) + 0.0722 * f(c[2]);
  };
  const ratio = (foreground, background) => {
    const a = lum(foreground), b = lum(background);
    return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
  };
"""

# #8873 fix 2: the connected tile must paint the ink its own used color-scheme
# selects — the theme success ink on dark, the reviewed standalone ink on light.
# The AA ratios are pinned in test_8873_connector_connected_tile_success.py;
# here the real browser proves the branch actually applies to the tile.
CONNECTED_INK_SCRIPT = r"""() => {
  const el = document.querySelector(
    '#connectorsGrid [data-connector="google-drive"] .connector-tile-status');
  const scheme = getComputedStyle(document.documentElement).colorScheme || 'light';
  const token = scheme.indexOf('dark') >= 0
    ? '--success' : '--standalone-connected-text';
  const probe = document.createElement('span');
  probe.style.color = 'var(' + token + ')';
  el.parentElement.appendChild(probe);
  const expected = getComputedStyle(probe).color;
  probe.remove();
  const ink = getComputedStyle(el).color;
  return {
    text: el.textContent, scheme: scheme, token: token, ink: ink,
    expected: expected,
    match: ink.replace(/\s+/g, '') === expected.replace(/\s+/g, ''),
  };
}"""

# #8873 fix 1: the '다시 시도' pill's 1px inset ring. Every theme but glass
# paints its own --line; glass paints a near-card --panel, so its white --line
# would vanish and only the dark hairline token keeps the outline readable.
PILL_RING_SCRIPT = "() => {" + _PAINT_JS + r"""
  const el = document.querySelector(
    '#connectorsGrid [data-connector="gmail"] .connector-tile-status');
  const shadow = getComputedStyle(el).boxShadow;
  const hit = shadow.match(/rgba?\([^)]*\)|color\([^)]*\)/i);
  const fill = over(layers(el));
  const probe = document.createElement('span');
  probe.style.color = 'var(--line)';
  el.parentElement.appendChild(probe);
  const line = getComputedStyle(probe).color;
  probe.remove();
  if (!hit) return {ring: false, shadow: shadow, line: line,
                    fill: fill.map((v) => Math.round(v))};
  const ring = parse(hit[0]);
  const ink = parse(getComputedStyle(el).color);
  return {
    ring: true,
    shadow: shadow,
    ringColor: hit[0],
    line: line,
    matchesLine: hit[0].replace(/\s+/g, '') === line.replace(/\s+/g, ''),
    fill: fill.map((v) => Math.round(v)),
    contrast: ratio(paint(ring, fill), fill),
    inkContrast: ratio(paint(ink, fill), paint(ring, fill)),
  };
}"""


@pytest.fixture(scope="module")
def site():
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(STATIC), **kwargs)
        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/index.html"
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


@pytest.fixture(scope="module")
def browser():
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as instance:
        b = instance.chromium.launch(headless=True)
        try:
            yield b
        finally:
            b.close()


@pytest.mark.parametrize("width", (390, 1440))
@pytest.mark.parametrize("theme", THEMES)
def test_connectors_fix1_visual(browser, site, width, theme):
    page = browser.new_page(viewport={"width": width, "height": 844},
                            reduced_motion="reduce")
    methods = []
    dialogs = []
    page.on("dialog", lambda dialog: (dialogs.append(dialog.type), dialog.dismiss()))
    def route(reply):
        path = urlsplit(reply.request.url).path
        method = reply.request.method
        methods.append(method)
        known = {
            "/api/auth/status": AUTH,
            "/api/pc/pairings": {"ok": True, "links": [], "codes": []},
            "/api/connectors/status": STATUS,
        }
        ok = method == "GET" and path in known
        reply.fulfill(status=200 if ok else 404, content_type="application/json",
                      body=json.dumps(known.get(path, {"ok": False})))
    page.route("**/api/**", route)
    try:
        page.goto(f"{site}?theme={theme}", wait_until="domcontentloaded")
        page.locator(".sidebar-account[data-account-state='signed_in']").wait_for(timeout=12000)
        page.evaluate("document.getElementById('connectorsNavButton').click()")
        page.locator("#connectorsView").wait_for(state="visible")
        page.wait_for_function("""() => {
          const c=[...document.querySelectorAll('#connectorsGrid .connector-tile')];
          return c.length===7 && c.every(x=>!['loading','connecting','preparing'].includes(x.dataset.connectorStatus));
        }""", timeout=12000)
        visual = page.evaluate("""() => {
          const disconnected=document.querySelector('#connectorsGrid [data-connector="gmail"]');
          const unverified=document.querySelector('#connectorsGrid [data-connector="telegram"] .connector-tile-status');
          const nav=document.querySelector('#workspaceNav');
          const file=document.querySelector('#filesNavButton');
          const n=nav.getBoundingClientRect(), f=file.getBoundingClientRect();
          return {
            arrow:getComputedStyle(disconnected,'::after').content,
            dot:getComputedStyle(unverified,'::before').content,
            dotColor:getComputedStyle(unverified,'::before').color,
            navOverflow:getComputedStyle(nav).overflowY,
            fileVisible:f.bottom<=n.bottom+1 && f.top>=n.top-1,
          };
        }""")
        assert "›" in visual["arrow"], (theme, width, visual)
        # #8873: the inactive "준비 중" state is a hollow ring, never a filled
        # lamp that reads as on/active.
        assert "○" in visual["dot"], (theme, width, visual)
        assert "●" not in visual["dot"], (theme, width, visual)
        # #8873: the connected ● and its text paint the branch ink their own
        # used color-scheme selects, never the fixed light-theme ink on dark.
        ink = page.evaluate(CONNECTED_INK_SCRIPT)
        assert ink["match"], (theme, width, ink)
        if width == 1440:
            assert visual["navOverflow"] == "visible", (theme, visual)
            assert visual["fileVisible"], (theme, visual)
        target = os.environ.get("PADIEM_8873_FIX1_CAPTURES")
        if target:
            out=Path(target); out.mkdir(parents=True, exist_ok=True)
            page.evaluate("async () => await document.fonts.ready")
            page.screenshot(path=str(out/f"연결-연결전-점표시-{width}-{theme}.png"),
                            animations="disabled")
        # Keep the original localized sentence and tile click routing.
        page.evaluate("""() => {
          document.querySelector('#connectorsGrid [data-connector="gmail"]')
            .dataset.connectorStatus='unavailable';
        }""")
        page.wait_for_function("""() => {
          const card=document.querySelector('#connectorsGrid [data-connector="gmail"]');
          return card.dataset.connectorStatus==='unavailable' &&
            card.querySelector('.connector-tile-status').textContent.includes('다시 시도');
        }""", timeout=5000)
        retry=page.evaluate("""() => {
          const card=document.querySelector('#connectorsGrid [data-connector="gmail"]');
          const el=card.querySelector('.connector-tile-status');
          const a=getComputedStyle(el);
          const b=getComputedStyle(document.querySelector('#connectorsRetry'));
          return {
            sentence:el.textContent,
            bg:a.backgroundColor, shadow:a.boxShadow,
            radius:a.borderTopLeftRadius, headerRadius:b.borderTopLeftRadius,
            height:el.getBoundingClientRect().height
          };
        }""")
        assert "다시 시도" in retry["sentence"], retry
        assert retry["bg"] != "rgba(0, 0, 0, 0)", retry
        assert retry["shadow"] != "none", retry
        assert retry["radius"] == retry["headerRadius"], retry
        assert retry["height"] <= 20, retry
        # #8873: every theme keeps its own hairline ring; glass must not paint
        # its white --line over the near-card --panel, so it declares its own
        # ring ink that stays visibly outlined (>= 2:1). The ring's rows sit
        # inside the status text box, so it also has to stay clear of the
        # body-text floor against that ink (>= 4.5:1).
        ring = page.evaluate(PILL_RING_SCRIPT)
        assert ring["ring"], (theme, width, ring)
        assert ring["inkContrast"] >= 4.5, (theme, width, ring)
        if theme == "padiem-glass":
            assert not ring["matchesLine"], (theme, width, ring)
            assert ring["contrast"] >= 2.0, (theme, width, ring)
        else:
            assert ring["matchesLine"], (theme, width, ring)
        if target:
            page.screenshot(path=str(out/f"연결-다시시도-{width}-{theme}.png"),
                            animations="disabled")
        page.locator('#connectorsGrid [data-connector="gmail"]').click()
        page.locator('#connectorDetail').wait_for(state="visible", timeout=5000)
        assert not dialogs
        assert all(method=="GET" for method in methods), methods
    finally:
        page.close()

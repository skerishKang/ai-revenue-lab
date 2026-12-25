"""#9566 PR6: 커넥터 화면 공통 틀 계산값 시험.

커넥터 크게 보기(작업판) 머리·제목·상세 단추는 공통 틀(tool-frame.css)
클래스가 공급한다. 타일 목록과 PC 카드 배치는 화면 고유 규칙으로 그대로
두고, 상세의 뒤로/다시 확인은 보조 단추, 연결은 주요 단추로 읽는다.
이 화면에는 빈 상태 상자가 없어 목록·상세 동작은 기존 시험이 지킨다.
"""
from __future__ import annotations

import json
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "static"
THEMES = ("light", "dark", "cinematic", "padiem-home", "padiem-glass")
WIDTHS = ((1440, 900), (390, 844))
ASSUMED_BG = {
    "light": "#f3f4f6", "dark": "#101418", "cinematic": "#101318",
    "padiem-home": "#f4f1ea", "padiem-glass": "#20242a",
}
SIGNED_IN = {
    "ok": True, "ready": True, "authenticated": True,
    "user": {"name": "Verifier", "email": "verify@example.local",
             "id": "usr_fixture", "picture": None},
    "member_grade": "free", "history_ready": True,
    "project_files_ready": True, "shared_login_enabled": True,
    "shared_session_present": True, "session_state": "signed_in",
}
STATUS_BODY = {
    "static_support_vs_workspace_state_separated": True,
    "send_write_authorized": False,
    "connectors": [
        {"connector_id": "connector:google:drive@1",
         "read_availability": "complete", "workspace_state": "not_connected"},
        {"connector_id": "connector:google:gmail@1",
         "read_availability": "complete", "workspace_state": "not_connected"},
        {"connector_id": "connector:telegram:bot@1",
         "read_availability": "deferred", "workspace_state": "unverified"},
        {"connector_id": "connector:slack:workspace@1",
         "read_availability": "deferred", "workspace_state": "unverified"},
        {"connector_id": "connector:google:calendar@1",
         "read_availability": "complete", "workspace_state": "connected"},
    ],
}


def _rgb(value: str) -> tuple[float, float, float, float]:
    parts = [p.strip() for p in value.replace("rgba(", "").replace("rgb(", "").rstrip(")").split(",")]
    nums = [float(p) for p in parts[:3]]
    alpha = float(parts[3]) if len(parts) > 3 else 1.0
    return (nums[0], nums[1], nums[2], alpha)


def _contrast(fg: str, bg: str) -> float:
    def lum(rgb):
        def channel(v):
            v = v / 255.0
            return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
        return 0.2126 * channel(rgb[0]) + 0.7152 * channel(rgb[1]) + 0.0722 * channel(rgb[2])
    hi, lo = sorted((lum(_rgb(fg)[:3]), lum(_rgb(bg)[:3])), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


READ_JS = r"""(assumedBg) => {
  const parseRgb = (s) => { const m = s.match(/[\d.]+/g).map(Number); return [m[0], m[1], m[2], m[3] === undefined ? 1 : m[3]]; };
  const blend = (fg, bg) => [0, 1, 2].map((i) => Math.round(fg[i] * fg[3] + bg[i] * (1 - fg[3])));
  const effectiveBg = (el) => {
    const assumed = parseRgb(assumedBg.startsWith("#")
      ? `rgb(${parseInt(assumedBg.slice(1, 3), 16)}, ${parseInt(assumedBg.slice(3, 5), 16)}, ${parseInt(assumedBg.slice(5, 7), 16)})`
      : assumedBg);
    const layers = [];
    for (let node = el; node && node.nodeType === 1; node = node.parentElement) {
      const bg = getComputedStyle(node).backgroundColor;
      const parsed = parseRgb(bg);
      if (parsed[3] > 0) layers.push(parsed);
      if (parsed[3] >= 1) break;
    }
    let out = assumed;
    for (let i = layers.length - 1; i >= 0; i--) out = blend(layers[i], out);
    return `rgb(${out[0]}, ${out[1]}, ${out[2]})`;
  };
  const probeRgb = (expr) => {
    const probe = document.createElement("span");
    probe.style.color = expr;
    probe.style.display = "none";
    document.body.appendChild(probe);
    const value = getComputedStyle(probe).color;
    probe.remove();
    return value;
  };
  const view = document.getElementById("connectorsView");
  const title = document.getElementById("connectorsViewTitle");
  const titleStyle = getComputedStyle(title);
  const kicker = view.querySelector(".tool-kicker");
  const kickerStyle = getComputedStyle(kicker);
  const detail = document.getElementById("connectorDetail");
  const back = document.getElementById("connectorDetailBack");
  const connect = document.getElementById("connectorDetailConnect");
  const retry = document.getElementById("connectorDetailRetry");
  const rect = (el) => { const r = el.getBoundingClientRect(); return {left: r.left, right: r.right, width: r.width, height: r.height}; };
  const detailRead = (el, extra) => {
    if (!el) return {present: false, ...extra};
    const s = getComputedStyle(el);
    return {present: true, ...extra(el), background: s.backgroundColor, color: s.color, rect: rect(el)};
  };
  return {
    hasToolView: view.classList.contains("tool-view"),
    hasToolHead: view.querySelector(".tool-head") !== null,
    headHeight: view.querySelector(".tool-head").getBoundingClientRect().height,
    titleHeight: title.getBoundingClientRect().height,
    titleSize: titleStyle.fontSize,
    titleWeight: titleStyle.fontWeight,
    titleColor: titleStyle.color,
    titleBg: effectiveBg(title),
    kickerDisplay: kickerStyle.display,
    kickerColor: kickerStyle.color,
    probeAccentStrong: probeRgb("var(--accent-strong)"),
    accentVar: probeRgb("var(--accent)"),
    accentContrastVar: probeRgb("var(--accent-contrast)"),
    overflowX: document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1,
    back: detailRead(back, (el) => ({toolSecondary: el.classList.contains("tool-secondary")})),
    connect: detailRead(connect, (el) => ({toolPrimary: el.classList.contains("tool-primary")})),
    retry: detailRead(retry, (el) => ({toolSecondary: el.classList.contains("tool-secondary")})),
    detailLeft: detail ? rect(detail).left : null,
  };
}"""


class _StaticHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *args):  # noqa: D102
        pass


@pytest.fixture(scope="module")
def base():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _StaticHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture(scope="module")
def browser():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        pytest.skip("playwright not installed")
    with sync_playwright() as playwright:
        with playwright.chromium.launch() as launched:
            yield launched


def _route(request):
    url = request.request.url
    if "127.0.0.1" not in url:
        request.abort()
        return
    if "/api/auth/status" in url:
        body = SIGNED_IN
    elif "/api/connectors/status" in url:
        body = STATUS_BODY
    elif "/api/connectors/github/status" in url:
        body = {"ok": True, "state": "off", "linked": False}
    elif "/api/pc/pairings" in url:
        request.fulfill(status=503, content_type="application/json",
                        body=json.dumps({"ok": False, "error": {"code": "pc_pairing_unavailable"}}))
        return
    elif "/api/" in url:
        request.fulfill(status=404, content_type="application/json",
                        body=json.dumps({"ok": False}))
        return
    else:
        request.continue_()
        return
    request.fulfill(status=200, content_type="application/json",
                    body=json.dumps(body))


def _open_connectors(page, base_url, theme):
    page.goto(f"{base_url}/index.html?theme={theme}", wait_until="load", timeout=30000)
    page.wait_for_selector(".app-shell", timeout=15000)
    page.evaluate("(t) => document.documentElement.setAttribute('data-theme', t)", theme)
    page.wait_for_selector(
        ".sidebar-account[data-account-state='signed_in']", timeout=15000)
    page.evaluate("() => document.getElementById('connectorsNavButton').click()")
    page.wait_for_selector("#connectorsView", state="visible", timeout=15000)
    page.wait_for_function(
        "() => document.querySelectorAll('#connectorsGrid .connector-tile').length >= 7",
        timeout=15000)
    page.evaluate("async () => { await document.fonts.ready; }")
    page.wait_for_timeout(900)
    page.evaluate(
        "() => new Promise((d) => requestAnimationFrame(() => requestAnimationFrame(d)))")


def _open_computer_detail(page):
    page.locator("#connectorComputerCard").click(timeout=10000)
    page.wait_for_selector("#connectorDetail", state="visible", timeout=15000)
    page.wait_for_selector("#connectorDetailRetry", state="visible", timeout=15000)
    page.wait_for_timeout(500)
    page.evaluate(
        "() => new Promise((d) => requestAnimationFrame(() => requestAnimationFrame(d)))")


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("width,height", WIDTHS)
def test_connectors_frame_computed(browser, base, theme, width, height):
    page = browser.new_page(viewport={"width": width, "height": height},
                            reduced_motion="reduce")
    page.route("**/*", _route)
    try:
        _open_connectors(page, base, theme)
        tiles = page.evaluate(READ_JS, ASSUMED_BG[theme])
        assert tiles["hasToolView"], "connectors view carries tool-view"
        assert tiles["hasToolHead"], "connectors header carries tool-head"
        assert tiles["headHeight"] + 1 >= tiles["titleHeight"], tiles
        assert tiles["titleSize"] == ("21px" if width <= 920 else "26px"), tiles
        assert tiles["titleWeight"] == "750", tiles
        if width <= 920:
            assert tiles["kickerDisplay"] == "none", tiles
        else:
            assert tiles["kickerDisplay"] != "none", tiles
        assert tiles["kickerColor"] == tiles["probeAccentStrong"], tiles
        if theme == "padiem-home":
            # Home paints a light gradient image over a dark base color, so
            # the color walk cannot see the backdrop; measure it painted,
            # like the glass tab check in the automation/library frame test.
            import io

            from PIL import Image

            box = page.locator("#connectorsViewTitle").bounding_box()
            shot = page.screenshot(clip={
                "x": box["x"], "y": box["y"],
                "width": box["width"] + 40, "height": box["height"],
            })
            image = Image.open(io.BytesIO(shot)).convert("RGB")
            bg = image.getpixel((int(box["width"]) + 20, int(box["height"] // 2)))
            assert _contrast(tiles["titleColor"],
                             f"rgb({bg[0]}, {bg[1]}, {bg[2]})") >= 3.0, (tiles, bg)
        else:
            assert _contrast(tiles["titleColor"], tiles["titleBg"]) >= 3.0, tiles
        assert tiles["overflowX"], tiles

        _open_computer_detail(page)
        detail = page.evaluate(READ_JS, ASSUMED_BG[theme])
        back = detail["back"]
        assert back["present"] and back["toolSecondary"], detail
        assert back["rect"]["height"] >= 44, detail
        assert abs(back["rect"]["left"] - detail["detailLeft"]) <= 1, detail
        connect = detail["connect"]
        assert connect["present"] and connect["toolPrimary"], detail
        assert connect["background"] == detail["accentVar"], detail
        assert connect["color"] == detail["accentContrastVar"], detail
        assert connect["rect"]["height"] >= 44, detail
        assert _contrast(connect["color"], connect["background"]) >= 4.5, detail
        retry = detail["retry"]
        assert retry["present"] and retry["toolSecondary"], detail
        assert retry["rect"]["height"] >= 44, detail

        page.locator("#connectorDetailBack").click(timeout=10000)
        page.wait_for_selector("#connectorsViewBody", state="visible", timeout=15000)
        page.wait_for_function(
            "() => document.querySelectorAll('#connectorsGrid .connector-tile').length >= 7",
            timeout=15000)
    finally:
        page.close()

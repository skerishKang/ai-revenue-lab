"""#10426: 등급 선택이 있는 화면의 도구 이동, 배치와 누르는 영역을 측정한다."""
from __future__ import annotations

import json
import mimetypes
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

pytestmark = pytest.mark.skipif(sync_playwright is None, reason="playwright not installed")
STATIC = Path(__file__).resolve().parents[1] / "static"
THEMES = STATIC.parents[1] / "padiem-chat" / "static"
PORT = 9475
BASE = f"http://127.0.0.1:{PORT}/apps/council/"
FILES = "/api/projects/test-council/files"
STYLES = ("classic", "modern", "dark", "light", "minimal")
HEIGHTS = {360: 780, 390: 844, 620: 844, 621: 844, 767: 1024, 768: 1024, 769: 1024,
           820: 1180, 834: 1194, 900: 1000, 901: 800, 915: 800, 929: 800, 930: 800,
           1024: 768, 1121: 900, 1199: 900, 1200: 900, 1280: 900}
RECEIPT = "sf_" + "ab12" * 8


class _StaticHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/apps/council/":
            target = STATIC / "index.html"
        elif path.startswith("/apps/council/static/"):
            target = (STATIC / path.partition("/static/")[2]).resolve()
            if not target.is_relative_to(STATIC):
                self.send_error(404)
                return
        elif path in ("/padiem-tokens.css", "/padiem-themes.css"):
            target = THEMES / path[1:]
        else:
            self.send_error(404)
            return
        if not target.is_file():
            self.send_error(404)
            return
        body = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(str(target))[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(scope="module")
def browser():
    with ThreadingHTTPServer(("127.0.0.1", PORT), _StaticHandler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with sync_playwright() as pw:
                instance = pw.chromium.launch(headless=True)
                try:
                    yield instance
                finally:
                    instance.close()
        finally:
            server.shutdown()
            thread.join(timeout=5)


def _record(kind, key, name, **dates):
    return {"doc_kind": kind, "id": key, "name": name, "country": "kr", "media_type": "text/plain", **dates}


def _mock(route, state):
    req = route.request
    url = urlsplit(req.url)
    if url.path == "/api/site-feedback":
        state["feedback"].append(req.method)
        route.fulfill(status=201, json={"ok": True, "feedback": {"id": RECEIPT}},
                      headers={"Access-Control-Allow-Origin": "*"})
        return
    if url.netloc != f"127.0.0.1:{PORT}":
        route.abort()
        return
    path = url.path
    if not path.startswith("/api/"):
        route.continue_()
        return
    data = {}
    if path == "/api/chat/stream":
        raw = req.post_data or ""
        answer = "겨울 독서 한마당에 오신 주민 여러분, 반갑습니다."
        body = "data: " + json.dumps({"delta": answer}, ensure_ascii=False) + '\n\nevent: done\ndata: {"done":true}\n\n'
        route.fulfill(content_type="text/event-stream", body=body)
        return
    if path == "/api/auth/status":
        data = {"authenticated": True, "member_grade": "pro", "user": {"name": "시험"}}
    elif path == "/api/account/model-selection":
        data = {"allowed_tiers": ["free", "plus", "pro"], "restorable_tier": "pro"}
    elif path == "/api/projects":
        data = {"projects": [{"id": "test-council", "name": "의원3종"}]}
    elif path == FILES and req.method == "POST":
        if req.headers.get("content-type") == "application/octet-stream":
            state["uploads"] += 1
            route.fulfill(json={"file": {"id": f"image{state['uploads']}", "name": "garden.png"}})
            return
        saved = req.post_data_json
        state["saves"].append(saved)
        key = f"new-{len(state['saves'])}"
        record = _record(saved.get("doc_kind"), key, saved["name"], created_at="2026-12-25T02:00:00Z")
        record.update(media_type=saved["media_type"], content_chars=len(saved["text"]))
        state["records"].append(record)
        state["contents"][key] = saved["text"]
        data = {"file": record}
    elif path == FILES:
        data = {"files": state["records"]}
    elif path.startswith(FILES + "/"):
        key = path.rsplit("/", 1)[1]
        file = next(f for f in state["records"] if f["id"] == key)
        data = {"file": {**file, "content": state["contents"][key]}}
    route.fulfill(json=data)


@contextmanager
def _open(browser, width, records=(), style="light"):
    ctx = browser.new_context(viewport={"width": width, "height": HEIGHTS[width]}, locale="ko-KR",
                              timezone_id="Asia/Seoul", reduced_motion="reduce")
    try:
        state = {
            "records": [
                _record("meeting", "m1", "행사 준비.txt", created_at="2026-12-01"),
                _record("meeting", "m2", "프로그램 회의.txt", created_at="2026-12-02"),
                *records,
            ],
            "contents": {"m1": "강당에서 행사를 엽니다.", "m2": "그림책 읽기와 도서 나눔을 준비합니다."},
            "saves": [], "feedback": [], "uploads": 0,
        }
        ctx.set_default_timeout(6000)
        ctx.route("**/*", lambda route: _mock(route, state))
        ctx.add_init_script(f"localStorage.setItem('padiem-council-style', '{style}')")
        page = ctx.new_page()
        page.goto(BASE)
        page.locator("#councilAuthAction", has_text="내 계정").wait_for()
        page.wait_for_function("document.querySelectorAll('.council-book-check').length === 2")
        page.evaluate("document.fonts.ready")
        assert page.locator("html").get_attribute("data-style") == style
        page.locator("#councilTier").wait_for()
        assert page.locator("#councilTier option").count() >= 2
        yield page, state
    finally:
        ctx.close()


def _tool(page, tool):
    page.locator(f'button.council-card-select[data-tool="{tool}"]').first.click()
    page.locator(f'html[data-active-tool="{tool}"] #councilBack').wait_for()


def _generate(page, tool):
    name = tool.capitalize()
    form = page.locator(f"#council{name}Form")
    field = "title" if tool == "meeting" else "event"
    form.locator(f"[name={field}]").fill("겨울 독서 한마당")
    if tool != "speech":
        form.locator("[name=content]").fill("강당에서 그림책 낭독과 도서 나눔을 준비합니다.")
    page.locator(f"#council{name}Generate").click()
    page.locator(f"#council{name}Result").wait_for()
    page.wait_for_function("s => !document.querySelector(s).disabled", arg=f"#council{name}Generate")


def _photo(page):
    data = page.evaluate("Array.from(atob(document.createElement('canvas').toDataURL().split(',')[1]), c => c.charCodeAt(0))")
    page.locator("#councilSnsPhotoInput").set_input_files(
        [{"name": f"garden{i}.png", "mimeType": "image/png", "buffer": bytes(data)} for i in range(2)]
    )
    page.locator(".council-photo-item").nth(1).wait_for()


def _resize(page, width):
    page.set_viewport_size({"width": width, "height": HEIGHTS[width]})
    page.evaluate("document.fonts.ready")
    page.evaluate("new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")


METRICS = """() => {
    const single = s => document.querySelector(s);
    const box = s => single(s).getBoundingClientRect();
    // 접힌 details의 입력칸에도 이전 배치 좌표가 남을 수 있다.
    const shown = e => e.checkVisibility({visibilityProperty: true, contentVisibilityAuto: true});
    const overlaps = (a, b) => a.width && a.height && b.width && b.height &&
        a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;
    const feedback = box('.pf-cfb-open');
    const label = e => e.id || e.className || e.tagName;
    const small = [], covered = [];
    const targets = 'a[href],button,input:not([type=hidden]),select,textarea,summary,[role=button]';
    const controls = [...document.querySelectorAll(targets)].filter(shown);
    for (const e of controls) {
        if (e.closest('.pf-cfb-honeypot, .council-tool-search') || e.matches('.pf-cfb-open, .council-skip')) continue;
        const hit = e.matches('[type=checkbox],[type=radio]') && e.closest('label') || e;
        const r = hit.getBoundingClientRect();
        if (r.width < 44 || r.height < 44) small.push([label(e), r.width, r.height]);
        if (overlaps(r, feedback)) covered.push(label(e));
    }
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let t; (t = walker.nextNode());) {
        if (!t.nodeValue.trim() || t.parentElement.closest('script,style,.pf-cfb-open,option,textarea')) continue;
        if (!shown(t.parentElement)) continue;
        const range = document.createRange();
        range.selectNodeContents(t);
        if ([...range.getClientRects()].some(r => overlaps(r, feedback))) covered.push(label(t.parentElement));
    }
    if (innerWidth >= 901 && box('#councilSearch').width < 44) small.push(['검색', box('#councilSearch').width]);
    const menus = ['.council-nav', '.council-tool-nav'].filter(s => shown(single(s)));
    const root = document.documentElement;
    return {menus, small, covered, position: getComputedStyle(single('.pf-cfb-open')).position,
        overflow: root.scrollWidth - root.clientWidth, right: box('#councilThemeTrigger').right,
        tier: !!shown(single('#councilTier')), feedback: [feedback.width, feedback.height],
        nav: menus.map(s => single(s).querySelectorAll('[data-nav]').length)};
}"""

HOME = """() => {
    const rect = s => document.querySelector(s).getBoundingClientRect();
    const cards = [...document.querySelectorAll('.council-menu .council-card')].map(e => e.getBoundingClientRect());
    const title = rect('#councilWorksTitle'), side = rect('.council-works-side'), note = rect('.council-works-note');
    const overlap = (a, b) => a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;
    return {rows: cards.map(r => [r.x,r.y,r.width]), gap: cards[0].top - title.bottom,
        width: rect('.council-menu').width, collision: [title,side,note,...cards].some((r,i,rs) =>
            rs.slice(i+1).some(q => overlap(r,q)))};
}"""


def _prepare(page, tool):
    if tool != "home":
        _tool(page, tool)
        if tool == "sns":
            _photo(page)
        _generate(page, tool)
    page.evaluate("window.scrollTo({top:0,behavior:'instant'})")


@pytest.mark.parametrize("style", STYLES)
@pytest.mark.parametrize("tool", ["home", "speech", "sns", "meeting"])
def test_logged_in_layout(browser, style, tool):
    errors = []
    with _open(browser, 1280, style=style) as (page, _):
        _prepare(page, tool)
        if tool == "speech":
            page.locator(".council-more summary").click()
            page.locator('textarea[name="message"]').wait_for()
        page.evaluate("window.scrollTo({top:0,behavior:'instant'})")
        for width in HEIGHTS:
            _resize(page, width)
            data = page.evaluate(METRICS)
            expected = ".council-nav" if width >= 901 else ".council-tool-nav"
            if data["menus"] != [expected] or data["nav"] != [5 if width >= 901 else 4]:
                errors.append((width, "메뉴", data["menus"]))
            if data["overflow"] or data["right"] > width or not data["tier"]:
                errors.append((width, "머리줄", data["overflow"], data["right"]))
            if data["small"] or min(data["feedback"]) < 44:
                errors.append((width, "누르는 영역", data["small"]))
            if data["covered"] or data["position"] != ("static" if width < 1200 else "fixed"):
                errors.append((width, "의견", data["position"], data["covered"]))
            if tool == "home":
                home = page.evaluate(HOME)
                a, b, c = home["rows"]
                if 768 <= width <= 900:
                    assert a[1] == b[1] < c[1] and a[0] == c[0]
                    if abs(home["width"] - c[2]) > 0.5:
                        errors.append((width, "셋째 카드", c[2], home["width"]))
                if home["gap"] < 16 or home["collision"]:
                    errors.append((width, "제목", home))
    assert not errors, errors


def _inside(locator, width, height):
    rect = locator.bounding_box()
    assert rect and 0 <= rect["x"] < rect["x"] + rect["width"] <= width, rect
    assert 0 <= rect["y"] < rect["y"] + rect["height"] <= height, rect


@pytest.mark.parametrize("width", [360, 390, 620, 621, 820, 901, 915, 929, 930, 1024, 1199, 1200, 1280])
def test_menu_anchors_and_feedback(browser, width):
    with _open(browser, width) as (page, state):
        _tool(page, "speech")
        for trigger, panel in [("#councilAuthAction", "#councilAccountMenu"),
                               ("#councilThemeTrigger", "#councilThemePanel")]:
            button = page.locator(trigger)
            button.click()
            popup = page.locator(panel)
            _inside(popup, width, HEIGHTS[width])
            b = button.bounding_box()
            assert 0 <= popup.bounding_box()["y"] - b["y"] - b["height"] <= 16
            button.click()
        _generate(page, "speech")
        feedback = page.locator(".pf-cfb-open")
        feedback.click()
        panel = page.locator("form.pf-cfb-panel")
        _inside(panel, width, HEIGHTS[width])
        panel.locator("textarea").fill("글자가 보입니다.")
        panel.locator('button[type="submit"]').click()
        toast = page.locator(".pf-cfb-toast")
        toast.wait_for()
        _inside(toast, width, HEIGHTS[width])
        assert state["feedback"].count("POST") == 1
        assert RECEIPT in toast.inner_text()


@pytest.mark.parametrize("width", [768, 769, 820, 834, 900, 901, 915, 929, 930, 1024, 1199, 1200, 1280])
def test_visible_navigation_reaches_each_tool(browser, width):
    with _open(browser, width) as (page, _):
        nav = page.locator(".council-nav" if width > 900 else ".council-tool-nav")
        for tool in ["speech", "sns", "meeting"]:
            item = nav.locator(f'[data-nav="{tool}"]')
            assert item.is_visible()
            page.evaluate("window.scrollTo({top:0,behavior:'instant'})")
            assert item.evaluate("""e => {
                const r = e.getBoundingClientRect();
                return e.contains(document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2));
            }""")
            item.click()
            assert page.locator("html").get_attribute("data-active-tool") == tool

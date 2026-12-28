"""#10427: 글자 대비, 항목 이름, 실제 조작 순서와 의견 창을 검사한다."""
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
           1024: 768, 1199: 900, 1200: 900, 1280: 900}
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
        if "[초안]" in raw or "다음은 사용자가 선택한 활동 기록 본문입니다" in raw:
            answer = "주민 활동집\n\n1장. 겨울 독서\n책을 읽었습니다.\n\n[확인할 곳]\n1장: 회의_행사 준비 (2).txt — 내용 확인"
            if "[초안]" in raw:
                answer += "\n고친 곳: 0"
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
        saved = req.post_data_json
        state["saves"].append(saved)
        key = f"new-{len(state['saves'])}"
        name = state.get("returned", saved["name"]) if saved.get("doc_kind") else saved["name"]
        record = _record(saved.get("doc_kind"), key, name, created_at="2026-12-25T02:00:00Z")
        record.update(media_type=saved["media_type"], content_chars=len(saved["text"]))
        state["records"].append(record)
        state["contents"][key] = saved["text"]
        data = {"file": record}
    elif path == FILES:
        data = {"files": state["records"]}
    elif path.startswith(FILES + "/"):
        key = path.rsplit("/", 1)[1]
        state["reads"].append(key)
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
                _record("meeting", "m1", "회의_행사 준비 (2).txt", created_at="2026-12-01"),
                _record("meeting", "m2", "프로그램 회의.txt", created_at="2026-12-02"),
                *records,
            ],
            "contents": {"m1": "강당에서 행사를 엽니다.", "m2": "그림책 읽기와 도서 나눔을 준비합니다."},
            "saves": [], "feedback": [], "reads": [],
        }
        state["contents"].update({r["id"]: "불러온 글 " + r["id"] for r in records})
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


def _resize(page, width):
    page.set_viewport_size({"width": width, "height": HEIGHTS[width]})
    page.evaluate("document.fonts.ready")
    page.evaluate("new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")


# 색 혼합·투명도를 포함한 브라우저 계산값을 캔버스에 겹쳐 상대 휘도를 구한다.
CONTRAST = """(e, pseudo) => {
    const ctx = document.createElement('canvas').getContext('2d', {willReadFrequently:true});
    function paint(color, opacity = 1) {
        ctx.globalAlpha = opacity;
        ctx.fillStyle = color;
        ctx.fillRect(0, 0, 1, 1);
    }
    function luminance() {
        const [r,g,b] = Array.from(ctx.getImageData(0,0,1,1).data, v => {
            const s = v / 255;
            return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
        });
        return 0.2126*r + 0.7152*g + 0.0722*b;
    }
    const layers = [];
    for (let node = e; node; node = node.parentElement) layers.unshift(getComputedStyle(node).backgroundColor);
    paint('white');
    layers.forEach(color => paint(color));
    const bg = luminance();
    const ink = getComputedStyle(e, pseudo);
    paint(ink.color, Number(ink.opacity));
    const fg = luminance();
    return {ratio:(Math.max(bg,fg)+0.05)/(Math.min(bg,fg)+0.05),
            ink:ink.color, value:getComputedStyle(e).color};
}"""


def _colors(page):
    measures = []
    for tool in ("speech", "sns", "meeting"):
        _tool(page, tool)
        form = page.locator(f"#council{tool.capitalize()}Form")
        if tool == "speech":
            form.locator("summary").click()
        for field in form.locator("[placeholder]:visible").all():
            measures.append(("예시", field.evaluate(CONTRAST, "::placeholder")))
        _generate(page, tool)
        message = page.locator(f"#council{tool.capitalize()}Notice.council-notice-success")
        message.wait_for()
        measures.append(("성공", message.evaluate(CONTRAST)))
        page.locator("#councilBack").click()
    return measures


@pytest.mark.parametrize("style", STYLES)
@pytest.mark.parametrize("width", [390, 820, 1280])
def test_ink_on_the_actual_surface(browser, style, width):
    with _open(browser, width, style=style) as (page, _):
        eyebrow = page.locator(".council-works-intro .council-eyebrow")
        assert eyebrow.is_visible()
        measures = [("소개", eyebrow.evaluate(CONTRAST))]
        measures.extend(_colors(page))
        assert sum(label == "예시" for label, _ in measures) >= 10
        assert all(m["ink"] != m["value"] for label, m in measures if label == "예시")
        assert min(m["ratio"] for _, m in measures) >= 4.5, measures


@pytest.mark.parametrize("width", [390, 820, 1280])
def test_words_country_and_sns_group(browser, width):
    with _open(browser, width) as (page, _):
        theme = page.locator("#councilThemeTrigger")
        theme.click()
        group = page.locator("#councilCountryGroup")
        assert group.is_hidden() and page.locator("#councilStyleGroup").is_visible()
        country = page.locator("#councilCountry")
        country.evaluate("s => s.add(new Option('두 번째', 'fr'))")
        assert group.is_visible()
        country.evaluate("s => s.options[1].disabled = true")
        assert group.is_hidden()
        theme.click()
        for tool, label in [("speech", "초안 생성"), ("sns", "초안 생성"), ("meeting", "요약 생성")]:
            _tool(page, tool)
            assert page.locator(f"#council{tool.capitalize()}Generate").inner_text() == label
            if tool == "sns":
                info = page.locator("#councilSnsForm fieldset").filter(has_text="행사 정보")
                assert info.count() == 1 and info.locator("legend").inner_text() == "행사 정보"
                names = info.locator("input,select,textarea").evaluate_all("els=>els.map(e=>e.name)")
                assert names == ["event", "whenwhere", "content", "memo", "audience", "tone"]
                assert info.locator(".council-sns-tabs,#councilSnsPhotoBox,#councilSnsGenerate").count() == 0
                assert page.locator("#councilSnsForm > :is(.council-sns-tabs,#councilSnsPhotoBox,.council-form-actions)").count() == 3
            if tool == "meeting":
                # #10580: the records and the book button live in the 활동집 tab.
                page.locator("#councilMeetingTabBook").click()
                count = page.locator("#councilBookSelectedCount")
                assert count.inner_text() == "0건 선택됨"
                assert page.get_by_text("기록을 1건 이상 골라 주세요.", exact=True).is_visible()
                for i, box in enumerate(page.locator(".council-book-check").all(), 1):
                    box.check()
                    assert count.inner_text() == f"{i}건 선택됨"
            page.locator("#councilBack").click()


def _fingerprint(locator):
    return locator.evaluate("""e=>{
        const s = getComputedStyle(e);
        return [s.fontFamily,s.fontSize,s.fontWeight,s.backgroundColor,s.color,s.border,s.borderRadius,s.padding,s.minHeight];
    }""")


def _download(page, name):
    with page.expect_download(timeout=6000) as pending:
        page.locator(f"#council{name}Download").click()
    file = pending.value
    return file.suggested_filename, file.path().read_bytes().decode("utf-8-sig")


@pytest.mark.parametrize("width", [390, 820, 1280])
def test_short_titles_keep_file_identity_and_format(browser, width):
    date = "2026-12-22"
    sources = [("speech", "s", "축사_독서회_2026-12-22 (2).txt"), ("book", "b", "활동집 - 독서회 (2).txt"),
               ("sns", "i", "SNS_인스타그램_독서회_2026-12-22 (2).txt"), ("sns", "f", "SNS_페이스북_독서회.txt"),
               ("sns", "t", "SNS_블로그_독서회.txt")]
    records = [_record(k, key, name, created_at=date, content_chars=118) for k, key, name in sources]
    records.append(_record("book", "old", "활동집 - 이전.txt", created_at="2026-12-01", content_chars=77))
    with _open(browser, width, records) as (page, state):
        styles = []
        for kind, key, name in sources:
            _tool(page, "meeting" if kind == "book" else kind)
            if kind == "book":
                page.locator("#councilMeetingTabBook").click()
            scope = page.locator({"speech": "#councilSpeechSaved", "sns": "#councilSnsSaved", "book": ".council-book-list"}[kind])
            row = scope.locator(f'button[title="{name}"]')
            assert row.count() == 1 and row.is_visible()
            page.mouse.move(1, 1)
            assert not row.evaluate("e => e.matches(':hover')")
            styles.append(_fingerprint(row))
            title = row.locator(".council-saved-title")
            assert title.inner_text() == ("독서회 (2)" if "(2)" in name else "독서회")
            assert title.get_attribute("title") == name
            assert row.locator(".council-saved-meta").text_content() == " · 2026-12-22 · 118자"
            assert row.bounding_box()["height"] >= 44
            if kind == "sns":
                badge = row.locator(".council-saved-platform")
                assert badge.inner_text() == name.split("_")[1]
                assert badge.evaluate("e => parseFloat(getComputedStyle(e).fontSize)") < 16
            if kind == "book":
                assert scope.locator(".council-saved-title").all_inner_texts() == ["독서회 (2)", "이전"]
            before_read = len(state["reads"])
            expected = state["contents"][key]
            output = page.locator(f"#council{kind.capitalize()}Output")
            row.click()
            page.wait_for_function("([e,value]) => e.value === value", arg=[output.element_handle(), expected])
            assert key in state["reads"][before_read:]
            if kind == "speech":
                scope.locator(".council-speech-use-ref").first.click()
                page.wait_for_function("() => document.querySelector('#councilSpeechForm [name=style]').value === '불러온 글 s'")
            if kind == "sns":
                platform = {"i": "instagram", "t": "blog", "f": "facebook"}[key]
                assert page.locator(f'[data-platform="{platform}"]').first.get_attribute("aria-pressed") == "true"
                assert _download(page, "Sns") == (name, expected)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.locator("#councilBack").click()
        assert all(item == styles[0] for item in styles)


@pytest.mark.parametrize("width", [390, 820, 1280])
def test_record_notes_and_saved_highlight_by_id(browser, width):
    old = _record("book", "another", "주민 활동집.txt", created_at="2026-12-26", content_chars=37)
    with _open(browser, width, [old]) as (page, state):
        _tool(page, "meeting")
        page.locator("#councilMeetingTabBook").click()
        line = page.locator(".council-archive-name").first
        assert line.inner_text().strip() == "행사 준비 (2)"
        assert line.locator("..").get_attribute("title") == "회의_행사 준비 (2).txt"
        page.locator(".council-book-check").first.check()
        page.locator("#councilBookGenerate").click()
        page.locator("#councilBookFactResult").wait_for()
        assert page.locator(".council-book-notes-list").inner_text() == "1장: 행사 준비 (2) — 내용 확인"
        page.locator("#councilBookSave").click()
        current = page.locator('.council-book-open[aria-current="true"]')
        current.wait_for()
        assert page.locator(".council-book-open .council-saved-title").all_inner_texts() == ["주민 활동집"] * 2
        assert current.get_attribute("title") == state["saves"][0]["name"] == "활동집 - 주민 활동집.txt"
        assert current.get_attribute("data-file-id") == "new-1"
        assert page.locator("#councilBookNotice").inner_text() == "내 기록에 저장했습니다 — 주민 활동집"


@pytest.mark.parametrize("tool,prefix", [("speech", "축사_"), ("sns", "SNS_블로그_"), ("meeting", "회의_")])
def test_save_notice_and_display_match(browser, tool, prefix):
    with _open(browser, 390) as (page, state):
        _tool(page, tool)
        _generate(page, tool)
        state["returned"] = prefix + "독서 한마당 (2).txt"
        stem = "#council" + tool.capitalize()
        page.locator(stem + "Save").click()
        if tool == "meeting":
            # #10580 4: the saved notice carries the 활동집 만들기 button, and the
            # new record is listed in the 활동집 tab.
            page.wait_for_function("() => document.querySelector('#councilMeetingBookGo') !== null")
            notice_text = page.locator(stem + "Notice").inner_text()
            assert notice_text.startswith("내 기록에 저장했습니다 — 독서 한마당 (2)"), notice_text
            assert page.locator("#councilMeetingBookGo").inner_text().strip() == "활동집 만들기"
            page.locator("#councilMeetingTabBook").click()
        selector = ".council-archive-name" if tool == "meeting" else stem + "Saved .council-saved-title"
        row = page.locator(selector).filter(has_text="독서 한마당")
        row.wait_for()
        assert row.inner_text().strip() == "독서 한마당 (2)"
        if tool != "meeting":
            assert page.locator(stem + "Notice").inner_text() == "내 기록에 저장했습니다 — 독서 한마당 (2)"
        saved, = [f for f in state["saves"] if f.get("doc_kind") == tool]
        assert saved["name"].endswith(".txt") and "겨울 독서 한마당" in saved["name"]
        if tool != "meeting":
            assert saved["name"].startswith(prefix)


def test_notes_can_name_a_record_no_longer_in_the_list(browser):
    old = _record("book", "archive", "활동집 - 지난 활동.txt")
    with _open(browser, 390, [old]) as (page, state):
        state["contents"]["archive"] = (
            "지난 활동\n\n성명과 횟수는 확인이 필요합니다.\n\n[확인할 곳]\n"
            "1장: 회의_겨울 행사 (2).txt — 참가자 수 확인\n"
            "근거 기록: 축사_개막식.txt, SNS_블로그_시민 축제_2026-12-05.txt"
        )
        _tool(page, "meeting")
        page.locator("#councilMeetingTabBook").click()
        page.locator(".council-book-open").click()
        page.locator("#councilBookNotes").wait_for()
        assert page.locator(".council-book-notes-list p").all_inner_texts() == [
            "1장: 겨울 행사 (2) — 참가자 수 확인", "근거 기록: 개막식, 시민 축제",
        ]
        assert not state["saves"]


def _marker(locator):
    return locator.evaluate("e => getComputedStyle(e, '::after').content.replaceAll('\\\"','')")


@pytest.mark.parametrize("tool", ["speech", "sns", "meeting"])
def test_keyboard_and_folds_follow_the_mobile_order(browser, tool):
    with _open(browser, 820) as (page, _):
        _tool(page, tool)
        form = page.locator(f"#council{tool.capitalize()}Form")
        toggle = form.locator(".council-pc-ref-toggle")
        ref = form.locator(".council-pc-ref-fieldset")
        generate = form.locator(".council-generate")
        field = form.locator('[name="title"]' if tool == "meeting" else '[name="event"]')
        field.fill("입력 내용 유지")
        for w in (1280, 620, 390, 360, 621, 820):
            _resize(page, w)
            assert field.input_value() == "입력 내용 유지"
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            if w > 620:
                assert toggle.is_visible() == (w <= 767)
                assert ref.bounding_box()["y"] < field.bounding_box()["y"]
                continue
            assert toggle.is_visible() and toggle.inner_text() == "PC 글 참고 열기"
            assert _marker(toggle) == "▼"
            earlier = form.locator('input:visible,select:visible,textarea:visible,summary:visible,.council-photos:visible')
            assert all(e.bounding_box()["y"] + e.bounding_box()["height"] <= toggle.bounding_box()["y"] for e in earlier.all())
            assert toggle.bounding_box()["y"] + toggle.bounding_box()["height"] <= generate.bounding_box()["y"]
            if tool == "speech":
                more = form.locator("summary")
                assert _fingerprint(more) == _fingerprint(toggle) and _marker(more) == "▼"
                more.click()
                assert _marker(more) == "▲"
                more.click()
            toggle.focus()
            page.keyboard.press("Tab")
            assert generate.evaluate("e => document.activeElement === e")
            page.keyboard.press("Shift+Tab")
            page.keyboard.press("Enter")
            assert toggle.inner_text() == "PC 글 참고 닫기" and _marker(toggle) == "▲"
            page.keyboard.press("Tab")
            link = ref.locator(".council-pc-ref-connect")
            assert link.evaluate("e => document.activeElement === e") and link.bounding_box()["height"] >= 44
            toggle.click()
            assert _marker(toggle) == "▼" and toggle.get_attribute("aria-expanded") == "false"


def _panel_metrics(box):
    return box.evaluate("""e => {
        const s=getComputedStyle(e), rect=e.getBoundingClientRect();
        const buttons=[...e.querySelectorAll('button')].map(b=> {
            const r=b.getBoundingClientRect();
            return [r.width,r.height,parseFloat(getComputedStyle(b).fontSize)];
        });
        const sample=document.createElement('span');
        sample.style.backgroundColor='var(--paper)';
        e.appendChild(sample);
        const paper=getComputedStyle(sample).backgroundColor;
        sample.remove();
        return {buttons,paper,bg:s.backgroundColor,inside:rect.x>=0 && rect.right<=innerWidth &&
            rect.y>=0 && rect.bottom<=innerHeight && e.scrollWidth<=e.clientWidth};
    }""")


@pytest.mark.parametrize("width", [360, 390, 820, 1280])
@pytest.mark.parametrize("style", STYLES)
def test_feedback_follows_theme_and_truncates_receipt(browser, width, style):
    with _open(browser, width, style=style) as (page, state):
        _tool(page, "speech")
        page.locator(".pf-cfb-open").click()
        panel = page.locator("form.pf-cfb-panel")
        area = panel.locator("textarea")
        area.fill("의견을 보냅니다.")
        form_info = _panel_metrics(panel)
        font = _fingerprint(area)[:2]
        input_font = _fingerprint(page.locator("#councilSpeechForm [name=event]"))[:2]
        panel.locator('[type="submit"]').click()
        toast = page.locator(".pf-cfb-toast")
        toast.wait_for()
        receipt = toast.locator(".pf-cfb-toast-receipt")
        assert state["feedback"].count("POST") == 1 and RECEIPT in receipt.text_content()
        assert font == input_font and font[1] == "16px"
        for data in [form_info, _panel_metrics(toast)]:
            assert data["inside"] and data["bg"] == data["paper"], data
            assert data["buttons"] and all(min(w, h) >= 44 and fs >= 16 for w, h, fs in data["buttons"]), data
        assert receipt.evaluate("""e => {
            const s=getComputedStyle(e);
            return e.scrollWidth > e.clientWidth && s.whiteSpace==='nowrap' &&
                s.textOverflow==='ellipsis' && s.overflowX==='hidden' &&
                e.offsetHeight <= Math.ceil(parseFloat(s.lineHeight)) && parseFloat(s.fontSize) < 14;
        }""")
        toast.locator("button").click()
        assert not toast.is_visible()

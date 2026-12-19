"""#9655 일정 카드: Table 요소가 일정·할 일 답을 그대로 그린다.

표 카드와 같은 방식으로 확인한다. 렌더러가 완료·날짜·시간·제목 열을 그리고,
시간이 없는 항목은 빈 칸으로 두며, HTML·링크·스크립트를 글자로만 보여 주는지,
표 카드의 행·칸 길이 상한을 넘으면 카드를 그리지 않는지, 모델 지시문의 일정
안내 예시가 실제로 그려지는지를 본다. 모델은 부르지 않는다.
"""
from __future__ import annotations

import http.server
import json
import threading
from pathlib import Path

import pytest

try:  # pragma: no cover - environment dependent
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - environment dependent
    sync_playwright = None

requires_browser = pytest.mark.skipif(
    sync_playwright is None, reason="playwright is not installed in this environment"
)

HERE = Path(__file__).resolve().parent
SITE = HERE.parent / "static"
WAIT_MS = 10000
COLUMNS = ["완료", "날짜", "시간", "제목"]


def schedule_surface(rows=None, columns=None):
    return [{
        "version": "1.0",
        "createSurface": {
            "surfaceId": "schedule_card",
            "catalogId": "padiem-chat-v1",
            "components": [
                {"id": "root", "component": "Card", "child": "box"},
                {"id": "box", "component": "Column", "children": ["schedule_table", "actions"]},
                {
                    "id": "schedule_table",
                    "component": "Table",
                    "columns": columns if columns is not None else COLUMNS,
                    "rows": rows if rows is not None else [
                        ["☑", "2026-12-14", "09:00", "자료 확인"],
                        ["☐", "2026-12-15", "", "회의 준비"],
                    ],
                },
                {"id": "actions", "component": "Row", "children": ["copy_button"], "justify": "end"},
                {"id": "copy_label", "component": "Text", "text": "복사"},
                {"id": "copy_button", "component": "Button", "child": "copy_label",
                 "action": {"functionCall": {"@call": "copyText", "args": {"target": "schedule_table"}}}},
            ],
            "dataModel": {},
        },
    }]


BLANK_PAGE = (
    '<!doctype html><html lang="ko"><head><meta charset="utf-8">'
    '<link rel="stylesheet" href="./a2ui-surface.css"></head>'
    '<body><div id="host"></div><script src="./a2ui-renderer.js"></script></body></html>'
)
DRAW = """([messages, strict]) => {
  const host = document.getElementById("host");
  host.replaceChildren();
  window.__copied = [];
  const result = PadiemA2ui.render(host, messages, {
    strict,
    copyText: (text) => { window.__copied.push(text); return true; },
  });
  return {
    ok: result.ok,
    surfaces: result.surfaces,
    errors: result.errors.map((item) => item.code),
    text: host.textContent,
    scheduleText: (host.querySelector(".a2ui-table") || {}).textContent || "",
    links: host.querySelectorAll("a").length,
    scripts: host.querySelectorAll("script").length,
  };
}"""


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(SITE), **kwargs)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def base():
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as web:
        threading.Thread(target=web.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{web.server_address[1]}"
        web.shutdown()


@pytest.fixture(scope="module")
def browser():
    if sync_playwright is None:
        pytest.skip("playwright is not installed in this environment")
    with sync_playwright() as pw:
        instance = pw.chromium.launch(headless=True)
        yield instance
        instance.close()


@pytest.fixture(autouse=True)
def _close_contexts_after_each_test(browser):
    yield
    for context in list(browser.contexts):
        context.close()


def _open(browser, base, width=1440, height=900):
    context = browser.new_context(viewport={"width": width, "height": height})
    context.set_default_timeout(WAIT_MS)
    context.route("**/a2ui-blank.html", lambda route: route.fulfill(
        status=200, content_type="text/html; charset=utf-8", body=BLANK_PAGE))
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.goto(f"{base}/a2ui-blank.html")
    page.wait_for_function("window.PadiemA2ui !== undefined")
    page.errors = errors
    return page


def _draw(page, messages, strict=False):
    return page.evaluate(DRAW, [messages, strict])


# ---- 렌더러: 일정 표 그리기 ---------------------------------------------------


@requires_browser
def test_schedule_draws_check_date_time_and_title(browser, base):
    page = _open(browser, base)
    result = _draw(page, schedule_surface())
    assert result["ok"] is True and result["errors"] == []
    assert result["surfaces"] == ["schedule_card"]
    for value in ("완료", "날짜", "시간", "제목", "☑", "2026-12-14", "09:00", "자료 확인", "☐", "2026-12-15", "회의 준비"):
        assert value in result["scheduleText"]
    assert page.locator("#host th").count() == 4
    assert page.locator("#host tbody tr").count() == 2
    assert page.locator("#host .rich-table-download").inner_text() == "CSV 다운로드"
    assert page.locator("#host .a2ui-button").inner_text() == "복사"
    assert page.errors == []


@requires_browser
def test_schedule_without_time_keeps_an_empty_time_cell(browser, base):
    page = _open(browser, base)
    assert _draw(page, schedule_surface())["ok"] is True
    assert page.locator("#host tbody tr").nth(1).locator("td").nth(2).inner_text() == ""


@requires_browser
def test_schedule_copy_button_copies_the_schedule_text(browser, base):
    page = _open(browser, base)
    _draw(page, schedule_surface())
    page.locator("#host .a2ui-button").click()
    page.wait_for_function("window.__copied.length === 1")
    copied = page.evaluate("window.__copied[0]")
    assert "완료 | 날짜 | 시간 | 제목" in copied
    assert "☑ | 2026-12-14 | 09:00 | 자료 확인" in copied
    assert "☐ | 2026-12-15 |  | 회의 준비" in copied


@requires_browser
def test_schedule_title_html_is_text_only(browser, base):
    messages = schedule_surface(rows=[["☐", "2026-12-15", "", "<b>회의</b><script>alert(1)</script>"]])
    page = _open(browser, base)
    result = _draw(page, messages, strict=True)
    assert result["ok"] is True
    assert result["links"] == 0 and result["scripts"] == 0
    assert "<b>회의</b>" in result["scheduleText"]
    assert "<script>" in result["scheduleText"]
    assert page.locator("#host b").count() == 0
    assert page.errors == []


# ---- 상한: 표 카드 값 그대로 ---------------------------------------------------


@requires_browser
@pytest.mark.parametrize("rows,code", [
    ([["☐", "2026-12-15", "", "항목"]] * 51, "TABLE_ROWS"),
    ([["☐", "2026-12-15", "", "x" * 2001]], "TABLE_CELL_TOO_LONG"),
    ([["☐", "2026-12-15", ""]], "TABLE_ROW_WIDTH"),
])
def test_schedule_reuses_the_table_limits(browser, base, rows, code):
    page = _open(browser, base)
    result = _draw(page, schedule_surface(rows=rows), strict=True)
    assert result["ok"] is False
    assert code in result["errors"]
    assert page.locator("#host .a2ui-table").count() == 0


@requires_browser
def test_schedule_at_the_table_row_limit_still_draws(browser, base):
    rows = [["☐", "2026-12-15", "", f"항목 {index}"] for index in range(50)]
    page = _open(browser, base)
    result = _draw(page, schedule_surface(rows=rows))
    assert result["ok"] is True and result["errors"] == []
    assert page.locator("#host tbody tr").count() == 50


@requires_browser
def test_schedule_bad_shape_draws_nothing(browser, base):
    messages = schedule_surface()
    table = messages[0]["createSurface"]["components"][2]
    del table["rows"]
    page = _open(browser, base)
    result = _draw(page, messages, strict=True)
    assert result["ok"] is False
    assert "TABLE_SHAPE" in result["errors"]
    assert page.locator("#host .a2ui-card").count() == 0


@requires_browser
@pytest.mark.parametrize("width", [1440, 390])
def test_schedule_card_fits_without_document_overflow(browser, base, width):
    page = _open(browser, base, width=width)
    assert _draw(page, schedule_surface())["ok"] is True
    box = page.locator("#host .a2ui-card").bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= width
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert page.errors == []


# ---- 모델 지시문: 일정 안내가 메일·표 안내와 함께 있다 --------------------------


def test_guide_includes_the_schedule_card_with_the_table_shape():
    from padiem_ai_core.dispatch_preinstruction import MAIL_CARD_GUIDE

    assert "일정·할 일 질문" in MAIL_CARD_GUIDE
    assert "일정 카드 안내" in MAIL_CARD_GUIDE
    assert "시간이 없는 항목의 시간 칸은 빈 문자열" in MAIL_CARD_GUIDE
    blocks = MAIL_CARD_GUIDE.split("```a2ui\n")[1:]
    assert len(blocks) == 4


def test_guide_schedule_example_parses():
    from padiem_ai_core.dispatch_preinstruction import MAIL_CARD_GUIDE

    block = MAIL_CARD_GUIDE.split("```a2ui\n")[3].rsplit("\n```", 1)[0]
    message = json.loads(block)
    surface = message["createSurface"]
    assert message["version"] == "1.0"
    by_id = {c["id"]: c for c in surface["components"]}
    assert by_id["schedule_table"]["component"] == "Table"
    assert by_id["schedule_table"]["columns"] == COLUMNS
    assert by_id["schedule_table"]["rows"][0][0] == "☑"
    assert by_id["schedule_table"]["rows"][1][2] == ""
    assert by_id["copy_button"]["action"]["functionCall"]["args"] == {"target": "schedule_table"}


@requires_browser
def test_guide_schedule_example_draws(browser, base):
    from padiem_ai_core.dispatch_preinstruction import MAIL_CARD_GUIDE

    block = MAIL_CARD_GUIDE.split("```a2ui\n")[3].rsplit("\n```", 1)[0]
    page = _open(browser, base)
    result = _draw(page, [json.loads(block)])
    assert result["ok"] is True and result["errors"] == []
    assert result["surfaces"] == ["schedule_card"]
    for value in ("☑", "2026-12-14", "09:00", "자료 확인", "☐", "회의 준비"):
        assert value in result["scheduleText"]
    assert page.errors == []

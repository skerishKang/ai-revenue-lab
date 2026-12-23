"""#9655 chart card: bar, line and pie drawn from the numbers the answer holds.

The drawing never loses, cuts or invents a number: long names and many items
get more room, a missing value stays empty, and data that cannot be drawn
honestly becomes a table or plain lines. Copy, CSV, TXT, a reopened answer and
read-aloud are checked on the shipped page. No model is called.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import sync_playwright  # noqa: E402

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from _support.boot_request_stub_261223 import CONVERSATION_ID  # noqa: E402
from _support.voice_answer_page_261223 import serve, voice_page  # noqa: E402

MONTHS = [f"{month}월" for month in range(1, 13)]
SALES = [1200, 1350, 1280, 1500, 1620, 1580, 1710, 1690, 1820, 1900, 2050, 2300]
COSTS = [900, 950, 940, 1010, 1100, 1080, 1150, 1170, 1210, 1260, 1330, 1450]


def chart_card(kind="line", names=None, series=None, **extra):
    names = ["1월", "2월", "3월"] if names is None else names
    series = [{"name": "매출", "values": [120, 150, 90]}] if series is None else series
    chart = {"id": "chart", "component": "Chart", "kind": kind, "title": "월별 매출",
             "unit": "만원", "categories": names, "series": series, **extra}
    return [{"version": "1.0", "createSurface": {
        "surfaceId": "chart_card", "catalogId": "padiem-chat-v1", "components": [
            {"id": "root", "component": "Card", "child": "box"},
            {"id": "box", "component": "Column", "children": ["chart", "actions"]},
            chart,
            {"id": "actions", "component": "Row", "children": ["copy_button"], "justify": "end"},
            {"id": "copy_label", "component": "Text", "text": "복사"},
            {"id": "copy_button", "component": "Button", "child": "copy_label",
             "action": {"functionCall": {"@call": "copyText", "args": {"target": "chart"}}}},
        ], "dataModel": {}}}]


def one(values, name="매출"):
    return [{"name": name, "values": values}]


def fenced(messages):
    return "정리했습니다.\n\n```a2ui\n" + json.dumps(messages, ensure_ascii=False) + "\n```"


@pytest.fixture(scope="module")
def site():
    with serve() as server:
        yield server


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        instance = pw.chromium.launch(headless=True)
        try:
            yield instance
        finally:
            instance.close()


def ask(chat, answer, number=1):
    chat.type_and_send("매출 추이를 그래프로")
    chat.wait_turn(number)
    chat.answer(answer)
    chat.page.wait_for_selector(".a2ui-surface")
    chat.page.wait_for_timeout(250)


# Every label is inside the drawing, no two labels touch and no line runs through one.
LAYOUT = """() => {
  const svg = document.querySelector(".a2ui-chart svg");
  if (!svg) return null;
  const frame = svg.getBoundingClientRect();
  const texts = Array.from(svg.querySelectorAll("text")).map((node) => ({ text: node.textContent, box: node.getBoundingClientRect() }));
  const outside = texts.filter(({ box }) => box.left < frame.left - 1 || box.right > frame.right + 1
    || box.top < frame.top - 1 || box.bottom > frame.bottom + 1).map((item) => item.text);
  const touching = [];
  texts.forEach((a, i) => texts.slice(i + 1).forEach((b) => {
    const wide = Math.min(a.box.right, b.box.right) - Math.max(a.box.left, b.box.left);
    const tall = Math.min(a.box.bottom, b.box.bottom) - Math.max(a.box.top, b.box.top);
    if (wide > 1 && tall > 4) touching.push(a.text + " / " + b.text);
  }));
  const crossed = new Set();
  svg.querySelectorAll("line, path[stroke-dasharray]").forEach((node) => {
    const length = node.getTotalLength();
    for (let at = 0; at <= length; at += 3) {
      const spot = node.getPointAtLength(at);
      const x = frame.left + spot.x, y = frame.top + spot.y;
      texts.filter(({ box }) => x > box.left + 1 && x < box.right - 1 && y > box.top + 4 && y < box.bottom - 4)
        .forEach((item) => crossed.add(item.text));
    }
  });
  return { outside, touching, crossed: Array.from(crossed), texts: texts.map((item) => item.text), markup: svg.outerHTML,
           label: svg.getAttribute("aria-label"), role: svg.getAttribute("role"),
           overflow: document.documentElement.scrollWidth > window.innerWidth };
}"""

# The right edge of the newest card, and whether the page itself stays inside the screen.
EDGE = """() => [Math.round(Array.from(document.querySelectorAll(".a2ui-surface")).at(-1).getBoundingClientRect().right),
  document.documentElement.scrollWidth <= window.innerWidth]"""

LONG = ["서울특별시 강남구 테헤란로 본점 온라인 및 오프라인 통합 판매 채널", "부산 해운대점",
        "Verylongsinglewordwithoutanyspaceinsideitatallreally"]
DRAWN = {
    "bar": chart_card("bar"),
    "line": chart_card("line"),
    "pie": chart_card("pie"),
    "bar-negative": chart_card("bar", series=one([120, -80, 40])),
    "line-negative": chart_card("line", series=one([-5, -80, 40])),
    "bar-zero": chart_card("bar", series=one([0, 0, 0])),
    "line-zero": chart_card("line", series=one([0, 0, 0])),
    "bar-huge": chart_card("bar", series=one([9.9e307, -9.9e307, 123456789012345])),
    "line-huge": chart_card("line", series=one(["98,765,432,109,876,543,210", 1, 2])),
    "bar-single": chart_card("bar", ["1월"], one([120])),
    "line-single": chart_card("line", ["1월"], one([120])),
    "pie-single": chart_card("pie", ["1월"], one([120])),
    "bar-long": chart_card("bar", LONG),
    "line-long": chart_card("line", LONG),
    "pie-long": chart_card("pie", LONG),
    "line-year": chart_card("line", MONTHS, one(SALES) + one(COSTS, "비용")),
    "bar-year": chart_card("bar", MONTHS, one(SALES) + one(COSTS, "비용")),
    "bar-many": chart_card("bar", [f"항목 {i}" for i in range(80)], one(list(range(80)))),
    "line-many": chart_card("line", [f"{i}일" for i in range(1, 61)], one(list(range(60)))),
    "pie-many": chart_card("pie", [f"항목 {i}" for i in range(1, 31)], one(list(range(1, 31)))),
    "line-series": chart_card("line", series=[{"name": f"지점 {i}", "values": [i, i * 2, i + 3]} for i in range(6)]),
    "bar-missing": chart_card("bar", series=one([120, None, 90])),
    "line-missing": chart_card("line", MONTHS[:5], one([120, None, 90, "", 70])),
}


@pytest.mark.parametrize("width", [1440, 390])
def test_every_drawable_chart_keeps_all_labels_readable(browser, site, width):
    problems = {}
    with voice_page(browser, site, width=width) as chat:
        for number, (name, card) in enumerate(DRAWN.items(), start=1):
            ask(chat, fenced(card), number)
            seen = chat.page.evaluate(LAYOUT.replace(
                'document.querySelector(".a2ui-chart svg")',
                'Array.from(document.querySelectorAll(".a2ui-chart svg")).at(-1)'))
            chart = card[0]["createSurface"]["components"][2]
            shown = "".join(seen["texts"]).replace(" ", "") if seen else ""
            missing = [item for item in chart["categories"] if item.replace(" ", "") not in shown]
            if not seen or seen["outside"] or seen["touching"] or seen["crossed"] or seen["overflow"] or missing or "NaN" in seen["markup"]:
                problems[name] = seen and {**seen, "markup": "NaN" in seen["markup"], "missing": missing}
        assert chat.page.evaluate("document.querySelectorAll('.a2ui-chart svg').length") == len(DRAWN)
    assert problems == {}


FALLBACK = {
    "not-a-number": (chart_card("bar", series=one([120, "미정", 90])), "숫자가 아닌 값이 있어", "미정"),
    "too-big": (chart_card("bar", series=one([120, "9" * 400, 90])), "숫자가 아닌 값이 있어", "9" * 400),
    "negative-pie": (chart_card("pie", series=one([120, -80, 90])), "원 그래프로 비율을", "-80"),
    "zero-pie": (chart_card("pie", series=one([0, 0, 0])), "원 그래프로 비율을", "0"),
    "missing-pie": (chart_card("pie", series=one([1, None, 3])), "원 그래프로 비율을", "3"),
    "two-series-pie": (chart_card("pie", series=one([1, 2, 3]) + one([4, 5, 6], "비용")), "원 그래프로 비율을", "비용"),
    "unknown-kind": (chart_card("radar"), "그릴 수 없는 그래프 종류", "150"),
    "too-few-values": (chart_card("bar", series=one([120, 150])), "항목 수와 값 수가 달라", "매출: 120 / 150"),
    "too-many-values": (chart_card("line", series=one([1, 2, 3, 4])), "항목 수와 값 수가 달라", "매출: 1 / 2 / 3 / 4"),
    "nothing": (chart_card("line", [], []), "그래프로 그릴 자료가 없습니다", ""),
    "all-missing": (chart_card("bar", series=one([None, None, None])), "그래프로 그릴 자료가 없습니다", ""),
    "wrong-shape": (chart_card("bar", "1월", "매출"), "그래프로 그릴 자료가 없습니다", ""),
}


@pytest.mark.parametrize("width", [1440, 390])
def test_data_that_cannot_be_drawn_is_shown_as_table_or_text(browser, site, width):
    with voice_page(browser, site, width=width) as chat:
        ask(chat, fenced(chart_card("bar")))
        drawn = chat.page.evaluate(EDGE)
        assert drawn[0] < width and drawn[1]
        for number, (name, (card, reason, value)) in enumerate(FALLBACK.items(), start=2):
            ask(chat, fenced(card), number)
            shown = chat.page.locator(".a2ui-chart").last
            assert shown.locator("svg").count() == 0, name
            text = shown.inner_text()
            assert reason in text and value in text, (name, text[:200])
            assert chat.page.locator(".rich-code-block").count() == 0, name
            assert chat.page.evaluate(EDGE) == drawn, f"{name} is wider than a drawn chart"


def test_model_text_is_never_markup_and_values_are_shown_as_received(browser, site):
    evil = "<img src=x onerror=window.__hit=1>"
    with voice_page(browser, site) as chat:
        ask(chat, fenced(chart_card("line", [evil, "2월"], [{"name": evil, "values": [1234567.5, "2,000"]}], title=evil)))
        assert chat.page.locator(".a2ui-chart img").count() == 0
        assert chat.page.evaluate("window.__hit") is None
        seen = chat.page.evaluate(LAYOUT)
        assert "1,234,567.5" in seen["texts"] and "2,000" in seen["texts"]
        assert seen["role"] == "img" and "선 그래프" in seen["label"] and "1,234,567.5" not in seen["label"]


def test_two_lines_differ_by_shape_and_dash_and_a_missing_value_breaks_the_line(browser, site):
    with voice_page(browser, site) as chat:
        ask(chat, fenced(chart_card("line", MONTHS[:4], one([1, None, 3, 4]) + one([4, 3, 2, 1], "비용"))))
        lines = chat.page.evaluate("""() => Array.from(document.querySelectorAll(".a2ui-chart svg path[stroke-dasharray]"))
          .map((node) => [node.getAttribute("stroke-dasharray"), node.getAttribute("d")])""")
        assert len({dash for dash, _path in lines}) == 2
        broken = [path for dash, path in lines if dash == "none"][-1]
        assert broken.count("M") == 2 and broken.count("L") == 1
        marks = chat.page.evaluate("""() => new Set(Array.from(document.querySelectorAll(".a2ui-chart svg path[transform]"))
          .map((node) => node.getAttribute("d"))).size""")
        assert marks == 2
        assert "값 없음" in chat.page.evaluate(LAYOUT)["texts"]


def test_the_open_table_fits_a_phone_screen(browser, site):
    with voice_page(browser, site, width=390) as chat:
        ask(chat, fenced(chart_card("line", MONTHS, one(SALES) + one(COSTS, "비용"))))
        closed = chat.page.evaluate(EDGE)
        chat.page.locator(".a2ui-chart summary").click()
        chat.page.wait_for_timeout(200)
        assert chat.page.locator(".a2ui-chart table").is_visible()
        assert chat.page.evaluate(EDGE) == closed


def test_the_numbers_open_as_a_table_and_copy_csv_and_txt_carry_them(browser, site):
    with voice_page(browser, site) as chat:
        ask(chat, fenced(chart_card("line", MONTHS, one(SALES) + one(COSTS, "비용"))))
        page = chat.page
        chart = page.locator(".a2ui-chart")
        assert not chart.locator("table").is_visible()
        chart.locator("summary").click()
        assert chart.locator("table").is_visible() and chart.locator("tbody tr").count() == 12
        page.evaluate("window.PadiemAnswerCopy = { copyText: (text) => { window.__copied = text; return true; } }")
        page.locator(".a2ui-surface .a2ui-row .a2ui-button").click()
        copied = page.evaluate("window.__copied")
        assert copied.splitlines()[:3] == ["월별 매출 (단위: 만원)", "항목 | 매출 | 비용", "1월 | 1,200 | 900"]
        with page.expect_download() as csv:
            chart.locator(".rich-table-download").click()
        assert '"12월","2,300","1,450"' in Path(csv.value.path()).read_text(encoding="utf-8-sig")
        raw = fenced(chart_card("line", MONTHS, one(SALES)))
        plain = page.evaluate("(raw) => window.PadiemA2ui.plainText(raw.split('```a2ui\\n')[1].split('\\n```')[0])", raw)
        assert "12월 | 2,300" in plain and "createSurface" not in plain
        page.locator(".answer-actions .answer-more").last.click()
        with page.expect_download() as txt:
            page.locator(".answer-actions .answer-download").last.click()
        text = Path(txt.value.path()).read_text(encoding="utf-8")
        assert "12월 | 2,300 | 1,450" in text and "createSurface" not in text


def test_a_reopened_conversation_draws_the_same_chart(browser, site):
    answer = fenced(chart_card("line", MONTHS, one(SALES)))
    stored = {"ok": True, "conversation": {"id": CONVERSATION_ID, "title": "저장된 대화", "project_id": None, "messages": [
        {"role": "user", "content": "매출 추이를 그래프로"}, {"role": "assistant", "content": answer}]}}
    with voice_page(browser, site) as chat:
        ask(chat, answer)
        first = chat.page.evaluate(LAYOUT)["texts"]
        chat.page.route(f"**/api/conversations/{CONVERSATION_ID}*", lambda route: route.fulfill(
            status=200, content_type="application/json", body=json.dumps(stored)))
        chat.page.evaluate("document.querySelector('.a2ui-surface').dataset.old = '1'")
        chat.page.get_by_text("저장된 대화", exact=True).first.click()
        chat.page.wait_for_selector(".a2ui-surface:not([data-old]) .a2ui-chart svg")
        chat.page.wait_for_timeout(250)
        assert chat.page.locator(".a2ui-chart").count() == 1
        assert chat.page.evaluate(LAYOUT)["texts"] == first


def test_read_aloud_skips_the_numbers_inside_the_chart(browser, site):
    with voice_page(browser, site) as chat:
        chat.choose("tts")
        ask(chat, fenced(chart_card("line", MONTHS, one(SALES))))
        spoken = " ".join(chat.spoken())
        assert "정리했습니다." in spoken
        assert "월별 매출" in spoken
        assert not any(value in spoken for value in ("1,200", "1200", "2,300", "12월"))


def test_a_half_received_card_is_never_drawn_broken(browser, site):
    answer = fenced(chart_card("line", MONTHS, one(SALES)))
    with voice_page(browser, site) as chat:
        chat.type_and_send("매출 추이를 그래프로")
        chat.wait_turn(1)
        chat.frame("meta", {"stream": True})
        for start in range(0, len(answer), 97):
            chat.stream(answer[start:start + 97])
            assert chat.page.locator(".a2ui-host, .a2ui-chart, .rich-code-block").count() == 0
        chat.done()
        chat.page.wait_for_selector(".a2ui-chart svg")


def test_the_numbers_stay_readable_when_the_drawing_file_does_not_load(browser, site):
    with voice_page(browser, site) as chat:
        chat.page.route("**/a2ui-chart.js", lambda route: route.abort())
        ask(chat, fenced(chart_card("line")))
        assert chat.page.locator(".a2ui-chart svg").count() == 0
        assert chat.page.locator(".a2ui-chart table").is_visible()


def test_english_screen_uses_english_words(browser, site):
    with voice_page(browser, site) as chat:
        chat.page.evaluate("document.documentElement.lang = 'en'")
        ask(chat, fenced(chart_card("bar", series=one([1, None, 3]))))
        text = chat.page.locator(".a2ui-chart").inner_text()
        assert "Show the numbers" in text and "(Unit: 만원)" in text
        assert "No value" in chat.page.evaluate(LAYOUT)["texts"]


CONTRAST = """() => {
  const canvas = document.createElement("canvas"); canvas.width = canvas.height = 1;
  const pen = canvas.getContext("2d", { willReadFrequently: true });
  const over = (layers) => { pen.clearRect(0, 0, 1, 1); layers.forEach((color) => { pen.fillStyle = color; pen.fillRect(0, 0, 1, 1); });
    return Array.from(pen.getImageData(0, 0, 1, 1).data); };
  const light = (rgb) => { const [r, g, b] = rgb.map((v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
  const ratio = (node, prop) => {
    const layers = [];
    for (let at = node.closest(".rich-table-block") || node; at; at = at.parentElement) layers.unshift(getComputedStyle(at).backgroundColor);
    layers.unshift(document.documentElement.dataset.theme === "light" ? "#fff" : "#000");
    const back = light(over(layers)), front = light(over(layers.concat(getComputedStyle(node)[prop])));
    return (Math.max(back, front) + 0.05) / (Math.min(back, front) + 0.05);
  };
  return { text: Math.min(...Array.from(document.querySelectorAll(".a2ui-chart svg text, .a2ui-chart summary, .a2ui-chart > p"))
             .map((node) => ratio(node, node.tagName === "text" ? "fill" : "color"))),
           line: ratio(document.querySelector(".a2ui-chart svg path[stroke-dasharray]"), "stroke") };
}"""


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_text_and_line_contrast(browser, site, theme):
    with voice_page(browser, site) as chat:
        chat.page.evaluate("(theme) => document.documentElement.setAttribute('data-theme', theme)", theme)
        ask(chat, fenced(chart_card("line")))
        ratio = chat.page.evaluate(CONTRAST)
        assert ratio["text"] >= 4.5 and ratio["line"] >= 3, ratio

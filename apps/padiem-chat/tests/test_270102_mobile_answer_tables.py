"""#270102 mobile answer-table readability: uniform word-boundary wrapping.

Every cell uses the same rule (keep-all + break-word + a max width), numbers
and dates stay on one line inside that width, Hangul wraps by word (never one
letter per line), a cell never exceeds the viewport, the page never scrolls
sideways, and only the table's own scroller scrolls horizontally.

Cases ①~⑤ are measured for markdown tables and A2UI table cards at 390px and
1280px on the shipped chat page. No model is called.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from _support.boot_request_stub_261223 import CONVERSATION_ID  # noqa: E402
from _support.voice_answer_page_261223 import serve, voice_page  # noqa: E402

SHOT_DIR = Path("E:/chat-qa/full-check-270101/shots")
PHASE = "after"

LONG_TEXT = (
    "기존 설비를 철거한 뒤 새 배관을 설치하고 연결부 누수 여부를 확인합니다. "
    "현장 통행을 막지 않도록 작업 구역을 나누고 완료 후 주변을 정리합니다."
)
LONG_URL = (
    "https://example.com/quotes/2027/01/very-long-path-segment-without-any-spaces-in-it"
    "?ref=answer-table&token=abcdef0123456789abcdef0123456789"
)

# name -> (columns, rows, tokens that must stay on one line)
CASES: dict[str, tuple[list[str], list[list[str]], set[str]]] = {
    "quote-five": (
        ["품목", "규격", "수량", "단가", "금액"],
        [["배관 자재", "SUS304 스테인리스 배관 25A", "20", "125,000", "1,250,000"]],
        {"20", "125,000", "1,250,000"},
    ),
    "long-first": (
        ["구분", "수량", "금액"],
        [[LONG_TEXT, "20", "1,250,000"]],
        {"20", "1,250,000"},
    ),
    "long-middle": (
        ["품목", "설명", "금액"],
        [["배관 자재", LONG_TEXT, "1,250,000"]],
        {"1,250,000"},
    ),
    "long-last": (
        ["품목", "금액", "비고"],
        [["배관 자재", "1,250,000", LONG_TEXT]],
        {"1,250,000"},
    ),
    "eight-columns": (
        ["번호", "품목", "규격", "수량", "단위", "단가", "금액", "비고"],
        [["1", "배관 자재", "SUS304 25A", "20", "개", "125,000", "1,250,000", "현장 납품"]],
        {"1", "20", "125,000", "1,250,000"},
    ),
    "long-url": (
        ["항목", "주소", "비고"],
        [["안내", LONG_URL, "현장 확인"]],
        set(),
    ),
    "money-date": (
        ["항목", "금액", "납기"],
        [["배관 자재", "1,250,000원", "2027-01-01"]],
        {"1,250,000원", "2027-01-01"},
    ),
}

NUMERIC_OR_DATE = re.compile(r"^(?:\d[\d,]*(?:원)?|\d{4}-\d{2}-\d{2})$")
HANGUL = re.compile(r"[가-힣]")


def markdown_table(columns: list[str], rows: list[list[str]]) -> str:
    lines = [
        "| " + " | ".join(columns) + " |",
        "|" + "|".join(["---"] * len(columns)) + "|",
    ]
    lines.extend("| " + " | ".join(row) + " |" for row in rows)
    return "\n".join(lines)


def a2ui_answer(columns: list[str], rows: list[list[str]]) -> str:
    messages = [{
        "version": "1.0",
        "createSurface": {
            "surfaceId": "mobile_table",
            "catalogId": "padiem-chat-v1",
            "components": [
                {"id": "root", "component": "Card", "child": "box"},
                {"id": "box", "component": "Column", "children": ["table", "actions"]},
                {"id": "table", "component": "Table", "columns": columns, "rows": rows},
                {"id": "actions", "component": "Row", "children": ["copy_button"], "justify": "end"},
                {"id": "copy_label", "component": "Text", "text": "복사"},
                {"id": "copy_button", "component": "Button", "child": "copy_label",
                 "action": {"functionCall": {"@call": "copyText", "args": {"target": "table"}}}},
            ],
            "dataModel": {},
        },
    }]
    return "A2UI로 표를 정리했습니다.\n\n```a2ui\n" + json.dumps(messages, ensure_ascii=False) + "\n```"


METRICS_JS = """selector => {
  const block = Array.from(document.querySelectorAll(selector)).at(-1);
  const table = block.querySelector('table');
  const scroller = block.querySelector('.rich-table-scroll, .a2ui-table-wrap');
  const conversation = document.querySelector('.conversation');
  const round = (value) => Math.round(value * 100) / 100;
  const lineRects = (cell) => {
    const range = document.createRange();
    range.selectNodeContents(cell);
    const rects = Array.from(range.getClientRects()).filter((r) => r.width > 0.5 && r.height > 0.5);
    const lines = new Map();
    for (const r of rects) {
      const key = Math.round(r.top);
      const prev = lines.get(key);
      if (!prev) lines.set(key, { left: r.left, right: r.right, width: r.width });
      else {
        prev.left = Math.min(prev.left, r.left);
        prev.right = Math.max(prev.right, r.right);
        prev.width = prev.right - prev.left;
      }
    }
    return Array.from(lines.values());
  };
  const cells = Array.from(block.querySelectorAll('th, td')).map((cell) => {
    const rect = cell.getBoundingClientRect();
    const style = getComputedStyle(cell);
    const text = cell.textContent.trim();
    const lines = lineRects(cell);
    return {
      text,
      width: round(rect.width),
      height: round(rect.height),
      fontSize: parseFloat(style.fontSize),
      whiteSpace: style.whiteSpace,
      wordBreak: style.wordBreak,
      overflowWrap: style.overflowWrap,
      lineCount: lines.length,
      minLineWidth: lines.length ? round(Math.min(...lines.map((l) => l.width))) : 0,
      maxLineWidth: lines.length ? round(Math.max(...lines.map((l) => l.width))) : 0,
    };
  });
  return {
    viewport: innerWidth,
    documentWidth: document.documentElement.scrollWidth,
    conversationClientWidth: conversation ? conversation.clientWidth : null,
    conversationScrollWidth: conversation ? conversation.scrollWidth : null,
    tableWidth: round(table.getBoundingClientRect().width),
    scrollClientWidth: scroller.clientWidth,
    scrollWidth: scroller.scrollWidth,
    overflowX: getComputedStyle(scroller).overflowX,
    cells,
  };
}"""


def _capture(chat, answer: str, name: str, kind: str, width: int) -> dict:
    chat.type_and_send("표를 읽어 주세요")
    chat.wait_turn(1)
    chat.answer(answer, conversation_id=CONVERSATION_ID)
    page = chat.page
    selector = ".a2ui-table-block" if kind == "a2ui" else ".rich-table-block"
    page.wait_for_function("s => document.querySelector(s) !== null", arg=selector, timeout=8000)
    block = page.locator(selector).last
    block.scroll_into_view_if_needed()
    metrics = page.evaluate(METRICS_JS, selector)
    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOT_DIR / f"{PHASE}-{kind}-{name}-{width}.png"), full_page=True)
    return metrics


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_mobile_and_desktop_answer_tables_wrap_by_word_and_keep_numbers_whole():
    results: dict[str, dict[str, dict]] = {}
    with serve() as site, sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            for kind in ("markdown", "a2ui"):
                for name, (columns, rows, _tokens) in CASES.items():
                    answer = (a2ui_answer(columns, rows) if kind == "a2ui"
                              else markdown_table(columns, rows))
                    for width, height in ((390, 844), (1280, 900)):
                        with voice_page(browser, site, width=width, height=height) as chat:
                            results[f"{kind}:{name}:{width}"] = _capture(
                                chat, answer, name, kind, width)
        finally:
            browser.close()
    print("TABLE_METRICS", json.dumps(results, ensure_ascii=False))
    for key, m in results.items():
        kind, name, width_text = key.split(":")
        width = int(width_text)
        tokens = CASES[name][2]
        cells = m["cells"]
        texts = {c["text"] for c in cells}
        assert tokens <= texts, f"{key}: missing tokens {tokens - texts}"
        # Page width and scroll boundary: the page never widens past its viewport.
        assert m["documentWidth"] <= width, f"{key}: documentWidth {m['documentWidth']}"
        assert m["conversationScrollWidth"] <= m["conversationClientWidth"] + 1, (
            f"{key}: conversation scrolls sideways "
            f"{m['conversationScrollWidth']} > {m['conversationClientWidth']}")
        # Only the table's own scroller scrolls when the table is wider than its box.
        if m["tableWidth"] > m["scrollClientWidth"] + 2:
            assert m["scrollWidth"] > m["scrollClientWidth"], f"{key}: scroller does not scroll"
            assert m["overflowX"] in ("auto", "scroll"), f"{key}: overflowX {m['overflowX']}"
        # No cell is wider than the viewport.
        widest = max(c["width"] for c in cells)
        assert widest <= width, f"{key}: cell width {widest} > {width}"
        for cell in cells:
            text = cell["text"]
            if NUMERIC_OR_DATE.match(text):
                assert cell["lineCount"] == 1, f"{key}: number/date wrapped: {cell}"
            if len(text) >= 8 and HANGUL.search(text):
                per_line = len(text) / max(cell["lineCount"], 1)
                assert per_line >= 3, (
                    f"{key}: Hangul stacked one letter per line: {cell['lineCount']} lines "
                    f"for {len(text)} chars in {text!r}")
        if name == "long-url":
            url_cells = [c for c in cells if c["text"].startswith("https://")]
            assert url_cells, f"{key}: URL cell missing"
            assert url_cells[0]["lineCount"] >= 2, f"{key}: URL did not wrap"
            assert url_cells[0]["width"] <= width

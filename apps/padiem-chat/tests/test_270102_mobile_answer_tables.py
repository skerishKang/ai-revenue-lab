"""Mobile answer-table wrapping and horizontal-scroll regression coverage."""
from __future__ import annotations

import json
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

QUOTE = (
    "| 품목 | 규격 | 수량 | 단가 | 금액 |\n|---|---|---:|---:|---:|\n"
    "| 배관 자재 | SUS304 스테인리스 배관 25A | 20 | 125,000 | 1,250,000 |"
)
LONG_DESCRIPTION = (
    "| 구분 | 설명 | 비고 |\n|---|---|---|\n"
    "| 공사 범위 | 기존 설비를 철거한 뒤 새 배관을 설치하고 연결부 누수 여부를 확인합니다. "
    "현장 통행을 막지 않도록 작업 구역을 나누고, 완료 후 주변을 정리합니다. | "
    "자재 반입 시간과 작업 위치는 담당자와 사전에 확인해 주세요. |"
)
EIGHT_COLUMNS = (
    "| 번호 | 품목 | 규격 | 수량 | 단위 | 단가 | 금액 | 비고 |\n"
    "|---:|---|---|---:|---|---:|---:|---|\n"
    "| 1 | 배관 자재 | SUS304 25A | 20 | 개 | 125,000 | 1,250,000 | 현장 납품 |"
)
A2UI_MESSAGES = [{
    "version": "1.0",
    "createSurface": {
        "surfaceId": "mobile_table",
        "catalogId": "padiem-chat-v1",
        "components": [
            {"id": "root", "component": "Card", "child": "box"},
            {"id": "box", "component": "Column", "children": ["table", "actions"]},
            {"id": "table", "component": "Table",
             "columns": ["품목", "규격", "수량", "단가", "금액"],
             "rows": [["배관 자재", "SUS304 스테인리스 배관 25A", "20", "125,000", "1,250,000"]]},
            {"id": "actions", "component": "Row", "children": ["copy_button"], "justify": "end"},
            {"id": "copy_label", "component": "Text", "text": "복사"},
            {"id": "copy_button", "component": "Button", "child": "copy_label",
             "action": {"functionCall": {"@call": "copyText", "args": {"target": "table"}}}},
        ],
        "dataModel": {},
    },
}]
A2UI_ANSWER = "A2UI로 표를 정리했습니다.\n\n```a2ui\n" + json.dumps(A2UI_MESSAGES, ensure_ascii=False) + "\n```"


def _capture(chat, answer: str, name: str, *, width: int = 390) -> dict:
    chat.type_and_send("표를 읽어 주세요")
    chat.wait_turn(1)
    chat.answer(answer, conversation_id=CONVERSATION_ID)
    page = chat.page
    page.wait_for_function(
        "document.querySelector('.rich-table-block, .a2ui-table-block') !== null",
        timeout=8000,
    )
    selector = ".rich-table-block, .a2ui-table-block"
    table = page.locator(selector).last
    table.scroll_into_view_if_needed()
    metrics = table.evaluate("""block => {
      const table = block.querySelector('table');
      const scroller = block.querySelector('.rich-table-scroll, .a2ui-table-wrap');
      const numeric = block.querySelector('tbody tr:first-child td:nth-child(5)');
      const price = block.querySelector('tbody tr:first-child td:nth-child(4)');
      const nr = numeric?.getBoundingClientRect();
      const style = numeric ? getComputedStyle(numeric) : null;
      return {
        viewport: innerWidth,
        documentWidth: document.documentElement.scrollWidth,
        tableWidth: table?.getBoundingClientRect().width,
        scrollClientWidth: scroller?.clientWidth,
        scrollWidth: scroller?.scrollWidth,
        overflowX: scroller ? getComputedStyle(scroller).overflowX : null,
        numericText: numeric?.textContent.trim(),
        numericHeight: nr?.height,
        priceHeight: price?.getBoundingClientRect().height,
        numericLines: (() => {
          if (!numeric) return null;
          const range = document.createRange();
          range.selectNodeContents(numeric);
          return range.getClientRects().length;
        })(),
        numericLineHeight: style?.lineHeight,
        numericWhiteSpace: style?.whiteSpace,
        numericWordBreak: style?.wordBreak,
        headers: Array.from(block.querySelectorAll('th')).map(x => x.textContent.trim()),
      };
    }""")
    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOT_DIR / f"{PHASE}-{name}-{width}.png"), full_page=True)
    return metrics


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_capture_quote_long_description_eight_column_and_a2ui_tables():
    with serve() as site, sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        before = {}
        for name, answer in (
            ("quote-five", QUOTE),
            ("long-description", LONG_DESCRIPTION),
            ("eight-columns", EIGHT_COLUMNS),
            ("a2ui-quote", A2UI_ANSWER),
        ):
            with voice_page(browser, site, width=390, height=844) as chat:
                before[name] = _capture(chat, answer, name)
        with voice_page(browser, site, width=1280, height=900) as chat:
            desktop = _capture(chat, QUOTE, "quote-five", width=1280)
        browser.close()
    print("TABLE_BASELINE_390", json.dumps(before, ensure_ascii=False))
    print("TABLE_BASELINE_1280", json.dumps(desktop, ensure_ascii=False))
    assert all(row["documentWidth"] <= 390 for row in before.values())
    assert desktop["documentWidth"] <= 1280
    # Numbers and amounts stay on one line: one text rect per numeric cell.
    assert before["quote-five"]["numericLines"] == 1, before["quote-five"]
    assert before["eight-columns"]["numericLines"] == 1, before["eight-columns"]
    assert before["a2ui-quote"]["numericLines"] == 1, before["a2ui-quote"]
    # Wide tables scroll inside their own scroller, never the page.
    assert before["quote-five"]["scrollWidth"] > before["quote-five"]["scrollClientWidth"]
    assert before["a2ui-quote"]["scrollWidth"] > before["a2ui-quote"]["scrollClientWidth"]
    # A long description column wraps instead of stretching the table forever.
    assert before["long-description"]["tableWidth"] <= 800, before["long-description"]

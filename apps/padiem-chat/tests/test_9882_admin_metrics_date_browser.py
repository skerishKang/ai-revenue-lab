"""#9882 지표 일별 표 날짜 칸 한 줄 고정 + 사용 일지 표 불변.

보이는 날짜는 "MM-DD"만 두고 전체 날짜는 time의 datetime·title과 행의
data-day에 남긴다. 날짜는 390·900·1440 모두 한 줄이고 칸 밖으로 넘치거나
옆 칸과 겹치지 않으며 문서가 가로로 넘치지 않는다. 390에서는 휴대폰 표
규칙(줄인 표·누르면 카드, 카드에는 전체 날짜)이 main과 같고, 운영센터
사용 일지 표도 공유 규칙 그대로다. 인라인 최소폭은 쓰지 않는다.
"""

from __future__ import annotations

import http.server
import json
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

STATIC = Path(__file__).resolve().parents[1] / "static"
WIDTHS = (1440, 900, 390)

SESSION = {"ok": True, "authenticated": True, "role": "SUPER_ADMIN",
           "capabilities": {"admin_hub": True, "central_model_admin": True,
                            "chat_admin": True, "claw_admin": True}}
JOURNAL = {
    "ok": True, "scores": [],
    "journal": {"rounds": 18, "return_avg": 3.5, "pretty_avg": 4.0, "personas": [
        {"persona": "김민수 운영자님께서 직접 입력하신 긴 이름의 고객입니다",
         "source": "ai", "rounds": 12, "latest_score": 4, "latest_on": "2026-12-01",
         "entries": [{"round": 1, "at": "2026-11-01", "score": 3},
                     {"round": 2, "at": "2026-12-01", "score": 4}]},
    ]},
}


def _day(offset: int) -> str:
    today = datetime.now(timezone.utc).astimezone(timezone(timedelta(hours=9))).date()
    return (today + timedelta(days=offset)).isoformat()


def _payload() -> dict:
    days = []
    for offset in range(-13, 1):
        days.append({
            "day": _day(offset),
            "signups_new": 1, "signups_total": 100, "active_users": 5,
            "ai_calls_ok": 10, "ai_calls_failed": 2,
            "errors": {},
            "features": {"web_search_ok": 0, "util_speech": 0},
        })
    return {
        "ok": True, "days_count": 14, "generated_day": _day(0),
        "available_from": {},
        "summary": {"today": {}, "last_7d": {}},
        "days": days, "top_errors": [],
    }


class _Server:
    def __init__(self):
        class Handler(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, directory=str(STATIC), **kwargs)

            def log_message(self, *args):
                pass

        self.web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.web.serve_forever, daemon=True).start()

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.web.server_address[1]}"

    def shutdown(self):
        self.web.shutdown()
        self.web.server_close()


def _stub(page):
    def fulfill(route, body):
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps(body, ensure_ascii=False))

    def handler(route):
        path = route.request.url.split("?")[0].split("#")[0]
        if path.endswith("/api/admin/session"):
            return fulfill(route, SESSION)
        if path.endswith("/api/admin/metrics"):
            return fulfill(route, _payload())
        if path.endswith("/api/admin/round-scores"):
            return fulfill(route, JOURNAL)
        if "/api/" in path:
            return fulfill(route, {"ok": True, "feedback": [], "audit": [],
                                    "members": [], "devices": []})
        return route.continue_()

    page.route(re.compile(r".*/api/.*$"), handler)


DATE_CELL_JS = r"""
(td) => {
  const time = td.querySelector('time');
  const el = time || td;
  const range = document.createRange();
  range.selectNodeContents(el);
  const rects = range.getClientRects();
  const cs = getComputedStyle(el);
  return {
    text: (td.textContent || '').trim(),
    datetime: time ? time.getAttribute('datetime') : null,
    title: time ? time.title : null,
    whiteSpace: cs.whiteSpace,
    rects: rects.length,
    rectHeight: rects.length ? rects[0].height : 0,
    spill: rects.length ? rects[0].right - td.getBoundingClientRect().right : 0,
    tableStyle: document.querySelector('#metricsTable').getAttribute('style'),
    tableLayout: getComputedStyle(document.querySelector('#metricsTable')).tableLayout,
  };
}
"""

TD_STYLE_JS = r"""
(el) => {
  const cs = getComputedStyle(el);
  return {whiteSpace: cs.whiteSpace, overflowWrap: cs.overflowWrap};
}
"""


@pytest.mark.skipif(sync_playwright is None, reason="playwright not installed")
def test_metrics_date_cell_one_line_and_journal_unchanged():
    server = _Server()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            for width in WIDTHS:
                ctx = browser.new_context(
                    viewport={"width": width, "height": 900},
                    locale="ko-KR", reduced_motion="reduce")
                page = ctx.new_page()
                errors = []
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                _stub(page)
                page.goto(f"{server.base}/admin-metrics.html",
                          wait_until="domcontentloaded")
                page.locator("#metricsBody tr[data-day]").first.wait_for(
                    state="visible", timeout=15000)
                cell = page.locator("#metricsBody tr[data-day] td").first
                got = page.evaluate(DATE_CELL_JS, cell.element_handle())
                assert got["text"] == _day(-13)[5:], (width, got)
                assert got["datetime"] == _day(-13), (width, got)
                assert got["title"] == _day(-13), (width, got)
                assert got["whiteSpace"] == "nowrap", (width, got)
                assert got["rects"] == 1, (width, got)
                assert got["rectHeight"] < 40, (width, got)
                assert got["spill"] <= 0, (width, got)
                assert got["tableStyle"] is None, (width, got)
                assert page.evaluate(
                    "document.documentElement.scrollWidth") <= width, width
                if width == 390:
                    # 휴대폰 표는 main과 같게: 줄인 표 + 누르면 카드, 카드에는 전체 날짜.
                    assert got["tableLayout"] == "fixed", (width, got)
                    opt = page.locator(
                        "#metricsBody tr[data-day] td.col-opt").first
                    assert opt.evaluate(
                        "e => getComputedStyle(e).display") == "none", width
                    page.locator("#metricsBody tr[data-day]").first.click()
                    page.wait_for_selector(
                        ".ops-table-sheet:not([hidden])", timeout=10000)
                    sheet_title = page.locator(".ops-table-sheet-title").inner_text()
                    assert sheet_title.strip() == _day(-13), sheet_title
                    assert _day(-13) in page.locator(".ops-table-sheet").inner_text()
                assert errors == [], errors
                ctx.close()

            for width in (1440, 900):
                ctx = browser.new_context(
                    viewport={"width": width, "height": 950},
                    locale="ko-KR", reduced_motion="reduce")
                page = ctx.new_page()
                errors = []
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                _stub(page)
                page.goto(f"{server.base}/admin.html#ops-journal",
                          wait_until="domcontentloaded", timeout=30000)
                page.wait_for_selector("#opsJournalBody tr", timeout=15000)
                assert page.evaluate(
                    "document.documentElement.scrollWidth") <= width, width
                first_td = page.locator("#opsJournalBody tr").first.locator("td").first
                style = page.evaluate(TD_STYLE_JS, first_td.element_handle())
                assert style["whiteSpace"] == "normal", (width, style)
                assert style["overflowWrap"] == "anywhere", (width, style)
                assert errors == [], errors
                ctx.close()
            browser.close()
    finally:
        server.shutdown()

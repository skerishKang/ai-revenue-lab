"""#9679 지표 페이지: 다섯 테마·1440/390에서 표와 요약이 맞게 그려진다.

가짜 지표 응답으로 실제 브라우저에서 다음을 고정한다.
* 오늘·7일 요약 칩에 오늘/7일 수치가 실린다.
* 기록이 없는 칸은 0이 아니라 "기록 없음"으로 보인다.
* 표 글자와 요약 글자의 대비가 모든 테마에서 4.5 이상이다.
* 390에서는 핵심 열만 보이고 행을 누르면 카드가 열리며,
  1440에서는 전체 열이 보인다.
* METRICS_CAPTURE_DIR이 있으면 테마×폭 캡처를 그 폴더에 남긴다.
"""

from __future__ import annotations

import http.server
import json
import os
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
THEMES = ("light", "dark", "cinematic", "padiem-home", "padiem-glass")
WIDTHS = (1440, 390)


def _day(offset: int) -> str:
    today = datetime.now(timezone.utc).astimezone(timezone(timedelta(hours=9))).date()
    return (today + timedelta(days=offset)).isoformat()


def _payload() -> dict:
    days = []
    for offset in range(-13, 1):
        day = _day(offset)
        row = {
            "day": day,
            "signups_new": 1 if offset in (-3, -1, 0) else 0,
            "signups_total": 100 + (offset + 14),
            "active_users": None if offset < -3 else 5 + (offset + 3),
            "ai_calls_ok": None if offset < -3 else 10,
            "ai_calls_failed": None if offset < -1 else 2,
            "errors": {
                "error_model_stall": None if offset < -1 else 1,
                "error_provider_failure": None,
                "error_http_4xx": None,
                "error_http_5xx": 0 if offset >= 0 else None,
            },
            "features": {
                "web_search_ok": 0 if offset >= -3 else None,
                "web_search_failed": 0 if offset >= -1 else None,
                "web_search_zero": None,
                "auto_continuation": 3 if offset == -1 else 0,
                "claw_run": None,
                "util_speech": 0,
                "util_sns": 0,
                "util_meeting": 0,
                "util_pdfmd": 2 if offset == 0 else None,
                "util_quote": 0,
                "util_excel": 0,
                "pc_no_response": None,
            },
        }
        days.append(row)
    return {
        "ok": True,
        "days": 14,
        "days_count": 14,
        "generated_day": _day(0),
        "available_from": {"features": {}, "ai_calls": _day(-3)},
        "summary": {
            "today": {"signups_new": 1, "signups_total": 114,
                      "active_users": 8, "ai_calls_ok": 10, "ai_calls_failed": 2},
            "last_7d": {"signups_new": 3, "signups_total": 114,
                        "active_users": 8, "ai_calls_ok": 70, "ai_calls_failed": 14},
        },
        "days": days,
        "top_errors": [{"code": "error_model_stall", "count": 1}],
    }


SESSION = {"ok": True, "authenticated": True, "role": "SUPER_ADMIN",
           "capabilities": {"admin_hub": True, "central_model_admin": True,
                            "chat_admin": True, "claw_admin": True}}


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


def _stub(page):
    def fulfill(route, body):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

    def handler(route):
        path = route.request.url.split("?")[0].split("#")[0]
        if path.endswith("/api/admin/session"):
            return fulfill(route, SESSION)
        if path.endswith("/api/admin/metrics"):
            return fulfill(route, _payload())
        if "/api/" in path:
            return fulfill(route, {"ok": True})
        return route.continue_()

    page.route(re.compile(r".*/api/.*$"), handler)


PARSE_JS = r"""
(sel) => {
  const el = document.querySelector(sel);
  if (!el) return null;
  const cs = getComputedStyle(el);
  const parse = (s) => {
    const m = String(s).match(/rgba?\(([^)]+)\)/);
    if (!m) return null;
    const p = m[1].split(',').map((x) => parseFloat(x));
    return {r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1};
  };
  const layers = [];
  let node = el;
  while (node && node !== document.body) {
    const bg = parse(getComputedStyle(node).backgroundColor);
    if (bg && bg.a > 0) layers.push(bg);
    if (bg && bg.a >= 1) break;
    node = node.parentElement;
  }
  if (node === document.body) {
    const bg = parse(getComputedStyle(document.body).backgroundColor);
    if (bg) layers.push(bg);
  }
  let acc = {r: 255, g: 255, b: 255};
  for (let i = layers.length - 1; i >= 0; i--) {
    const c = layers[i];
    acc = {r: c.r * c.a + acc.r * (1 - c.a), g: c.g * c.a + acc.g * (1 - c.a),
           b: c.b * c.a + acc.b * (1 - c.a)};
  }
  const lum = (c) => {
    const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
    return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b);
  };
  const fg = parse(cs.color), l1 = lum(fg), l2 = lum(acc);
  const contrast = Math.round(((Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05)) * 100) / 100;
  return {contrast, text: (el.textContent || '').trim()};
}
"""


@pytest.mark.skipif(sync_playwright is None, reason="playwright not installed")
def test_metrics_page_themes_widths_and_mobile_card():
    server = _Server()
    capture_dir = os.environ.get("METRICS_CAPTURE_DIR")
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            for theme in THEMES:
                for width in WIDTHS:
                    ctx = browser.new_context(
                        viewport={"width": width, "height": 900},
                        locale="ko-KR", reduced_motion="reduce")
                    page = ctx.new_page()
                    _stub(page)
                    page.goto(f"{server.base}/admin-metrics.html?theme={theme}",
                              wait_until="domcontentloaded")
                    page.locator("#metricsBody tr[data-day]").first.wait_for(
                        state="visible", timeout=15000)

                    summary_text = page.locator("#metricsSummary").inner_text()
                    assert "오늘 신규 가입" in summary_text
                    assert "7일 AI 성공" in summary_text

                    last_row = page.locator("#metricsBody tr[data-day]").last
                    # 보이는 날짜는 MM-DD(#9882), 전체 날짜는 행 값에 남는다.
                    assert _day(0)[5:] in last_row.inner_text()
                    assert last_row.evaluate("e => e.dataset.day") == _day(0)
                    first_row_text = page.locator("#metricsBody tr[data-day]").first.inner_text()
                    assert "기록 없음" in first_row_text

                    for label, selector in [
                        ("head", "#metricsTable thead th"),
                        ("date", "#metricsBody tr[data-day] td:first-child"),
                        ("chip", "#metricsSummary .ops-metric-value"),
                        ("chipLabel", "#metricsSummary .ops-metric-label"),
                    ]:
                        got = page.evaluate(PARSE_JS, selector)
                        assert got is not None, (theme, width, label)
                        assert got["contrast"] >= 4.5, (theme, width, label, got)

                    if capture_dir:
                        out = Path(capture_dir)
                        out.mkdir(parents=True, exist_ok=True)
                        page.screenshot(
                            path=str(out / f"metrics-{theme}-{width}.png"), full_page=True)

                    if width == 390:
                        last_row.scroll_into_view_if_needed()
                        last_row.click()
                        sheet = page.locator(".ops-table-sheet")
                        sheet.wait_for(state="visible", timeout=15000)
                        sheet_text = sheet.inner_text()
                        assert "검색 성공" in sheet_text
                        assert "PDF" in sheet_text
                    else:
                        opt_head = page.locator("#metricsTable thead th.col-opt").first
                        assert opt_head.is_visible()

                    ctx.close()
            browser.close()
    finally:
        server.shutdown()

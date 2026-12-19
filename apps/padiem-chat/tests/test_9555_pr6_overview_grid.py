"""#9555 PR-6 (#9494 댓글 8·9) — 개요 바로가기 격자와 세션 권한 칸 계약.

브라우저 DOM 실측으로만 확인한다(원문 문자열 단언을 늘리지 않는다).
- 1440에서 바로가기 카드 한 줄에 3장, 같은 줄 카드 높이가 같다.
- 카드를 5·6장으로 늘려도 열 수는 3개로 유지되고 줄 끝이 맞는다(최소 폭 기준).
- 세션 권한 칸은 모든 줄 높이가 같고, 긴 라벨은 보조 글로 나뉜다.
- 라벨은 공통 틀 본문 글꼴(15px), 보조 글·값은 13px다.
- 390에서 가로 넘침이 없다.
"""
from __future__ import annotations

from pathlib import Path

_STATIC = Path(__file__).resolve().parents[1] / "static"
SESSION = {
    "authenticated": True, "role": "SUPER_ADMIN",
    "capabilities": {"admin_hub": True, "role_management": True, "chat_admin": True,
                     "claw_admin": True, "central_model_admin": True,
                     "b66_platform_admin": True, "b66_customer_admin": True},
}
MEASURE_JS = """() => {
  const box = (el) => {
    const b = el.getBoundingClientRect();
    return {x: b.x, y: b.y, w: b.width, h: b.height, right: b.right};
  };
  const grid = document.querySelector(".hub-grid");
  const cards = [...grid.querySelectorAll(".hub-card")].map((el) => ({
    ...box(el), title: el.querySelector("strong").textContent,
  }));
  const rows = [...document.querySelectorAll(".capability-row")].map((el) => {
    const label = el.querySelector(".capability-label");
    const sub = el.querySelector(".capability-sub");
    return {
      ...box(el),
      key: el.dataset.capability,
      main: label.childNodes[0].textContent.trim(),
      sub: sub ? sub.textContent.trim() : null,
      labelFs: getComputedStyle(label).fontSize,
      subFs: sub ? getComputedStyle(sub).fontSize : null,
      valueFs: getComputedStyle(el.querySelector(".capability-value")).fontSize,
    };
  });
  return {
    grid: box(grid), cards, rows,
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  };
}"""
# 카드 모의 추가: 첫 카드를 복제해 5장·6장으로 만든다(북AI 카드 추가 상황 모사).
ADD_CARDS_JS = """(count) => {
  const grid = document.querySelector(".hub-grid");
  const first = grid.querySelector(".hub-card");
  while (grid.querySelectorAll(".hub-card").length < count) {
    grid.append(first.cloneNode(true));
  }
}"""


def _open_hub(browser, port, width):
    import json as _json

    page = browser.new_page(viewport={"width": width, "height": 1100})
    page.route(
        "**/api/admin/**",
        lambda route: route.fulfill(
            status=200, content_type="application/json", body='{"ok":true}'),
    )
    page.route(
        "**/api/admin/session",
        lambda route: route.fulfill(
            status=200, content_type="application/json",
            body=_json.dumps(SESSION)),
    )
    page.goto(f"http://127.0.0.1:{port}/admin.html", wait_until="networkidle")
    page.wait_for_selector(".hub-card", timeout=8000)
    page.wait_for_selector(".capability-row", timeout=8000)
    page.evaluate("() => document.fonts.ready.then(() => true)")
    return page


def test_overview_grid_three_per_row_and_even_rows_at_1440():
    import functools
    import http.server
    import threading

    import pytest as _pytest

    _pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright

    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(_STATIC))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = _open_hub(browser, port, 1440)
            seen = page.evaluate(MEASURE_JS)
            # 한 줄 3장: 첫 줄 y가 같은 카드가 3장이다.
            first_y = seen["cards"][0]["y"]
            first_row = [c for c in seen["cards"] if c["y"] == first_y]
            assert len(first_row) == 3, seen["cards"]
            # 같은 줄 카드 높이는 모두 같다.
            assert len({round(c["h"]) for c in first_row}) == 1, first_row
            # 줄 끝 정렬: 첫 줄 마지막 카드 오른쪽 끝이 격자 오른쪽 끝과 맞는다.
            assert abs(first_row[-1]["right"] - seen["grid"]["right"]) <= 1, seen["grid"]
            # 5장·6장 모의: 열 수는 3개로 유지되고 카드 위치·줄 끝이 흔들리지 않는다.
            col_rights = sorted(c["right"] for c in first_row)
            for count in (5, 6):
                page.evaluate(ADD_CARDS_JS, count)
                grown = page.evaluate(MEASURE_JS)
                xs = {round(c["x"]) for c in grown["cards"]}
                assert len(xs) == 3, (count, xs)
                ys = sorted({round(c["y"]) for c in grown["cards"]})
                for y in ys:
                    row = sorted((c for c in grown["cards"] if round(c["y"]) == y), key=lambda c: c["x"])
                    assert len({round(c["h"]) for c in row}) == 1, (count, row)
                    for idx, card in enumerate(row):
                        assert abs(card["right"] - col_rights[idx]) <= 1, (count, card)
                    if len(row) == 3:
                        assert abs(row[-1]["right"] - grown["grid"]["right"]) <= 1, (count, row)
            # 세션 권한 칸: 모든 줄 높이가 같고 긴 라벨은 보조 글로 나뉜다.
            heights = {round(r["h"]) for r in seen["rows"]}
            assert len(heights) == 1, seen["rows"]
            by_key = {r["key"]: r for r in seen["rows"]}
            assert by_key["role_management"]["main"] == "관리자 역할 지정·해제"
            assert by_key["role_management"]["sub"] == "SUPER_ADMIN 전용"
            assert by_key["b66_customer_admin"]["main"] == "B66 고객 데이터"
            assert by_key["b66_customer_admin"]["sub"] == "회원·문의"
            for row in seen["rows"]:
                assert row["labelFs"] == "15px", row
                assert row["valueFs"] == "13px", row
                if row["sub"] is not None:
                    assert row["subFs"] == "13px", row
            page.close()
            # 390: 가로 넘침 없음.
            mobile = _open_hub(browser, port, 390)
            seen390 = mobile.evaluate(MEASURE_JS)
            assert seen390["overflow"] <= 0, seen390["overflow"]
            mobile.close()
            browser.close()
    finally:
        server.shutdown()

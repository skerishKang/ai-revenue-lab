"""#9555 PR1 — 관리자 공통 틀 계약.

1. 네 화면(admin·admin-models·credential-slots·admin-metrics)이 같은 왼쪽
   메뉴를 쓴다. 모델 관리로 가도 메뉴가 바뀌지 않는다.
2. 회색 머리띠(.header)와 제목 오른쪽 서비스 홈 단추가 없고, 새로고침은
   44×44 아이콘이다.
3. 각 페이지 제목(data-frame-title)이 그 페이지 이름이다.
4. 글자·단추 규격은 admin-frame.css 한 곳에서만 정한다(본문 15px,
   보조 13px 이상, 단추·입력 높이 44px). 새 색 리터럴과 !important는 없다.
"""
from __future__ import annotations

import re

from css_rules import declaration, find_rules_with_selector, parse_rules

from _support.admin_frame_source import (
    admin_frame_css,
    admin_html,
    admin_js,
    admin_metrics_html,
    admin_models_html,
    admin_pages_js,
    credential_slots_html,
)

NAV_LABELS = ("개요", "운영센터", "알림 채널", "PC", "감사 기록", "모델 관리", "키 슬롯 상태", "지표")


def _nav_labels(html: str) -> tuple[str, ...]:
    nav = html.split('class="side-nav"', 1)[1].split("</nav>", 1)[0]
    return tuple(re.findall(r"<span>([^<]+)</span>", nav))


def test_all_admin_pages_share_one_left_menu():
    for label, html in (("hub", admin_html()), ("models", admin_models_html()),
                        ("slots", credential_slots_html()),
                        ("metrics", admin_metrics_html())):
        assert _nav_labels(html) == NAV_LABELS, label
        assert 'class="nav-group-title">관리자 화면<' in html, label
        assert 'class="nav-group-title">모델·키<' in html, label
        # 서비스 홈은 왼쪽 아래 한 번만, 총관리자/중앙 모델 관리 같은 옛 단추는 없다.
        assert html.count("<span>서비스 홈</span>") == 1, label
        assert "<span>총관리자</span>" not in html, label
        # href는 페이지 이동이 같은 틀을 가리킨다(허브 해시 + 모델·키 파일).
        # 모델 화면의 개요는 해시가 아니라 허브 진입 링크(href="./admin")를 쓴다.
        hashes = ("#ops", "#alerts", "#pc", "#audit") if label == "models" else \
            ("#overview", "#ops", "#alerts", "#pc", "#audit")
        for href in hashes:
            assert f'href="./admin{href}"' in html or f'href="{href}"' in html, (label, href)
        if label == "models":
            assert 'href="./admin"' in html, label
        assert 'href="./admin-models' in html, label
        assert 'href="./credential-slots.html"' in html, label
        assert 'id="modeBadge"' in html or 'id="roleCaption"' in html, label
        assert "./admin-frame.css" in html, label


def test_no_grey_band_and_no_duplicate_service_home_button():
    for label, html in (("hub", admin_html()), ("models", admin_models_html()),
                        ("slots", credential_slots_html())):
        assert 'class="header"' not in html, label
        assert "서비스 홈 <span" not in html, label
        assert 'id="refreshBtn"' in html, label
        refresh = re.search(r'id="refreshBtn"[^>]*aria-label="새로고침"', html)
        assert refresh, label
        assert 'class="icon-button" id="refreshBtn"' in html, label


def test_each_page_title_is_its_own_name():
    hub = admin_html()
    assert '<h1 data-frame-title>개요</h1>' in hub
    assert '<strong data-frame-title>개요</strong>' in hub
    pages = admin_pages_js()
    for name in ("개요", "운영센터", "알림 채널", "PC", "감사 기록"):
        assert name in pages, name
    assert "data-frame-title" in pages
    assert "data-frame-desc" in pages
    assert '<h1 data-frame-title>모델 관리</h1>' in admin_models_html()
    assert '<h1 data-frame-title>키 슬롯 상태</h1>' in credential_slots_html()
    # 옛 제목은 남지 않는다.
    assert "모델과 사용 위치" not in admin_models_html()
    assert "B14 키 슬롯</h1>" not in credential_slots_html()
    assert "관리자 허브</h1>" not in hub
    # 제목을 바꾸는 코드는 허브 JS에만 있고, 권한 배지 참조는 죽은 채로 두지 않는다.
    assert "roleBadge" not in hub
    assert 'const badge = $("roleBadge")' in admin_js()


def test_frame_sheet_owns_the_type_and_control_sizes_without_new_colors():
    css = admin_frame_css()
    assert css.count("!" + "important") == 0
    assert re.search(r":\s*#[0-9a-fA-F]{3,8}\b", css) is None
    rules = parse_rules(css)
    body = find_rules_with_selector(rules, ".shell .content")
    assert body and declaration(body[0], "font-size") == "15px"
    caption = find_rules_with_selector(rules, ".shell .caption-note")
    assert caption and declaration(caption[0], "font-size") == "13px"
    button = find_rules_with_selector(rules, ".shell .ops-reload")
    assert button and declaration(button[0], "min-height") == "44px"
    assert declaration(button[0], "font-size") == "14px"
    icon = find_rules_with_selector(rules, ".shell .icon-button")
    assert icon and declaration(icon[0], "width") == "44px"
    assert declaration(icon[0], "height") == "44px"
    inputs = find_rules_with_selector(rules, ".shell .ops-search")
    assert inputs and declaration(inputs[0], "min-height") == "44px"
    assert declaration(inputs[0], "font-size") == "15px"




# ── PR-1: 제품 관리 페이지 3종(Chat·Claw·B66) 공통 틀 ────────────────────
# 구조 단언은 브라우저 DOM에서만 한다(정적 원문 문자열 단언을 늘리지 않는다).
from pathlib import Path

_STATIC = Path(__file__).resolve().parents[1] / "static"
PRODUCT_PAGES = {
    "chat": ("Chat 관리", "Chat의 등급별 실행 경로는 기존 B14 모델 관리 화면에서 관리합니다."),
    "claw": ("Claw 관리", "Claw의 등급별 실행 경로는 기존 B14 모델 관리 화면에서 관리합니다."),
    "b66": ("B66 관리", "B66 관리 화면으로 이동합니다. B66 화면의 서버 권한 검사는 그대로 유지됩니다."),
}
PRODUCT_NAV_HREFS = (
    "/admin#overview", "/admin#ops", "/admin#alerts", "/admin#pc", "/admin#audit",
    "/admin-models", "/credential-slots.html", "/admin-metrics.html",
)


def test_product_pages_share_the_hub_menu_and_frame_header():
    import functools
    import http.server
    import json as _json
    import threading

    import pytest as _pytest

    _pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright

    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(_STATIC))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    session = {
        "authenticated": True, "role": "SUPER_ADMIN",
        "capabilities": {"chat_admin": True, "claw_admin": True,
                         "b66_platform_admin": True, "b66_customer_admin": True},
    }
    snapshot_js = """() => {
      const text = (el) => (el ? el.textContent.trim() : "");
      const navLinks = [...document.querySelectorAll(".side-nav .nav-link")];
      return {
        labels: navLinks.map(text),
        hrefs: navLinks.map((a) => a.getAttribute("href")),
        groups: [...document.querySelectorAll(".nav-group-title")].map(text),
        serviceHome: [...document.querySelectorAll("a.nav-link")]
          .filter((a) => text(a) === "서비스 홈").length,
        h1: [...document.querySelectorAll("h1")].map(text),
        crumb: text(document.querySelector("strong[data-frame-title]")),
        desc: text(document.querySelector("[data-frame-desc]")),
        headerBand: !!document.querySelector("header.header"),
        roleCaption: !!document.getElementById("roleCaption"),
        roleBadge: !!document.getElementById("roleBadge"),
        gateHrefs: [...document.querySelectorAll(".gate-panel a")]
          .map((a) => a.getAttribute("href")),
        frameCss: [...document.styleSheets]
          .some((sheet) => (sheet.href || "").includes("admin-frame.css")),
        viewOnlyScript: !!document.querySelector('script[src*="admin-view-only"]'),
      };
    }"""
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            for product, (title, desc) in PRODUCT_PAGES.items():
                page = browser.new_page(viewport={"width": 390, "height": 900})
                page.route(
                    "**/api/admin/session",
                    lambda route: route.fulfill(
                        status=200, content_type="application/json",
                        body=_json.dumps(session)),
                )
                page.route(
                    "**/admin-config.js",
                    lambda route: route.fulfill(
                        status=200, content_type="application/javascript",
                        body='window.PADIEM_ADMIN_CONFIG={b66AdminOrigin:"https://b66.example.test"};'),
                )
                page.goto(f"http://127.0.0.1:{port}/admin/{product}.html",
                          wait_until="networkidle")
                page.wait_for_selector("#productContent:not([hidden])", timeout=8000)
                seen = page.evaluate(snapshot_js)
                assert tuple(seen["labels"]) == NAV_LABELS, product
                assert tuple(seen["hrefs"]) == PRODUCT_NAV_HREFS, product
                assert seen["groups"] == ["관리자 화면", "모델·키"], product
                assert seen["serviceHome"] == 1, product
                assert seen["headerBand"] is False, product
                assert seen["h1"] == [title], product
                assert seen["crumb"] == title, product
                assert seen["desc"] == desc, product
                # 권한 표시는 왼쪽 아래 한 곳만 남는다(옛 머리띠 pill 없음).
                assert seen["roleCaption"] is True, product
                assert seen["roleBadge"] is False, product
                assert seen["frameCss"] is True, product
                assert seen["viewOnlyScript"] is True, product
                # 링크 대상은 그대로: 거절 안의 이동 두 개가 산다.
                assert seen["gateHrefs"] == ["/", "/admin"], product
                overflow = page.evaluate(
                    "document.documentElement.scrollWidth - document.documentElement.clientWidth")
                assert overflow <= 0, (product, overflow)
                first_link = page.locator(".side-nav .nav-link").first
                box = first_link.bounding_box()
                assert box is not None and box["x"] < 390, product
                page.close()
            browser.close()
    finally:
        server.shutdown()


# ── PR-1 덧붙임 B: 제품 페이지 5테마 적용(허브와 같은 메커니즘) ─────────────
# 본문 글자 대비 4.5 이상 + 바탕이 허브 바탕색을 따른다(브라우저 계산값).
THEME_NAMES = ("light", "dark", "cinematic", "padiem-home", "padiem-glass")
BODY_TEXT_SELECTORS = (
    "h1", "[data-frame-desc]", ".page-breadcrumb", ".panel h2",
    ".product-links a strong", ".product-links a small",
    ".caption-note", ".tiny-status", "#accessNotice",
)
CONTRAST_JS = """(sels) => {
  const parse = (s) => {
    const m = s.match(/[\\d.]+/g).map(Number);
    return [m[0], m[1], m[2], m.length > 3 ? m[3] : 1];
  };
  const over = (f, b) => [f[0]*f[3]+b[0]*(1-f[3]), f[1]*f[3]+b[1]*(1-f[3]), f[2]*f[3]+b[2]*(1-f[3]), 1];
  const effBg = (el) => {
    const layers = [];
    let node = el;
    while (node) {
      const bg = parse(getComputedStyle(node).backgroundColor);
      if (bg[3] > 0) layers.push(bg);
      if (bg[3] === 1) break;
      node = node.parentElement;
    }
    let acc = layers[layers.length - 1];
    for (let i = layers.length - 2; i >= 0; i--) acc = over(layers[i], acc);
    return acc;
  };
  const lum = (c) => {
    const f = (v) => { v /= 255; return v <= 0.03928 ? v/12.92 : Math.pow((v+0.055)/1.055, 2.4); };
    return 0.2126*f(c[0]) + 0.7152*f(c[1]) + 0.0722*f(c[2]);
  };
  const ratios = {};
  for (const s of sels) {
    const el = document.querySelector(s);
    if (!el) { ratios[s] = null; continue; }
    const bg = effBg(el);
    const fg = over(parse(getComputedStyle(el).color), bg);
    const lf = lum(fg), lb = lum(bg);
    ratios[s] = Math.round(((Math.max(lf, lb) + 0.05) / (Math.min(lf, lb) + 0.05)) * 100) / 100;
  }
  return {
    attr: document.documentElement.getAttribute("data-theme"),
    bodyBg: getComputedStyle(document.body).backgroundColor,
    ratios,
  };
}"""


def test_product_pages_follow_all_five_themes_like_the_hub():
    import functools
    import http.server
    import json as _json
    import threading

    import pytest as _pytest

    _pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright

    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(_STATIC))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    session = {
        "authenticated": True, "role": "SUPER_ADMIN",
        "capabilities": {"chat_admin": True, "claw_admin": True,
                         "b66_platform_admin": True, "b66_customer_admin": True},
    }

    def open_page(browser, path):
        page = browser.new_page(viewport={"width": 1440, "height": 1000})
        page.route(
            "**/api/admin/**",
            lambda route: route.fulfill(
                status=200, content_type="application/json", body='{"ok":true}'),
        )
        page.route(
            "**/api/admin/session",
            lambda route: route.fulfill(
                status=200, content_type="application/json",
                body=_json.dumps(session)),
        )
        page.route(
            "**/admin-config.js",
            lambda route: route.fulfill(
                status=200, content_type="application/javascript",
                body='window.PADIEM_ADMIN_CONFIG={b66AdminOrigin:"https://b66.example.test"};'),
        )
        page.goto(f"http://127.0.0.1:{port}{path}", wait_until="networkidle")
        return page

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            hub_bg = {}
            for theme in THEME_NAMES:
                page = open_page(browser, f"/admin.html?theme={theme}")
                page.wait_for_timeout(300)
                seen = page.evaluate(CONTRAST_JS, [])
                assert seen["attr"] == theme, theme
                hub_bg[theme] = seen["bodyBg"]
                page.close()
            for product in PRODUCT_PAGES:
                for theme in THEME_NAMES:
                    page = open_page(browser, f"/admin/{product}.html?theme={theme}")
                    page.wait_for_selector("#productContent:not([hidden])", timeout=8000)
                    seen = page.evaluate(CONTRAST_JS, list(BODY_TEXT_SELECTORS))
                    assert seen["attr"] == theme, (product, theme)
                    # 바탕 추종: 본문 바탕색이 같은 테마의 허브 바탕색과 같다.
                    assert seen["bodyBg"] == hub_bg[theme], (product, theme, seen["bodyBg"])
                    for selector, ratio in seen["ratios"].items():
                        assert ratio is not None, (product, theme, selector)
                        assert ratio >= 4.5, (product, theme, selector, ratio)
                    page.close()
            browser.close()
    finally:
        server.shutdown()

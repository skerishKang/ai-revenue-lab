"""#9555 PR1 — 관리자 공통 틀 계약.

1. 세 화면(admin·admin-models·credential-slots)이 같은 왼쪽 메뉴를 쓴다.
   모델 관리로 가도 메뉴가 바뀌지 않는다.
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
    admin_models_html,
    admin_pages_js,
    credential_slots_html,
)

NAV_LABELS = ("개요", "운영센터", "알림 채널", "PC", "감사 기록", "모델 관리", "키 슬롯 상태")


def _nav_labels(html: str) -> tuple[str, ...]:
    nav = html.split('class="side-nav"', 1)[1].split("</nav>", 1)[0]
    return tuple(re.findall(r"<span>([^<]+)</span>", nav))


def test_all_three_admin_pages_share_one_left_menu():
    for label, html in (("hub", admin_html()), ("models", admin_models_html()),
                        ("slots", credential_slots_html())):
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
from html.parser import HTMLParser
from pathlib import Path

_STATIC = Path(__file__).resolve().parents[1] / "static"
PRODUCT_PAGES = {
    "chat": ("Chat 관리", "Chat의 등급별 실행 경로는 기존 B14 모델 관리 화면에서 관리합니다."),
    "claw": ("Claw 관리", "Claw의 등급별 실행 경로는 기존 B14 모델 관리 화면에서 관리합니다."),
    "b66": ("B66 관리", "B66 관리 화면으로 이동합니다. B66 화면의 서버 권한 검사는 그대로 유지됩니다."),
}
PRODUCT_NAV_HREFS = (
    "/admin#overview", "/admin#ops", "/admin#alerts", "/admin#pc", "/admin#audit",
    "/admin-models", "/credential-slots.html",
)


class _ProductPageParser(HTMLParser):
    """DOM 구조만 읽는다: 메뉴 라벨·그룹·제목·경로·설명과 금지 요소 유무."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.in_nav = False
        self.nav_labels = []
        self.nav_hrefs = []
        self.groups = []
        self.h1_texts = []
        self.breadcrumb = ""
        self.descs = []
        self.has_header_band = False
        self.has_role_badge = False
        self.has_role_caption = False
        self.service_home_count = 0
        self._capture = None
        self._buffer = []
        self._href = None

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        classes = (attr.get("class") or "").split()
        if tag == "nav" and "side-nav" in classes:
            self.in_nav = True
        if "header" in classes and tag == "header":
            self.has_header_band = True
        if attr.get("id") == "roleBadge":
            self.has_role_badge = True
        if attr.get("id") == "roleCaption":
            self.has_role_caption = True
        if tag == "h1":
            self._capture = "h1"
            self._buffer = []
        elif self.in_nav and tag == "p" and "nav-group-title" in classes:
            self._capture = "group"
            self._buffer = []
        elif tag == "a" and "nav-link" in classes:
            self._href = attr.get("href")
            self._capture = "nav" if self.in_nav else "side"
            self._buffer = []
        elif tag == "strong" and "data-frame-title" in attr:
            self._capture = "crumb"
            self._buffer = []
        elif tag == "p" and "data-frame-desc" in attr:
            self._capture = "desc"
            self._buffer = []

    def handle_data(self, data):
        if self._capture:
            self._buffer.append(data)

    def handle_endtag(self, tag):
        if tag == "nav":
            self.in_nav = False
        if self._capture == "h1" and tag == "h1":
            self.h1_texts.append("".join(self._buffer).strip())
            self._capture = None
        elif self._capture == "group" and tag == "p":
            self.groups.append("".join(self._buffer).strip())
            self._capture = None
        elif self._capture in {"nav", "side"} and tag == "a":
            label = "".join(self._buffer).strip()
            if self._capture == "nav":
                self.nav_labels.append(label)
                self.nav_hrefs.append(self._href)
            if label == "서비스 홈":
                self.service_home_count += 1
            self._capture = None
            self._href = None
        elif self._capture == "crumb" and tag == "strong":
            self.breadcrumb = "".join(self._buffer).strip()
            self._capture = None
        elif self._capture == "desc" and tag == "p":
            self.descs.append("".join(self._buffer).strip())
            self._capture = None


def _parse_product_page(product: str) -> _ProductPageParser:
    parser = _ProductPageParser()
    parser.feed((_STATIC / "admin" / f"{product}.html").read_text(encoding="utf-8"))
    return parser


def test_product_pages_share_the_hub_menu_and_frame_header():
    for product, (title, desc) in PRODUCT_PAGES.items():
        page = _parse_product_page(product)
        assert tuple(page.nav_labels) == NAV_LABELS, product
        assert tuple(page.nav_hrefs) == PRODUCT_NAV_HREFS, product
        assert page.groups == ["관리자 화면", "모델·키"], product
        assert page.service_home_count == 1, product
        assert page.has_header_band is False, product
        assert page.h1_texts == [title], product
        assert page.breadcrumb == title, product
        assert page.descs == [desc], product
        # 권한 표시는 왼쪽 아래 한 곳만 남는다(옛 머리띠 pill 없음).
        assert page.has_role_caption is True, product
        assert page.has_role_badge is False, product
        html = (_STATIC / "admin" / f"{product}.html").read_text(encoding="utf-8")
        assert "./admin-frame.css" in html or "/admin-frame.css" in html, product
        assert "/admin-view-only.js" in html, product
        # 링크 대상은 그대로: 거절 안의 이동 두 개와 메뉴가 산다.
        assert 'href="/"' in html and 'href="/admin"' in html, product
        assert f'data-product="{product}"' in html, product


def test_product_pages_have_no_horizontal_overflow_at_390():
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
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            for product in PRODUCT_PAGES:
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

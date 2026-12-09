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

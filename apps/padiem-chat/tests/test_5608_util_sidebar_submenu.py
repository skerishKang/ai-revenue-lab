"""#5608 / #7460: the sidebar Util entry expands into all six manifest tools.

#7460:
- The top #appSwitch (Chat | Claw | 유틸) is retired; navigation lives in the
  left sidebar menu.
- #utilSubmenu renders all six tools from static/util-manifest.js and routes
  every tool inside the Util app (#util/<id>), never leaving Chat.
"""

from __future__ import annotations

# #8060: shipped-source reads live in _support; assertions stay here.
from _support.util_sidebar_submenu_5608_source import (
    index_html as _index_html_source,
    util_app_css,
    util_manifest_js,
    util_menu_css,
    util_menu_js,
)

SUBMENU = [
    ("speech", "축사·인사말"),
    ("sns", "SNS 홍보"),
    ("meeting", "회의 정리·활동집"),
    ("pdfmd", "PDF → Markdown"),
    ("quote", "견적서 초안"),
    ("excel", "엑셀 파일 열기·검토"),
]


def _html() -> str:
    return _index_html_source()


def test_sidebar_util_entry_is_a_disclosure_driven_by_the_manifest() -> None:
    html = _html()
    assert 'id="utilNavGroup"' in html
    assert 'aria-controls="utilSubmenu"' in html
    assert 'id="utilNavButton"' in html and 'aria-expanded="false"' in html
    # #9564: the shared CSS-drawn disclosure chevron replaces the ›/⌄ glyphs.
    assert 'class="side-chevron sidebar-disclosure-icon" aria-hidden="true"></span>' in html
    assert 'id="utilSubmenu" hidden' in html
    manifest = util_manifest_js()
    for key, label in SUBMENU:
        assert f'id: "{key}"' in manifest, f"missing manifest tool: {key}"
        assert f'"{label}"' in manifest, f"missing manifest label: {label}"


def test_top_app_switch_and_legacy_in_page_tabs_are_retired() -> None:
    """#7460 1·2번: 상단 Chat | Claw | 유틸 탭(#appSwitch)은 제거되고, 이동은 왼쪽
    사이드바 메뉴 하나로 일원화된다."""
    html = _html()
    assert '<nav class="util-tabs"' not in html
    assert 'id="appSwitch"' not in html
    css = util_app_css()
    assert "#utilNavGroup { display: none; }" not in css
    assert ".app-switch" not in css


def test_util_menu_js_renders_submenu_from_manifest_and_routes_in_app() -> None:
    js = util_menu_js()
    assert "window.PadiemUtilManifest" in js
    assert "function renderSubmenu()" in js
    assert "markActiveUtilSubmenuItem" in js
    assert "setUtilSubmenuOpen" in js
    assert 'setAttribute("aria-expanded", open ? "true" : "false")' in js
    # #9564: the chevron is CSS-drawn; the JS no longer swaps glyphs.
    assert '"⌄"' not in js and '"›"' not in js
    assert "side-chevron" not in js
    assert "utilSubmenuItems.forEach" in js
    assert 'attributeFilter: ["aria-current"]' in js
    assert 'classList.contains("sidebar-open")' in js
    assert "/apps/council" not in js


def test_util_menu_css_hides_duplicate_tabs_and_styles_submenu() -> None:
    css = util_menu_css()
    assert ".util-tabs[hidden] { display: none; }" in css
    assert ".util-submenu[hidden] { display: none; }" in css
    assert ".util-submenu-item" in css
    assert ".util-submenu-item:focus-visible" in css
    assert ".util-submenu-item.active" in css
    assert 'html[data-theme="padiem-glass"] .util-submenu-item' in css


def test_util_parent_shows_the_active_treatment_while_a_tool_is_open() -> None:
    css = util_menu_css()
    rule = css[css.index('#utilNavButton[aria-current="page"]') :]
    assert "var(--accent-soft" in rule[:200]
    assert "inset 3px 0 0 var(--accent" in rule[:200]

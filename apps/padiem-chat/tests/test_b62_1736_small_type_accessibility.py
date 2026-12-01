from __future__ import annotations

from pathlib import Path

# #8060: shipped reads live in _support; assertions stay here.
from _support.css_contracts_b62_source import (
    accessibility_polish_css, index_html, settings_css, sidebar_utility_css,
)


ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "static"
POLISH = accessibility_polish_css()
UTILITY = sidebar_utility_css()
# #7476-14: settings-surface members of the shared groups moved into the
# consolidated settings sheet; the shared groups keep the app-surface members.
SETTINGS = settings_css()
INDEX = index_html()


def test_accessibility_polish_is_loaded_after_base_theme_stack() -> None:
    # #7811 C1: sidebar-utility.css의 @import가 index.html <link>로 펼쳐졌다.
    # (@import는 부르는 시트보다 앞에 온다.) 기본 테마 스택 뒤에 로드되고
    # 부르는 시트 바로 앞에 오는 위치를 그대로 확인한다.
    polish = 'href="./accessibility-polish.css"'
    utility = 'href="./sidebar-utility.css"'
    themes = 'href="./padiem-themes.css"'
    assert polish in INDEX
    assert INDEX.index(themes) < INDEX.index(polish)
    assert INDEX.index(polish) < INDEX.index(utility)
    assert "styles.css" not in POLISH
    assert "@font-face" not in POLISH


def test_meaningful_small_copy_has_12_to_13px_floor() -> None:
    for selector in (
        ".mini-badge",
        ".demo-label",
        ".attachment-copy small",
        ".message-attachment-meta",
        ".composer-note",
        ".project-banner-copy small",
        ".project-form label span",
        ".project-files-note",
        ".saved-output-header p",
        ".answer-source-copy small",
        ".document-attachment-icon",
        ".project-banner-actions button",
        ".project-file-add",
        ".answer-action",
    ):
        assert selector in POLISH
    # the picker options belong to the settings dialog and live in the
    # consolidated settings sheet since #7476-14
    for selector in (".theme-option", ".language-option"):
        assert selector in SETTINGS
    assert "font-size: 12px;" in POLISH
    assert "font-size: 13px;" in POLISH
    assert "font-size: 12px;" in SETTINGS


def test_compact_controls_keep_practical_40_to_44px_targets() -> None:
    for selector in (
        ".attachment-remove",
        ".section-add-button",
        ".project-dialog-close",
        ".project-banner-actions button",
        ".project-file-add",
        ".project-file-row button",
        ".saved-output-close",
        ".answer-action",
        ".rich-code-copy",
        ".rich-table-download",
        ".pdfmd-btn",
        ".pdfmd-history-list button",
    ):
        assert selector in POLISH
    for selector in (".settings-close", ".theme-option", ".language-option", ".settings-done"):
        assert selector in SETTINGS
    assert "min-width: 40px;" in POLISH
    assert "min-height: 40px;" in POLISH
    assert "min-width: 40px;" in SETTINGS
    assert "min-height: 40px;" in SETTINGS
    assert "min-width: 44px;" in SETTINGS
    assert "min-height: 44px;" in SETTINGS


def test_glass_small_copy_uses_contrast_floor_and_bottom_home_utility() -> None:
    # A single consumer reads the same five-theme contrast role; its exact
    # historical glass value must remain, including the glass-only copy floor.
    assert ':root { --c3-small-copy-ink: #565e69; }' in POLISH
    assert 'html[data-theme="padiem-home"] { --c3-small-copy-ink: #4e5968; }' in POLISH
    assert '--c3-small-copy-ink: rgba(255, 255, 255, .72);' in POLISH
    assert 'html[data-theme="padiem-glass"] { --c3-small-copy-ink: #394955; }' in POLISH
    assert "html:root .starter small," in POLISH
    assert "color: var(--c3-small-copy-ink);" in POLISH
    assert "color: var(--c3-small-copy-ink) !important;" in POLISH
    assert 'html[data-theme="padiem-glass"] body .app-shell .sidebar-bottom .home-link' in POLISH
    assert "position: static;" in POLISH
    assert "min-height: 44px;" in POLISH
    assert 'html[data-theme="padiem-glass"] body .app-shell .sidebar-bottom .home-link::before' in POLISH
    assert "content: none;" in POLISH


def test_no_runtime_or_authority_behavior_is_embedded_in_css() -> None:
    lowered = POLISH.lower()
    for forbidden in ("/api/", "fetch(", "localstorage", "sessionstorage", "document.cookie", "provider"):
        assert forbidden not in lowered
